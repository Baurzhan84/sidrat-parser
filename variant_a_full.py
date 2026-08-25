"""
Вариант A, этап 1: полный листинг реестра лотов /ru/search/lots за 2025 год,
статус "Закупка состоялась" (360), предмет закупки "Товар" (trade_type=g,
отсекает услуги/работы на уровне сайта) — БЕЗ filter[name].

Клиентская фильтрация текста (announce_title + Наименование/описание лота)
по расширенным корневым паттернам 7 категорий SIDRAT (без "Хозяйственное
мыло"). Только собирает список кандидатов в JSON — ничего не пишет в БД.
Детальный парсинг (parse_detail) — отдельный шаг 2, после ручного одобрения.

Чекпоинт (номер последней пройденной страницы + накопленные кандидаты)
сохраняется каждые CHECKPOINT_EVERY страниц — при обрыве продолжает с
последней сохранённой страницы, а не с нуля. Браузер перезапускается
каждые RESTART_EVERY_PAGES страниц.
"""
import sys, os, time, re, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import importlib
P = importlib.import_module("ЕУТВУК")

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import requests

BASE_URL = "https://goszakup.gov.kz"
SEARCH_YEAR = "2025"
STATUS_CODE = "360"

CHECKPOINT = os.path.join(P.CACHE_DIR, "variant_a_full_checkpoint.json")
OUTPUT = os.path.join(P.CACHE_DIR, "variant_a_full_candidates.json")
LOG_EVERY = 25
CHECKPOINT_EVERY = 10
RESTART_EVERY_PAGES = 300
MAX_PAGE = 10000  # эмпирическая граница пагинации сайта (см. диагностику)

PATTERNS = {
    "Дезинфицирующее средство": lambda t: "дезинфиц" in t or "дезинфекц" in t,
    "Антисептик":                lambda t: "антисептик" in t,
    "Дезинфектант":              lambda t: "дезинфект" in t,
    "Моющее средство":           lambda t: "мою" in t or "мыт" in t,
    "Жидкое мыло для рук":       lambda t: "мыло" in t and "рук" in t,
    "Чистящее средство":         lambda t: "чистящ" in t,
    "Жидкое мыло":                lambda t: "мыло" in t and "жидк" in t,
}


def build_url(page):
    return (f"{BASE_URL}/ru/search/lots?"
            f"filter%5Byear%5D={SEARCH_YEAR}&filter%5Bstatus%5D%5B0%5D={STATUS_CODE}"
            f"&filter%5Btrade_type%5D=g"
            f"&count_record=50&page={page}")


def site_ready():
    try:
        r = requests.get(build_url(1), timeout=15, headers={"User-Agent": "Mozilla/5.0"})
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
        print(f"  Сайт недоступен (техработы/блок), жду... ({waited} мин)", flush=True)
        time.sleep(600)
        waited += 10


def load_checkpoint():
    if os.path.exists(CHECKPOINT):
        try:
            with open(CHECKPOINT, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("last_page", 0), data.get("candidates", {})
        except Exception:
            pass
    return 0, {}


def save_checkpoint(last_page, candidates):
    tmp = CHECKPOINT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"last_page": last_page, "candidates": candidates}, f, ensure_ascii=False)
    os.replace(tmp, CHECKPOINT)


def main():
    start_page, candidates = load_checkpoint()
    start_page += 1
    print(f"Старт со страницы {start_page} (кандидатов уже накоплено: {len(candidates)})", flush=True)

    driver = P.make_driver()
    total_rows_this_run = 0
    empty_streak = 0

    try:
        page = start_page
        while page <= MAX_PAGE:
            if (page - start_page) > 0 and (page - start_page) % RESTART_EVERY_PAGES == 0:
                print(f"  🔄 Перезапуск браузера (страница {page})...", flush=True)
                try: driver.quit()
                except Exception: pass
                time.sleep(5)
                driver = P.make_driver()

            ok = P.safe_get(driver, build_url(page), "table")
            if not ok:
                wait_for_site()
                ok = P.safe_get(driver, build_url(page), "table")
                if not ok:
                    print(f"  стр.{page}: не загрузилась даже после ожидания, пропуск", flush=True)
                    page += 1
                    continue

            page_rows = 0
            for table in driver.find_elements(By.CSS_SELECTOR, "table"):
                for row in table.find_elements(By.CSS_SELECTOR, "tbody tr"):
                    cols = row.find_elements(By.TAG_NAME, "td")
                    if len(cols) < 7:
                        continue
                    number = cols[0].text.strip()
                    if not number:
                        continue
                    announce_block = cols[1].text.strip()
                    lot_name = cols[2].text.strip()
                    method = cols[5].text.strip()
                    status = cols[6].text.strip()
                    links = cols[1].find_elements(By.TAG_NAME, "a")
                    href = links[0].get_attribute("href").split("?")[0] if links else ""

                    announce_title = re.split(r"\s*Заказчик:", announce_block)[0]
                    announce_title = re.sub(r"^\d+-\d+\s*", "", announce_title)
                    combined = f"{announce_title} {lot_name}".lower()

                    page_rows += 1
                    total_rows_this_run += 1

                    matched = [cat for cat, m in PATTERNS.items() if m(combined)]
                    if matched:
                        candidates[number] = {
                            "url": href, "method": method, "status": status,
                            "announce_title": announce_title.strip(),
                            "lot_name": lot_name.replace("История", "").strip(),
                            "categories": matched,
                        }

            empty_streak = empty_streak + 1 if page_rows == 0 else 0
            if empty_streak >= 5:
                print(f"  5 пустых страниц подряд (стр.{page}) — похоже, реестр закончился, останавливаюсь", flush=True)
                break

            if page % LOG_EVERY == 0:
                print(f"  ...стр.{page}, строк за прогон: {total_rows_this_run}, "
                      f"кандидатов всего: {len(candidates)}", flush=True)

            if page % CHECKPOINT_EVERY == 0:
                save_checkpoint(page, candidates)

            P.pause(P.LIST_PAUSE_MIN, P.LIST_PAUSE_MAX)
            page += 1
    finally:
        try: driver.quit()
        except Exception: pass
        save_checkpoint(page - 1, candidates)

    by_cat = {}
    for num, c in candidates.items():
        for cat in c["categories"]:
            by_cat.setdefault(cat, []).append(num)

    print(f"\n{'='*70}")
    print(f"Готово. Кандидатов всего: {len(candidates)}")
    for cat, nums in sorted(by_cat.items(), key=lambda x: -len(x[1])):
        print(f"  {cat:30s}: {len(nums)}")
    print(f"{'='*70}", flush=True)

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump(candidates, f, ensure_ascii=False, indent=2)
    print(f"Список кандидатов: {OUTPUT}")


if __name__ == "__main__":
    main()
