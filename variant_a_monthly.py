"""
Вариант A, доборка: та же логика, что variant_a_full.py (листинг реестра без
filter[name], клиентская фильтрация по 7 категориям SIDRAT), но с разбивкой
по filter[month] (1-12) — единый годовой запрос упирается в лимит пагинации
сайта ~10000 страниц (~500К строк), реальный годовой объём ~1.22М строк
(проверено: сумма границ по месяцам). Разбивка по месяцам обходит лимит.

Чекпоинт на уровне (месяц, страница) — при обрыве продолжает с последнего
сохранённого места, не теряя уже пройденные месяцы. Кандидаты по всем
месяцам объединяются в один файл (по номеру лота, категории накапливаются).
Только сбор кандидатов, в БД не пишет.
"""
import sys, os, time, re, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import importlib
P = importlib.import_module("ЕУТВУК")
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import requests

BASE_URL = "https://goszakup.gov.kz"
SEARCH_YEAR = "2025"
STATUS_CODE = "360"

CHECKPOINT = os.path.join(P.CACHE_DIR, "variant_a_monthly_checkpoint.json")
OUTPUT = os.path.join(P.CACHE_DIR, "variant_a_monthly_candidates.json")
LOG_EVERY = 25
CHECKPOINT_EVERY = 10
RESTART_EVERY_PAGES = 300
MAX_PAGE_PER_MONTH = 4200  # реальные границы месяцев 586-3847, с запасом

PATTERNS = {
    "Дезинфицирующее средство": lambda t: "дезинфиц" in t or "дезинфекц" in t,
    "Антисептик":                lambda t: "антисептик" in t,
    "Дезинфектант":              lambda t: "дезинфект" in t,
    "Моющее средство":           lambda t: "мою" in t or re.search(r"\bмыт", t),
    "Жидкое мыло для рук":       lambda t: "мыло" in t and re.search(r"\bрук\b", t),
    "Чистящее средство":         lambda t: "чистящ" in t,
    "Жидкое мыло":                lambda t: "мыло" in t and "жидк" in t,
}


def safe_make_driver(retries=5, pause=15):
    """safe_make_driver() падает необработанным исключением, если ChromeDriverManager
    не смог обновить драйвер из-за сетевого сбоя (RemoteDisconnected и т.п.) —
    именно так уронило прогон "-ОЛ- дыры". Ретраим вместо падения всего скрипта."""
    for attempt in range(1, retries + 1):
        try:
            return P.make_driver()
        except Exception as e:
            print(f"    ⚠️  make_driver() попытка {attempt}/{retries}: {type(e).__name__}: {e}", flush=True)
            if attempt < retries:
                time.sleep(pause)
    raise RuntimeError("make_driver() не удался после всех попыток")


def build_url(month, page):
    return (f"{BASE_URL}/ru/search/lots?"
            f"filter%5Byear%5D={SEARCH_YEAR}&filter%5Bstatus%5D%5B0%5D={STATUS_CODE}"
            f"&filter%5Btrade_type%5D=g&filter%5Bmonth%5D={month}"
            f"&count_record=50&page={page}")


def site_ready():
    try:
        r = requests.get(f"{BASE_URL}/ru/search/lots?count_record=1&page=1",
                          timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return False
        low = r.text.lower()
        return not any(x in low for x in ["технические работы", "captcha", "заблокирован"])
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
        with open(CHECKPOINT, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("month", 1), data.get("page", 0), data.get("candidates", {})
    return 1, 0, {}


def save_checkpoint(month, page, candidates):
    tmp = CHECKPOINT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"month": month, "page": page, "candidates": candidates}, f, ensure_ascii=False)
    os.replace(tmp, CHECKPOINT)


def main():
    start_month, start_page, candidates = load_checkpoint()
    print(f"Старт с месяца {start_month}, страницы {start_page + 1} "
          f"(кандидатов уже накоплено: {len(candidates)})", flush=True)

    wait_for_site()
    driver = safe_make_driver()
    pages_since_restart = 0

    try:
        for month in range(start_month, 13):
            page_from = (start_page + 1) if month == start_month else 1
            print(f"\n=== Месяц {month} (старт со страницы {page_from}) ===", flush=True)
            page = page_from
            empty_streak = 0
            month_rows = 0

            while page <= MAX_PAGE_PER_MONTH:
                if pages_since_restart >= RESTART_EVERY_PAGES:
                    print(f"  🔄 Перезапуск браузера (месяц {month}, стр.{page})...", flush=True)
                    try: driver.quit()
                    except Exception: pass
                    time.sleep(5)
                    driver = safe_make_driver()
                    pages_since_restart = 0

                ok = P.safe_get(driver, build_url(month, page), "table")
                if not ok:
                    wait_for_site()
                    ok = P.safe_get(driver, build_url(month, page), "table")
                    if not ok:
                        page += 1
                        pages_since_restart += 1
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
                        month_rows += 1

                        matched = [cat for cat, m in PATTERNS.items() if m(combined)]
                        if matched:
                            if number in candidates:
                                existing = set(candidates[number]["categories"])
                                candidates[number]["categories"] = sorted(existing | set(matched))
                            else:
                                candidates[number] = {
                                    "url": href, "method": method, "status": status,
                                    "announce_title": announce_title.strip(),
                                    "lot_name": lot_name.replace("История", "").strip(),
                                    "categories": matched,
                                }

                empty_streak = empty_streak + 1 if page_rows == 0 else 0
                if empty_streak >= 5:
                    print(f"  5 пустых страниц подряд (стр.{page}) — конец месяца {month}", flush=True)
                    break

                if page % LOG_EVERY == 0:
                    print(f"  ...месяц {month}, стр.{page}, строк за месяц: {month_rows}, "
                          f"кандидатов всего: {len(candidates)}", flush=True)
                if page % CHECKPOINT_EVERY == 0:
                    save_checkpoint(month, page, candidates)

                P.pause(P.LIST_PAUSE_MIN, P.LIST_PAUSE_MAX)
                page += 1
                pages_since_restart += 1

            print(f"=== Месяц {month} завершён: {month_rows} строк ===", flush=True)
            # чекпоинт сразу на следующий месяц (со страницы 1) — при обрыве не передобрём этот же месяц заново
            save_checkpoint(month + 1, 0, candidates)
    finally:
        try: driver.quit()
        except Exception: pass

    by_cat = {}
    for num, c in candidates.items():
        for cat in c["categories"]:
            by_cat.setdefault(cat, []).append(num)

    print(f"\n{'='*70}")
    print(f"Готово. Кандидатов всего (по всем 12 месяцам): {len(candidates)}")
    for cat, nums in sorted(by_cat.items(), key=lambda x: -len(x[1])):
        print(f"  {cat:30s}: {len(nums)}")
    print(f"{'='*70}", flush=True)

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump(candidates, f, ensure_ascii=False, indent=2)
    print(f"Список кандидатов: {OUTPUT}")


if __name__ == "__main__":
    main()
