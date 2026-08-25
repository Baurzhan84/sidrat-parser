"""
Топ-ап для 5519 записей Task1 (несостоявшиеся 2025), обработанных ДО патча
захвата "Заказчик" — им не хватает поля customer/lot_status, без которого
нельзя свести с базой 360 (см. reconcile_check.py).

Через requests+bs4 (без Selenium): ?tab=lots отдаётся статическим HTML,
Chrome не нужен — быстрее и без риска памяти, который уронил Task1.

Логика подбора строки — та же, что в P.parse_tab_lots (номер лота точный,
иначе пересечение слов keyword с Наименование+Доп.характеристика, иначе
первая строка с qty>0), но реализована на bs4.
"""
import sys, os, json, re, time, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import importlib
P = importlib.import_module("ЕУТВУК")
import requests
from bs4 import BeautifulSoup

RESULT_FILE = os.path.join(P.CACHE_DIR, "task1_failed_2025_result.json")
LIST_CHECKPOINT = os.path.join(P.CACHE_DIR, "task1_list_checkpoint.json")
CHECKPOINT = os.path.join(P.CACHE_DIR, "topup_checkpoint.json")
PAUSE_MIN, PAUSE_MAX = 1.2, 2.5
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

CATEGORY_PRIORITY = ["Жидкое мыло для рук", "Антисептик", "Жидкое мыло",
                      "Дезинфицирующее средство", "Дезинфектант",
                      "Чистящее средство", "Моющее средство"]
STOPWORDS = {"для","с","из","от","на","по","и","у","в","к","до","при","за","под","над","о","об"}


def choose_keyword(categories):
    for cat in CATEGORY_PRIORITY:
        if cat in categories:
            return cat
    return categories[0] if categories else ""


def fetch_customer_status(url, lot_number, keyword):
    """Возвращает (customer, lot_status) или (None, None) при ошибке."""
    try:
        r = requests.get(url + "?tab=lots", headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return None, None
    except Exception:
        return None, None

    soup = BeautifulSoup(r.text, "html.parser")
    kw_words = [w for w in re.split(r"\s+", (keyword or "").lower()) if len(w) >= 3 and w not in STOPWORDS]

    for table in soup.find_all("table"):
        header_cells = None
        for tr in table.find_all("tr"):
            ths = tr.find_all("th")
            if len(ths) > 1:
                header_cells = ths
                break
        if header_cells is None:
            header_cells = table.find_all("th")
        headers = [re.sub(r"\s+", " ", th.get_text()).strip().lower() for th in header_cells]
        if not any(h in " ".join(headers) for h in ["наименование", "цена за ед", "кол-во", "ед. изм"]):
            continue

        def idx_of(*needles):
            for i, h in enumerate(headers):
                if any(n in h for n in needles):
                    return i
            return None

        lot_col_idx = idx_of("номер лота")
        name_idx = idx_of("наименование") or 3
        char_idx = idx_of("характеристик") or 4
        qty_idx = idx_of("кол-во", "кол.")
        cust_idx = idx_of("заказчик")
        stat_idx = idx_of("статус лота")

        candidates = []
        rows = table.find_all("tr")
        body_rows = [tr for tr in rows if tr.find_all("td")]
        for row in body_rows:
            cells = row.find_all("td")
            if len(cells) < 6:
                continue
            def cell(i):
                return re.sub(r"\s+", " ", cells[i].get_text()).strip() if i is not None and len(cells) > i else ""
            name_text = cell(name_idx)
            char_text = cell(char_idx)
            qty = P.to_num(cell(qty_idx)) if qty_idx is not None else 0
            row_lot_number = cell(lot_col_idx)
            customer_text = cell(cust_idx)
            lot_status_text = cell(stat_idx)
            if qty <= 0:
                continue
            candidates.append({
                "row_lot_number": row_lot_number, "customer": customer_text,
                "lot_status": lot_status_text,
                "match_text": f"{name_text} {char_text}".lower(),
            })

        if not candidates:
            continue

        chosen = None
        if lot_number:
            exact = [c for c in candidates if c["row_lot_number"] and c["row_lot_number"] == lot_number]
            if len(exact) == 1:
                chosen = exact[0]
        if chosen is None and kw_words:
            scored = [(sum(1 for w in kw_words if w in c["match_text"]), c) for c in candidates]
            scored = [(s, c) for s, c in scored if s > 0]
            if scored:
                scored.sort(key=lambda x: -x[0])
                chosen = scored[0][1]
        if chosen is None:
            chosen = candidates[0]
        return chosen["customer"], chosen["lot_status"]

    return None, None


def main():
    with open(RESULT_FILE, encoding="utf-8") as f:
        results = json.load(f)
    with open(LIST_CHECKPOINT, encoding="utf-8") as f:
        list_data = json.load(f)
    candidates = list_data["candidates"]

    todo = [num for num, rec in results.items() if not rec.get("customer", "").strip()]
    done = {}
    if os.path.exists(CHECKPOINT):
        with open(CHECKPOINT, encoding="utf-8") as f:
            done = json.load(f)
    todo = [num for num in todo if num not in done]
    print(f"Цель: {len(todo)} записей без заказчика (ещё не топ-апнуто)", flush=True)

    ok_count, fail_count = 0, 0
    for i, number in enumerate(todo, 1):
        c = candidates.get(number)
        if not c or not c.get("url"):
            done[number] = {"customer": "", "lot_status": "", "error": "no_url"}
            fail_count += 1
        else:
            kw = choose_keyword(results[number].get("categories", []))
            try:
                customer, lot_status = fetch_customer_status(c["url"], number, kw)
                if customer:
                    done[number] = {"customer": customer, "lot_status": lot_status or ""}
                    ok_count += 1
                else:
                    done[number] = {"customer": "", "lot_status": "", "error": "not_found"}
                    fail_count += 1
            except Exception as e:
                done[number] = {"customer": "", "lot_status": "", "error": str(type(e).__name__)}
                fail_count += 1

        if i % 50 == 0 or i == len(todo):
            print(f"  [{i}/{len(todo)}] ok={ok_count} fail={fail_count}", flush=True)
            with open(CHECKPOINT, "w", encoding="utf-8") as f:
                json.dump(done, f, ensure_ascii=False)

        time.sleep(random.uniform(PAUSE_MIN, PAUSE_MAX))

    with open(CHECKPOINT, "w", encoding="utf-8") as f:
        json.dump(done, f, ensure_ascii=False)

    # merge into results file
    merged = 0
    for number, info in done.items():
        if info.get("customer") and number in results:
            results[number]["customer"] = info["customer"]
            results[number]["lot_status"] = info.get("lot_status", "")
            merged += 1
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"\nГотово. Успешно найдено заказчиков: {ok_count}, ошибок/не найдено: {fail_count}, "
          f"вмерджено в {RESULT_FILE}: {merged}")


if __name__ == "__main__":
    main()
