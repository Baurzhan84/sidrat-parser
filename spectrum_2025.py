"""
Классификация спектра действия дезсредств (spectrum_type/spectrum_match)
для tenders.keyword = 'Дезинфицирующее средство', search_year=2025.

Источник текста — PDF "Техническая спецификация" на вкладке
?tab=documents объявления (кнопка actionModalShowFiles открывает модалку
со списком файлов). Объявление может содержать несколько лотов (и,
соответственно, несколько файлов спецификации — по одному на лот) —
в этом случае среди файлов выбирается тот, что реально содержит
"дезинфиц" в тексте, чтобы не classify по чужому лоту (стремянка,
сушилка и т.п. в том же объявлении). Если ни один файл не подходит
или спецификацию не удалось открыть — spectrum_type остаётся NULL.

Обновление построчно (UPDATE ... WHERE id=X AND spectrum_type IS NULL),
идемпотентно, с чекпоинтом на диске для устойчивости к сбоям/убийству
процесса.
"""
import sys
import os
import io
import re
import time
import json
import importlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

P = importlib.import_module("ЕУТВУК")
from selenium.webdriver.common.by import By
import requests
import pdfplumber

CHECKPOINT = os.path.join(P.CACHE_DIR, "spectrum_2025.json")
RESTART_EVERY = 15

EXTENDED_KEYWORDS = [
    "вирулицидн", "вич", "гепатит", "туберкулоцидн", "спороцидн",
    "спорицидн", "полиомиелит", "ротавирус", "аденовирус", "микобактерии",
]
RELEVANCE_MARK = "дезинфиц"


def fetch_targets():
    conn = P.get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, number, url FROM tenders
        WHERE keyword = 'Дезинфицирующее средство'
          AND spectrum_type IS NULL
        ORDER BY id
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return [{"id": r[0], "number": r[1], "url": r[2]} for r in rows if r[2]]


def load_checkpoint():
    if os.path.exists(CHECKPOINT):
        try:
            with open(CHECKPOINT, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_checkpoint(done):
    try:
        with open(CHECKPOINT, "w", encoding="utf-8") as f:
            json.dump(sorted(done), f, ensure_ascii=False)
    except Exception:
        pass


def find_spec_button(driver):
    for t in driver.find_elements(By.CSS_SELECTOR, "table"):
        for row in t.find_elements(By.CSS_SELECTOR, "tr"):
            if "Техническая спецификация" in row.text:
                btns = row.find_elements(By.TAG_NAME, "button")
                if btns:
                    return btns[0]
    return None


def collect_pdf_links(driver):
    links = []
    for a in driver.find_elements(By.TAG_NAME, "a"):
        href = a.get_attribute("href") or ""
        txt = (a.text or "").strip()
        if "download" in href.lower() and txt.lower().endswith(".pdf"):
            links.append(href)
    return links


def download_pdf_text(driver, href):
    try:
        cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
        ua = driver.execute_script("return navigator.userAgent;")
        resp = requests.get(href, cookies=cookies, headers={"User-Agent": ua}, timeout=30)
        if resp.status_code != 200 or resp.content[:4] != b"%PDF":
            return ""
        with pdfplumber.open(io.BytesIO(resp.content)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception:
        return ""


def get_spec_text(driver, base_url):
    """
    Возвращает (text, reason_if_failed). text == "" значит не удалось
    однозначно получить релевантный текст спецификации.
    """
    doc_url = base_url + "?tab=documents"
    if not P.safe_get(driver, doc_url, "body"):
        return "", "страница документов не загрузилась"

    btn = find_spec_button(driver)
    if not btn:
        return "", "нет вкладки «Техническая спецификация»"

    driver.execute_script("arguments[0].click();", btn)
    time.sleep(2.5)
    links = collect_pdf_links(driver)
    if not links:
        return "", "файлы спецификации не найдены в модалке"

    texts = []
    for href in links:
        t = download_pdf_text(driver, href)
        if t.strip():
            texts.append(t)
        time.sleep(0.5)

    if not texts:
        return "", "не удалось распознать ни один PDF"

    if len(texts) == 1:
        return texts[0], ""

    relevant = [t for t in texts if RELEVANCE_MARK in t.lower()]
    if len(relevant) == 0:
        return "", f"{len(texts)} файлов спецификации, ни один не про дезсредство"
    return "\n".join(relevant), ""


def classify(text):
    low = text.lower()
    matched = [kw for kw in EXTENDED_KEYWORDS if kw in low]
    if matched:
        return "extended", ",".join(matched)
    return "general", None


def update_row(row_id, spectrum_type, spectrum_match):
    conn = P.get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE tenders SET spectrum_type = %s, spectrum_match = %s
        WHERE id = %s AND spectrum_type IS NULL
    """, (spectrum_type, spectrum_match, row_id))
    conn.commit()
    updated = cur.rowcount > 0
    cur.close(); conn.close()
    return updated


def main():
    targets = fetch_targets()
    done = load_checkpoint()
    todo = [t for t in targets if t["id"] not in done]
    print(f"Цель: {len(targets)} лотов без spectrum_type, чекпоинт: {len(done)}, осталось: {len(todo)}")

    driver = P.make_driver()
    classified = 0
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
                text, reason = get_spec_text(driver, base_url)
            except Exception as e:
                text, reason = "", f"ошибка: {type(e).__name__}: {e}"

            if text:
                stype, smatch = classify(text)
                got = update_row(t["id"], stype, smatch)
                classified += 1 if got else 0
                print(f"  [{i}/{len(todo)}] id={t['id']} {t['number'][:15]} | {stype} | {smatch or '-'}")
            else:
                print(f"  [{i}/{len(todo)}] id={t['id']} {t['number'][:15]} | NULL ({reason})")

            done.add(t["id"])
            if i % 20 == 0:
                save_checkpoint(done)

            P.pause(P.DETAIL_PAUSE_MIN, P.DETAIL_PAUSE_MAX)
    finally:
        try: driver.quit()
        except Exception: pass
        save_checkpoint(done)

    print(f"\nГотово. Обработано: {len(todo)}, классифицировано: {classified}")


if __name__ == "__main__":
    main()
