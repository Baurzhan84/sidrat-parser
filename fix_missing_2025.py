"""
Дозапарс пустых полей в существующих записях tenders (search_year=2025):
winner (когда там только БИН/пусто), contract_date, actual_paid_price.

Не трогает список лотов — берёт номера/url уже сохранённых записей из БД,
которым не хватает этих полей, и повторно проходит вкладки
?tab=contracts / ?tab=winners / страницу договора. Обновляет только те
поля, для которых удалось получить непустое значение — остальное не трогает.
"""
import sys
import os
import time
import json
import importlib
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

P = importlib.import_module("ЕУТВУК")

CHECKPOINT = os.path.join(P.CACHE_DIR, "fix_missing_2025.json")
REGION_CHECKPOINT = os.path.join(P.CACHE_DIR, "fix_missing_2025_regions.json")
RESTART_EVERY = 15


def _site_ready():
    try:
        r = requests.get(
            "https://goszakup.gov.kz/ru/search/lots?filter%5Byear%5D=2025&count_record=1&page=1",
            timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return False
        low = r.text.lower()
        if "технические работы" in low or "captcha" in low or "заблокирован" in low:
            return False
        return True
    except Exception:
        return False


def wait_for_site():
    waited = 0
    while not _site_ready():
        print(f"  Сайт недоступен (техработы/блок), жду... ({waited} мин)")
        time.sleep(600)
        waited += 10


def fetch_targets():
    conn = P.get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT number, url FROM tenders
        WHERE search_year = '2025'
          AND (
                coalesce(contract_date,'') = ''
             OR coalesce(actual_paid_price,0) = 0
             OR coalesce(winner,'') = ''
             OR winner ~ '^[0-9]{12}$'
          )
        ORDER BY id
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return [{"number": r[0], "url": r[1]} for r in rows if r[1]]


def load_checkpoint(path=CHECKPOINT):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_checkpoint(done, path=CHECKPOINT):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sorted(done), f, ensure_ascii=False)
    except Exception:
        pass


def fetch_region_targets():
    conn = P.get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT number, url FROM tenders
        WHERE search_year = '2025'
          AND (coalesce(region_name,'') = '' OR region_name = 'Другой регион')
        ORDER BY id
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return [{"number": r[0], "url": r[1]} for r in rows if r[1]]


def refetch_region_one(driver, base_url):
    """Возвращает dict с region_name/kato/logistics_zone/delivery_cost/priority,
    только если страница ?tab=lots реально загрузилась (иначе пусто — ничего не пишем)."""
    lots = P.parse_tab_lots(driver, base_url)
    out = {}
    if lots.get("region_name"):
        out["region_name"] = lots["region_name"]
        out["kato"] = lots.get("kato", "")
        out["logistics_zone"] = lots.get("logistics_zone", "")
        out["delivery_cost"] = lots.get("delivery_cost", 0)
        out["priority"] = lots.get("priority", 0)
    return out


def refetch_one(driver, base_url):
    """Возвращает dict с непустыми/ненулевыми полями, которые удалось добыть заново."""
    out = {}

    contracts = P.parse_tab_contracts(driver, base_url)
    contract_url = contracts.get("contract_url", "")
    if contracts.get("win_price", 0) > 0:
        if contracts.get("winner"):
            out["winner"] = contracts["winner"]
            out["win_price"] = contracts["win_price"]
            out["unit_price_win"] = 0.0
            out["participants"] = contracts.get("participants", [])
            out["bid_count"] = contracts.get("bid_count", 0)
            out["min_bid"] = contracts.get("min_bid", 0.0)
            out["max_bid"] = contracts.get("max_bid", 0.0)
        if contracts.get("actual_paid_price"):
            out["actual_paid_price"] = contracts["actual_paid_price"]
    else:
        P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
        winners = P.parse_tab_winners(driver, base_url)
        if winners.get("winner"):
            out["winner"] = winners["winner"]
            out["win_price"] = winners.get("win_price", 0.0)

    if contract_url:
        P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
        cd = P.parse_contract_detail(driver, contract_url, out.get("actual_paid_price", 0.0))
        if cd.get("contract_date"):
            out["contract_date"] = cd["contract_date"]
        if cd.get("planned_delivery_date"):
            out["planned_delivery_date"] = cd["planned_delivery_date"]
        if cd.get("actual_delivery_date"):
            out["actual_delivery_date"] = cd["actual_delivery_date"]
        if cd.get("delivery_days"):
            out["delivery_days"] = cd["delivery_days"]
        if cd.get("actual_paid_price") and not out.get("actual_paid_price"):
            out["actual_paid_price"] = cd["actual_paid_price"]
        if cd.get("act_date"):
            out["act_date"] = cd["act_date"]
        if cd.get("payment_date"):
            out["payment_date"] = cd["payment_date"]
        if cd.get("act_status"):
            out["act_status"] = cd["act_status"]
        if cd.get("payment_after_advance"):
            out["payment_after_advance"] = cd["payment_after_advance"]

    return out


TEXT_FIELDS = ["winner", "contract_date", "planned_delivery_date",
               "actual_delivery_date", "act_date", "payment_date", "act_status",
               "region_name", "kato", "logistics_zone"]
NUM_FIELDS = ["win_price", "unit_price_win", "bid_count", "min_bid", "max_bid",
              "actual_paid_price", "delivery_days", "payment_after_advance",
              "delivery_cost", "priority"]


def update_tender(number, fields):
    if not fields:
        return False
    conn = P.get_conn()
    cur = conn.cursor()

    sets, params = [], {"number": number}
    for f in TEXT_FIELDS:
        if f in fields and fields[f]:
            sets.append(f"{f} = COALESCE(NULLIF(%({f})s,''), {f})")
            params[f] = fields[f]
    for f in NUM_FIELDS:
        if f in fields and fields[f]:
            sets.append(f"{f} = CASE WHEN %({f})s > 0 THEN %({f})s ELSE {f} END")
            params[f] = fields[f]

    if not sets:
        cur.close(); conn.close()
        return False

    sets.append("parsed_at = NOW()")
    cur.execute(f"UPDATE tenders SET {', '.join(sets)} WHERE number = %(number)s RETURNING id", params)
    updated = cur.fetchone() is not None

    if updated and fields.get("participants"):
        cur.execute("SELECT id FROM tenders WHERE number=%s", (number,))
        tid = cur.fetchone()[0]
        cur.execute("DELETE FROM bids WHERE tender_id=%s", (tid,))
        P.execute_values(cur,
            "INSERT INTO bids (tender_id, company, price, rank) VALUES %s",
            [(tid, b["company"], b["price"], b.get("rank", 0)) for b in fields["participants"]]
        )

    conn.commit()
    cur.close(); conn.close()
    return updated


def main():
    targets = fetch_targets()
    done = load_checkpoint()
    todo = [t for t in targets if t["number"] not in done]
    print(f"Цель: {len(targets)} записей нуждаются в дозапарсе, уже сделано ранее: {len(done)}, осталось: {len(todo)}")

    driver = P.make_driver()
    updated_count = 0
    try:
        for i, t in enumerate(todo, 1):
            if i > 1 and (i - 1) % RESTART_EVERY == 0:
                print(f"  🔄 Перезапуск браузера (запись {i})...")
                try: driver.quit()
                except Exception: pass
                time.sleep(5)
                driver = P.make_driver()

            base_url = t["url"].split("?")[0]
            try:
                fields = refetch_one(driver, base_url)
            except Exception as e:
                print(f"  [{i}/{len(todo)}] {t['number']} | ошибка: {type(e).__name__}: {e}")
                fields = {}

            got = update_tender(t["number"], fields)
            if got:
                updated_count += 1
            tag = "обновлено" if got else "без изменений"
            print(f"  [{i}/{len(todo)}] {t['number']} | {tag} | "
                  f"winner={fields.get('winner','')[:25] or '-'} | "
                  f"contract_date={fields.get('contract_date','') or '-'} | "
                  f"actual_paid_price={fields.get('actual_paid_price','') or '-'}")

            done.add(t["number"])
            if i % 20 == 0:
                save_checkpoint(done)

            P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
    finally:
        try: driver.quit()
        except Exception: pass
        save_checkpoint(done)

    print(f"\nГотово. Обработано: {len(todo)}, обновлено записей: {updated_count}")


def main_regions():
    wait_for_site()
    targets = fetch_region_targets()
    done = load_checkpoint(REGION_CHECKPOINT)
    todo = [t for t in targets if t["number"] not in done]
    print(f"Цель: {len(targets)} записей без региона (пусто/'Другой регион'), "
          f"уже сделано ранее: {len(done)}, осталось: {len(todo)}")

    driver = P.make_driver()
    updated_count = 0
    try:
        for i, t in enumerate(todo, 1):
            if i > 1 and (i - 1) % RESTART_EVERY == 0:
                print(f"  🔄 Перезапуск браузера (запись {i})...")
                try: driver.quit()
                except Exception: pass
                time.sleep(5)
                driver = P.make_driver()

            wait_for_site()
            base_url = t["url"].split("?")[0]
            try:
                fields = refetch_region_one(driver, base_url)
            except Exception as e:
                print(f"  [{i}/{len(todo)}] {t['number']} | ошибка: {type(e).__name__}: {e}")
                fields = {}

            got = update_tender(t["number"], fields)
            if got:
                updated_count += 1
            tag = "обновлено" if got else "без изменений"
            print(f"  [{i}/{len(todo)}] {t['number']} | {tag} | region={fields.get('region_name','') or '-'}")

            done.add(t["number"])
            if i % 20 == 0:
                save_checkpoint(done, REGION_CHECKPOINT)

            P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
    finally:
        try: driver.quit()
        except Exception: pass
        save_checkpoint(done, REGION_CHECKPOINT)

    print(f"\nГотово. Обработано: {len(todo)}, обновлено записей: {updated_count}")


if __name__ == "__main__":
    if "--regions" in sys.argv:
        main_regions()
    else:
        main()
