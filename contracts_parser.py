"""
Парсер реестра договоров goszakup.gov.kz (товары) → Supabase: contracts, contract_items.

Без токена OWS: обычные HTTP-запросы к публичным страницам, Selenium не нужен.

Два этапа, оба продолжаются с места остановки:
  1. list    — обход списка /ru/registry/contract по районам (КАТО) и месяцам.
               Каждая страница сразу пишется в БД, прогресс окна — в contract_crawl_windows.
  2. details — по каждому договору со статусом listed/error открываем вкладки
               show, units, customer_n_supplier и пишем договор + позиции
               ОДНОЙ транзакцией; коммит после каждого договора.

Примеры:
  python contracts_parser.py list    --region astana --from 2026-08-01 --to 2026-09-01
  python contracts_parser.py details --workers 3
  python contracts_parser.py pilot   # list + details для Астаны за август 2026
  python contracts_parser.py stats
"""

import sys
import os
import re
import time
import random
import argparse
import threading
from datetime import date, datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import psycopg2
from psycopg2.extras import execute_values

# ==========================================
# 1. НАСТРОЙКИ
# ==========================================

BASE_URL = "https://old.goszakup.gov.kz"

SUBJECT_GOODS  = "1"
CONTRACT_MAIN  = "1"
# Подписан, Действует, Исполнен, Частично исполнен, Изменен
STATUSES = ["185", "190", "390", "375", "455"]

# Фильтр КАТО на портале работает только по точному коду района.
REGIONS = {
    "astana": {
        "name": "г.Астана",
        "kato": {
            "711110000": "г.Астана, район Алматы",
            "711210000": "г.Астана, район Есиль",
            "711310000": "г.Астана, район Сарыарка",
            "711410000": "г.Астана, район Байқоңыр",
            "711510000": "г.Астана, район Нұра",
            "711610000": "г.Астана, район Сарайшық",
        },
    },
}

PAGE_SIZE        = 50
LIST_CAP         = 10_000          # портал не отдаёт больше 10 000 строк на запрос
HTTP_TIMEOUT     = 60
MAX_RETRIES      = 6
RETRY_BASE_PAUSE = 5.0
PAUSE_MIN        = 0.5
PAUSE_MAX        = 1.5
MAX_FETCH_ATTEMPTS = 5             # после стольких ошибок договор пропускаем

DB_HOST     = os.environ.get("DB_HOST")
DB_PORT     = int(os.environ.get("DB_PORT", "6543"))
DB_NAME     = os.environ.get("DB_NAME", "postgres")
DB_USER     = os.environ.get("DB_USER")
DB_PASSWORD = os.environ.get("DB_PASSWORD")

_tls = threading.local()


def log(msg):
    print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)


# ==========================================
# 2. HTTP
# ==========================================

def session():
    s = getattr(_tls, "session", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
        _tls.session = s
    return s


def http_get(url, params=None):
    """GET с повторами: портал регулярно рвёт соединение и отдаёт 5xx."""
    last = None
    for attempt in range(MAX_RETRIES):
        try:
            r = session().get(url, params=params, timeout=HTTP_TIMEOUT)
            if r.status_code == 200 and "</html>" in r.text[-2000:]:
                time.sleep(random.uniform(PAUSE_MIN, PAUSE_MAX))
                return r.text
            last = f"HTTP {r.status_code}, {len(r.text)} байт"
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
            _tls.session = None
        pause = RETRY_BASE_PAUSE * (attempt + 1)
        log(f"  повтор {attempt + 1}/{MAX_RETRIES} через {pause:.0f}с: {url} ({last})")
        time.sleep(pause)
    raise RuntimeError(f"не удалось загрузить {url}: {last}")


# ==========================================
# 3. РАЗБОР СТРАНИЦ
# ==========================================

def to_num(s):
    if s is None:
        return None
    s = s.replace("\xa0", "").replace(" ", "").replace(",", ".").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def to_date(s):
    m = re.search(r"\d{4}-\d{2}-\d{2}", s or "")
    return m.group(0) if m else None


def parse_list_page(html):
    """Список реестра → (total, [строки])."""
    m = re.search(r"Показано c \d+ по \d+ из (\d+) записей", html)
    total = int(m.group(1)) if m else 0
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.select("table tr"):
        tds = tr.find_all("td")
        if len(tds) != 10:
            continue
        c = [td.get_text(" ", strip=True) for td in tds]
        a = tr.find("a", href=re.compile(r"/egzcontract/cpublic/show/\d+"))
        if not a:
            continue
        cid = int(re.search(r"/show/(\d+)", a["href"]).group(1))
        rows.append({
            "id": cid,
            "reg_number": c[1],
            "announce_number": c[2] or None,
            "contract_type": c[3],
            "status": c[4],
            "portal_created_at": c[5] or None,
            "list_sum": to_num(c[6]),
            "customer_name": c[7],
            "supplier_name": c[8],
            "method_fact": c[9],
        })
    return total, rows


def kv_pairs(html):
    """Карточка договора: таблицы вида «поле | значение» → dict (первое вхождение)."""
    soup = BeautifulSoup(html, "html.parser")
    out = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) == 2:
            k = cells[0].get_text(" ", strip=True)
            v = cells[1].get_text(" ", strip=True)
            if k and k not in out:
                out[k] = v
    return out, soup


def parse_show(html):
    kv, _ = kv_pairs(html)
    return {
        "reg_number": kv.get("Номер договора в реестре договоров"),
        "contract_number": kv.get("Номер договора"),
        "announce_number": kv.get("Номер объявления о проведении государственных закупок") or None,
        "contract_type": kv.get("Тип"),
        "status": kv.get("Статус договора"),
        "sign_date": to_date(kv.get("Дата заключения договора")),
        "portal_created_at": (kv.get("Дата создания договора") or "").strip() or None,
        "subject_type": kv.get("Вид предмета закупок"),
        "method_plan": kv.get("Планируемый способ осуществления закупки"),
        "method_fact": kv.get("Фактический способ осуществления закупки"),
        "fin_year": int(kv["Финансовый год"]) if (kv.get("Финансовый год") or "").isdigit() else None,
        "plan_sum": to_num(kv.get("Общая плановая сумма договора")),
        "result_sum": to_num(kv.get("Общая сумма договора по итогам закупки")),
        "final_sum": to_num(kv.get("Общая итоговая сумма договора")),
        "fact_sum": to_num(kv.get("Общая фактическая сумма договора")),
    }


def parse_parties(html):
    """Заказчик и поставщик: две секции с одинаковыми полями «БИН»."""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" | ", strip=True)
    res = {}
    i_cust = text.find("Заказчик |")
    i_sup = text.find("Поставщик |", i_cust + 1)
    if i_cust < 0 or i_sup < 0:
        return res
    cust, sup = text[i_cust:i_sup], text[i_sup:]

    def field(block, name):
        m = re.search(re.escape(name) + r" \| ([^|]*?) \|", block)
        v = m.group(1).strip() if m else None
        # пустое значение: сразу следующая метка
        if v in ("БИН", "ИИН", "РНН", ""):
            return None
        return v

    res["customer_name"] = field(cust, "Наименование заказчика (на русском языке)")
    res["customer_bin"] = field(cust, "БИН")
    res["supplier_name"] = field(sup, "Наименование поставщика (на русском языке)")
    res["supplier_bin"] = field(sup, "БИН") or field(sup, "ИИН")
    res["supplier_vat"] = field(sup, "Плательщик НДС")
    return {k: v for k, v in res.items() if v}


def parse_units(html):
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for table in soup.find_all("table"):
        head = [th.get_text(" ", strip=True) for th in table.find_all("th")]
        if "КТРУ" not in head:
            continue
        idx = {h: i for i, h in enumerate(head)}
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) != len(head):
                continue
            c = [td.get_text(" ", strip=True) for td in tds]
            iid = c[idx["Ид"]]
            if not iid.isdigit():
                continue
            pp = c[idx["П/П"]]
            items.append({
                "id": int(iid),
                "plan_point_id": int(pp) if pp.isdigit() else None,
                "ktru": c[idx["КТРУ"]] or None,
                "name": c[idx["Наименование"]],
                "quantity": to_num(c[idx["Количество"]]),
                "unit": c[idx["Единица измерения"]],
                "unit_price": to_num(c[idx["Цена за единицу"]]),
                "amount": to_num(c[idx["Сумма"]]),
            })
    return items


# ==========================================
# 4. БАЗА
# ==========================================

def get_conn():
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD, sslmode=os.environ.get("DB_SSLMODE", "require"),
        keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=5,
    )
    conn.autocommit = False
    return conn


class DB:
    """Соединение с автопереподключением (pooler иногда закрывает сессию)."""

    def __init__(self):
        self.conn = get_conn()

    def run(self, fn):
        for attempt in range(3):
            try:
                with self.conn.cursor() as cur:
                    res = fn(cur)
                self.conn.commit()
                return res
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                log(f"  БД: {type(e).__name__}: {e} — переподключаюсь")
                try:
                    self.conn.close()
                except Exception:
                    pass
                time.sleep(5 * (attempt + 1))
                self.conn = get_conn()
            except Exception:
                self.conn.rollback()
                raise
        raise RuntimeError("БД недоступна")


LIST_COLS = ["id", "reg_number", "announce_number", "contract_type", "status",
             "portal_created_at", "list_sum", "customer_name", "supplier_name",
             "method_fact", "customer_kato", "region"]


def save_list_rows(db, rows):
    if not rows:
        return
    values = [tuple(r[c] for c in LIST_COLS) for r in rows]

    def fn(cur):
        # Уже скачанные (done) договоры не сбрасываем, только обновляем статус из списка.
        execute_values(cur, f"""
            INSERT INTO contracts ({", ".join(LIST_COLS)}) VALUES %s
            ON CONFLICT (id) DO UPDATE SET
                status = EXCLUDED.status,
                list_sum = EXCLUDED.list_sum,
                customer_kato = COALESCE(contracts.customer_kato, EXCLUDED.customer_kato),
                region = COALESCE(contracts.region, EXCLUDED.region)
        """, values)
    db.run(fn)


def window_state(db, kato, d_from, d_to):
    def fn(cur):
        cur.execute("""
            INSERT INTO contract_crawl_windows (kato, date_from, date_to)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""", (kato, d_from, d_to))
        cur.execute("""SELECT pages_done, done FROM contract_crawl_windows
                       WHERE kato=%s AND date_from=%s AND date_to=%s""", (kato, d_from, d_to))
        return cur.fetchone()
    return db.run(fn)


def window_update(db, kato, d_from, d_to, total, pages_done, done):
    db.run(lambda cur: cur.execute("""
        UPDATE contract_crawl_windows SET total=%s, pages_done=%s, done=%s, updated_at=now()
        WHERE kato=%s AND date_from=%s AND date_to=%s""",
        (total, pages_done, done, kato, d_from, d_to)))


CONTRACT_DETAIL_COLS = [
    "reg_number", "contract_number", "announce_number", "contract_type", "status",
    "sign_date", "portal_created_at", "subject_type", "method_plan", "method_fact",
    "fin_year", "plan_sum", "result_sum", "final_sum", "fact_sum",
    "customer_name", "customer_bin", "supplier_name", "supplier_bin", "supplier_vat",
]


def save_contract(db, cid, detail, items):
    """Договор и его позиции — одной транзакцией. Позиции перезаписываются целиком."""
    cols = [c for c in CONTRACT_DETAIL_COLS if detail.get(c) is not None]
    sets = ", ".join(f"{c}=%s" for c in cols)

    def fn(cur):
        cur.execute(f"""
            UPDATE contracts SET {sets}{", " if sets else ""}
                fetch_state='done', fetch_error=NULL, fetched_at=now()
            WHERE id=%s""", [detail[c] for c in cols] + [cid])
        cur.execute("DELETE FROM contract_items WHERE contract_id=%s", (cid,))
        if items:
            execute_values(cur, """
                INSERT INTO contract_items
                    (id, contract_id, plan_point_id, ktru, name, quantity, unit, unit_price, amount)
                VALUES %s
                ON CONFLICT (id) DO UPDATE SET
                    contract_id=EXCLUDED.contract_id, plan_point_id=EXCLUDED.plan_point_id,
                    ktru=EXCLUDED.ktru, name=EXCLUDED.name, quantity=EXCLUDED.quantity,
                    unit=EXCLUDED.unit, unit_price=EXCLUDED.unit_price, amount=EXCLUDED.amount
            """, [(it["id"], cid, it["plan_point_id"], it["ktru"], it["name"], it["quantity"],
                   it["unit"], it["unit_price"], it["amount"]) for it in items])
    db.run(fn)


def save_error(db, cid, err):
    db.run(lambda cur: cur.execute("""
        UPDATE contracts SET fetch_state='error', fetch_attempts=fetch_attempts+1,
               fetch_error=%s WHERE id=%s""", (str(err)[:500], cid)))


# ==========================================
# 5. ЭТАП 1 — СПИСОК
# ==========================================

def list_params(kato, d_from, d_to, page):
    p = [
        ("filter[kato]", kato),
        ("filter[ref_subject_type]", SUBJECT_GOODS),
        ("filter[contract_type]", CONTRACT_MAIN),
        ("filter[start_date_from]", d_from),   # фильтр по дате ЗАКЛЮЧЕНИЯ,
        ("filter[start_date_to]", d_to),       # верхняя граница не включается
        ("count_record", str(PAGE_SIZE)),
        ("page", str(page)),
    ]
    p += [("filter[status][]", s) for s in STATUSES]
    return p


def crawl_list(db, region_key, d_from, d_to, only_kato=None):
    region = REGIONS[region_key]
    for kato, kato_name in region["kato"].items():
        if only_kato and kato != only_kato:
            continue
        pages_done, done = window_state(db, kato, d_from, d_to)
        if done:
            log(f"[list] {kato_name}: уже пройден")
            continue
        page = pages_done + 1
        total = None
        while True:
            html = http_get(f"{BASE_URL}/ru/registry/contract",
                            params=list_params(kato, d_from, d_to, page))
            total, rows = parse_list_page(html)
            if total >= LIST_CAP:
                raise RuntimeError(f"{kato_name} {d_from}..{d_to}: ≥{LIST_CAP} строк, "
                                   "нужно дробить окно по датам")
            for r in rows:
                r["customer_kato"] = kato
                r["region"] = region["name"]
            save_list_rows(db, rows)
            pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
            finished = not rows or page >= pages
            window_update(db, kato, d_from, d_to, total, page, finished)
            log(f"[list] {kato_name}: стр. {page}/{pages}, всего {total}")
            if finished:
                break
            page += 1


# ==========================================
# 6. ЭТАП 2 — КАРТОЧКИ ДОГОВОРОВ
# ==========================================

def fetch_contract(cid):
    show = parse_show(http_get(f"{BASE_URL}/ru/egzcontract/cpublic/show/{cid}"))
    items = parse_units(http_get(f"{BASE_URL}/ru/egzcontract/cpublic/units/{cid}"))
    parties = parse_parties(http_get(f"{BASE_URL}/ru/egzcontract/cpublic/customer_n_supplier/{cid}"))
    detail = {**show, **parties}
    if not show.get("reg_number"):
        raise RuntimeError("страница договора без номера — вероятно, заглушка/ошибка портала")
    return detail, items


def pending_ids(db, limit):
    def fn(cur):
        cur.execute("""
            SELECT id FROM contracts
            WHERE fetch_state='listed'
               OR (fetch_state='error' AND fetch_attempts < %s)
            ORDER BY fetch_state DESC, id
            LIMIT %s""", (MAX_FETCH_ATTEMPTS, limit))
        return [r[0] for r in cur.fetchall()]
    return db.run(fn)


def crawl_details(db, workers, limit=None):
    done = errors = 0
    started = time.time()
    tried = set()
    while True:
        ids = [i for i in pending_ids(db, 200) if i not in tried]
        if limit is not None:
            ids = ids[:max(limit - len(tried), 0)]
        if not ids:
            break
        tried.update(ids)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch_contract, cid): cid for cid in ids}
            for fut in as_completed(futures):
                cid = futures[fut]
                try:
                    detail, items = fut.result()
                    save_contract(db, cid, detail, items)
                    done += 1
                except Exception as e:
                    save_error(db, cid, e)
                    errors += 1
                    log(f"[details] {cid}: ОШИБКА {e}")
                n = done + errors
                if n % 25 == 0:
                    rate = n / max(time.time() - started, 1) * 3600
                    log(f"[details] готово {done}, ошибок {errors}, ~{rate:.0f} договоров/час")
    log(f"[details] итог: готово {done}, ошибок {errors}")


# ==========================================
# 7. СТАТИСТИКА
# ==========================================

def print_stats(db):
    def fn(cur):
        cur.execute("""SELECT region, fetch_state, count(*) FROM contracts
                       GROUP BY 1,2 ORDER BY 1,2""")
        states = cur.fetchall()
        cur.execute("SELECT count(*), count(DISTINCT contract_id) FROM contract_items")
        items = cur.fetchone()
        cur.execute("""SELECT kato, date_from, date_to, total, pages_done, done
                       FROM contract_crawl_windows ORDER BY 1,2""")
        wins = cur.fetchall()
        return states, items, wins
    states, items, wins = db.run(fn)
    print("Окна списка:")
    for w in wins:
        print(f"  {w[0]} {w[1]}..{w[2]}: всего {w[3]}, страниц {w[4]}, {'готово' if w[5] else 'в процессе'}")
    print("Договоры:")
    for s in states:
        print(f"  {s[0]} / {s[1]}: {s[2]}")
    print(f"Позиций: {items[0]} (в {items[1]} договорах)")


# ==========================================
# 8. MAIN
# ==========================================

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "details", "pilot", "stats"])
    ap.add_argument("--region", default="astana", choices=sorted(REGIONS))
    ap.add_argument("--from", dest="d_from", default="2026-08-01")
    ap.add_argument("--to", dest="d_to", default="2026-09-01", help="не включается")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--kato", help="только один район (для теста)")
    ap.add_argument("--limit", type=int, help="details: не больше N договоров (для теста)")
    a = ap.parse_args()

    date.fromisoformat(a.d_from)
    date.fromisoformat(a.d_to)
    db = DB()
    if a.cmd in ("list", "pilot"):
        crawl_list(db, a.region, a.d_from, a.d_to, a.kato)
    if a.cmd in ("details", "pilot"):
        crawl_details(db, a.workers, a.limit)
    print_stats(db)


if __name__ == "__main__":
    main()
