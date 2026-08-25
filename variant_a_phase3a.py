"""
Вариант A, этап 3a: детальный парсинг приоритетных категорий (Дезинфицирующее
средство, Жидкое мыло, Жидкое мыло для рук, Антисептик, Дезинфектант) —
там сосредоточена основная прибыль рынка, поэтому парсим их первыми, до
менее ценных Моющее/Чистящее (этап 3b, отдельно).

Источник целей: .parse_cache/phase3_step1_targets.json (5641 лот) — из
объединения месячной доборки + "-ОЛ-" дыры, за вычетом уже присутствующих в БД.

Чекпоинт каждые CHECKPOINT_EVERY записей. Перезапуск браузера каждые
RESTART_EVERY — через safe_make_driver() с retry (без этого прошлый прогон
уронило сетевым сбоем ChromeDriverManager).
"""
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import importlib
P = importlib.import_module("ЕУТВУК")
import requests

TARGETS_FILE = os.path.join(P.CACHE_DIR, "phase3_step1_targets.json")
CHECKPOINT   = os.path.join(P.CACHE_DIR, "phase3_step1_checkpoint.json")
RESTART_EVERY = 15
CHECKPOINT_EVERY = 15

CATEGORY_PRIORITY = [
    "Жидкое мыло для рук",
    "Антисептик",
    "Жидкое мыло",
    "Дезинфицирующее средство",
    "Дезинфектант",
    "Чистящее средство",
    "Моющее средство",
]


def choose_keyword(categories):
    for cat in CATEGORY_PRIORITY:
        if cat in categories:
            return cat
    return categories[0]


def build_rec(number, c):
    return {
        "number": number, "name": c.get("lot_name", ""), "org": "",
        "method": c.get("method", ""),
        "date_start": "", "date_end": "",
        "amount": 0.0,
        "status": c.get("status", ""),
        "url": c.get("url", ""),
        "kato": "", "region_name": "", "logistics_zone": "",
        "delivery_cost": P.LOGISTICS_DEFAULT["cost"],
        "priority": P.LOGISTICS_DEFAULT["priority"],
        "subject": "", "unit": "", "quantity": 0.0, "unit_price_plan": 0.0,
        "participants": [], "winner": "", "win_price": 0.0,
        "bid_count": 0, "min_bid": 0.0, "max_bid": 0.0,
        "unit_price_win": 0.0, "margin_pct": 0.0,
        "net_profit": 0.0, "our_rec_bid": 0.0, "is_profitable": "",
        "advance_pct": 0.0, "advance_amount": 0.0, "delivery_days": 0,
        "keyword": choose_keyword(c["categories"]),
        "total_volume_liters": None, "pdf_advance_pct": 0.0,
        "pdf_payment_terms": "", "is_domestic_producer": False,
        "actual_paid_price": 0.0, "act_date": "", "payment_date": "",
        "act_status": "", "payment_after_advance": 0.0, "contract_url": "",
        "contract_date": "", "planned_delivery_date": "", "actual_delivery_date": "",
    }


def safe_make_driver(retries=5, pause=15):
    """P.make_driver() падает необработанным исключением при сетевом сбое
    ChromeDriverManager (RemoteDisconnected и т.п.) — именно так уронило
    прогон "-ОЛ- дыры". Ретраим вместо падения всего многочасового скрипта."""
    for attempt in range(1, retries + 1):
        try:
            return P.make_driver()
        except Exception as e:
            print(f"    ⚠️  make_driver() попытка {attempt}/{retries}: {type(e).__name__}: {e}", flush=True)
            if attempt < retries:
                time.sleep(pause)
    raise RuntimeError("make_driver() не удался после всех попыток")


def site_ready():
    try:
        r = requests.get("https://goszakup.gov.kz/ru/search/lots?count_record=1&page=1",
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
    while not site_ready():
        print(f"  Сайт недоступен, жду... ({waited} мин)", flush=True)
        time.sleep(600)
        waited += 10


def load_checkpoint():
    if os.path.exists(CHECKPOINT):
        try:
            with open(CHECKPOINT, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_checkpoint(done):
    tmp = CHECKPOINT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(done), f, ensure_ascii=False)
    os.replace(tmp, CHECKPOINT)


def main():
    with open(TARGETS_FILE, encoding="utf-8") as f:
        targets = json.load(f)
    done = load_checkpoint()
    todo = [(num, c) for num, c in targets.items() if num not in done]
    print(f"Цель: {len(targets)} лотов, уже обработано: {len(done)}, осталось: {len(todo)}", flush=True)

    wait_for_site()
    driver = safe_make_driver()
    saved_count = 0
    skipped_count = 0
    error_count = 0

    try:
        for i, (number, c) in enumerate(todo, 1):
            if i > 1 and (i - 1) % RESTART_EVERY == 0:
                print(f"  🔄 Перезапуск браузера (лот {i}/{len(todo)})...", flush=True)
                try: driver.quit()
                except Exception: pass
                time.sleep(5)
                driver = safe_make_driver()

            rec = build_rec(number, c)
            try:
                rec = P.parse_detail(driver, rec)
            except Exception as e:
                print(f"  [{i}/{len(todo)}] {number} | ОШИБКА: {type(e).__name__}: {e}", flush=True)
                error_count += 1
                if not site_ready():
                    wait_for_site()
                done.add(number)
                if i % CHECKPOINT_EVERY == 0:
                    save_checkpoint(done)
                P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
                continue

            if P.passes_filter(rec):
                P.save_tender(rec)
                saved_count += 1
                profit_str = f"{rec['net_profit']:,.0f} тг" if rec['net_profit'] else "нет данных"
                print(f"  [{i}/{len(todo)}] {rec['number']} | {rec['keyword']} | "
                      f"{rec['quantity']:,.0f} {rec['unit']} | прибыль: {profit_str}", flush=True)
            else:
                skipped_count += 1
                print(f"  [{i}/{len(todo)}] {rec['number']} | {rec['keyword']} | пропущен (не прошёл фильтр мусора)", flush=True)

            done.add(number)
            if i % CHECKPOINT_EVERY == 0:
                save_checkpoint(done)

            P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
    finally:
        try: driver.quit()
        except Exception: pass
        save_checkpoint(done)

    print(f"\nГотово. Обработано: {len(todo)}, сохранено: {saved_count}, "
          f"пропущено фильтром: {skipped_count}, ошибок: {error_count}")


if __name__ == "__main__":
    main()
