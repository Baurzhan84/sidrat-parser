"""
Парсер goszakup.gov.kz + Supabase v5.0
Реестр лотов (/ru/search/lots) + страница договора (egzcontract) + акты оплаты
"""

import sys
import os
import io
import json
import time
import random
import re
import urllib.parse
from datetime import datetime

import requests
import pdfplumber
from dotenv import load_dotenv

load_dotenv()

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import psycopg2
from psycopg2.extras import execute_values
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException
from webdriver_manager.chrome import ChromeDriverManager

# ==========================================
# 1. НАСТРОЙКИ
# ==========================================

KEYWORDS = [
    "Дезинфицирующее средство",
    "Антисептик",
    "Дезинфектант",
    "Моющее средство",
    "Жидкое мыло для рук",
    "Хозяйственное мыло",
    "Чистящее средство",
    "Жидкое мыло",
]
SEARCH_YEAR     = "2025"
MAX_PAGES       = 100
DETAIL_LIMIT    = 9999
BASE_URL        = "https://goszakup.gov.kz"

LIST_PAUSE_MIN   = 3.0
LIST_PAUSE_MAX   = 6.0
DETAIL_PAUSE_MIN = 2.0
DETAIL_PAUSE_MAX = 4.0
RETRY_PAUSE      = 15.0
MAX_RETRIES      = 3
RESTART_EVERY    = 15

UNIT_PRICE_MIN = 50
UNIT_PRICE_MAX = 10_000
QTY_MIN        = 1
QTY_MAX        = 500_000
VALID_UNITS    = ["литр", "л.", "куб. дм", "куб.дм", "мл"]
PIECE_UNITS    = ["штук", "флакон", "упаковк"]

LOTS_STATUS_CODE = "360"   # "Закупка состоялась"

PDF_MIN_WIN_PRICE = 500_000   # парсить PDF договора только для крупных лотов
PDF_MAX_PRIORITY  = 2         # и только для выгодных/нейтральных регионов (priority <= 2)

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".parse_cache")

DB_HOST     = os.environ["DB_HOST"]
DB_PORT     = int(os.environ["DB_PORT"])
DB_NAME     = os.environ["DB_NAME"]
DB_USER     = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]

BASE_COST_PER_LITER = 120

LOGISTICS = {
    "710000000": {"name": "Астана",                "cost": 5,  "zone": "выгодно",    "priority": 1},
    "111000000": {"name": "Акмолинская обл.",       "cost": 10, "zone": "выгодно",    "priority": 1},
    "591000000": {"name": "Северо-Казахстанская",   "cost": 20, "zone": "выгодно",    "priority": 1},
    "551000000": {"name": "Павлодарская обл.",      "cost": 25, "zone": "нейтрально", "priority": 2},
    "351000000": {"name": "Карагандинская обл.",    "cost": 25, "zone": "нейтрально", "priority": 2},
    "631000000": {"name": "Костанайская обл.",      "cost": 30, "zone": "нейтрально", "priority": 2},
    "151000000": {"name": "Восточно-Казахстанская", "cost": 35, "zone": "нейтрально", "priority": 2},
    "231000000": {"name": "Актюбинская обл.",       "cost": 35, "zone": "нейтрально", "priority": 2},
    "750000000": {"name": "Алматы",                "cost": 45, "zone": "дорого",     "priority": 3},
    "751000000": {"name": "Алматинская обл.",       "cost": 45, "zone": "дорого",     "priority": 3},
    "511000000": {"name": "Шымкент",               "cost": 50, "zone": "дорого",     "priority": 3},
    "471000000": {"name": "Жамбылская обл.",        "cost": 50, "zone": "дорого",     "priority": 3},
    "431000000": {"name": "Кызылординская обл.",    "cost": 50, "zone": "дорого",     "priority": 3},
    "531000000": {"name": "Туркестанская обл.",     "cost": 55, "zone": "дорого",     "priority": 3},
    "271000000": {"name": "Атырауская обл.",        "cost": 55, "zone": "дорого",     "priority": 3},
    "321000000": {"name": "Мангистауская обл.",     "cost": 60, "zone": "дорого",     "priority": 3},
    # Регионы, образованные при административной реформе 2022 г. — точных 9-значных
    # КАТО-кодов не подтверждено, используются как псевдо-ключи только для текстового
    # сопоставления по REGION_KEYWORDS (не участвуют в поиске 9-значного числа в тексте).
    "WKO":     {"name": "Западно-Казахстанская обл.", "cost": 55, "zone": "дорого",     "priority": 3},
    "ABAI":    {"name": "Абайская обл.",              "cost": 35, "zone": "нейтрально", "priority": 2},
    "ZHETYSU": {"name": "Жетысуская обл.",            "cost": 45, "zone": "дорого",     "priority": 3},
    "ULYTAU":  {"name": "Улытауская обл.",            "cost": 30, "zone": "нейтрально", "priority": 2},
}
LOGISTICS_DEFAULT = {"name": "Другой регион", "cost": 65, "zone": "дорого", "priority": 3}

REGION_KEYWORDS = {
    "нур-султан": "710000000", "астана": "710000000",
    "акмолинск": "111000000", "кокшетау": "111000000",
    "павлодар": "551000000",
    "караганд": "351000000",
    "петропавловск": "591000000", "северо-казахстан": "591000000",
    "костанай": "631000000",
    "актобе": "231000000", "актюбинск": "231000000",
    "алматинск": "751000000", "алматы": "750000000",
    "шымкент": "511000000",
    "туркестан": "531000000",
    "мангистау": "321000000", "актау": "321000000",
    "атырау": "271000000",
    "усть-каменогорск": "151000000", "восточно-казахстан": "151000000",
    "кызылорда": "431000000", "кызылординск": "431000000",
    "тараз": "471000000", "жамбыл": "471000000",
    "уральск": "WKO", "западно-казахстан": "WKO",
    "абай": "ABAI", "семей": "ABAI",
    "жетысу": "ZHETYSU", "талдыкорган": "ZHETYSU",
    "улытау": "ULYTAU", "жезказган": "ULYTAU",
}

# ==========================================
# 2. БД
# ==========================================

def get_conn():
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD, sslmode="require"
    )

def init_db():
    conn = get_conn()
    cur  = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tenders (
            id               SERIAL PRIMARY KEY,
            number           TEXT UNIQUE,
            name             TEXT,
            org              TEXT,
            method           TEXT,
            date_start       TEXT,
            date_end         TEXT,
            amount           NUMERIC,
            status           TEXT,
            url              TEXT,
            keyword          TEXT,
            search_year      TEXT,
            parsed_at        TIMESTAMP DEFAULT NOW(),
            kato             TEXT,
            region_name      TEXT,
            logistics_zone   TEXT,
            delivery_cost    NUMERIC,
            priority         INT,
            subject          TEXT,
            unit             TEXT,
            quantity         NUMERIC,
            unit_price_plan  NUMERIC,
            bid_count        INT,
            min_bid          NUMERIC,
            max_bid          NUMERIC,
            all_bids         TEXT,
            winner           TEXT,
            win_price        NUMERIC,
            unit_price_win   NUMERIC,
            margin_pct       NUMERIC,
            net_profit       NUMERIC,
            our_rec_bid      NUMERIC,
            is_profitable    TEXT,
            advance_pct      NUMERIC DEFAULT 0,
            advance_amount   NUMERIC DEFAULT 0,
            delivery_days    INT DEFAULT 0,
            actual_paid_price     NUMERIC DEFAULT 0,
            act_date              TEXT DEFAULT '',
            payment_date          TEXT DEFAULT '',
            act_status            TEXT DEFAULT '',
            payment_after_advance NUMERIC DEFAULT 0,
            contract_date         TEXT DEFAULT '',
            planned_delivery_date TEXT DEFAULT '',
            actual_delivery_date  TEXT DEFAULT '',
            total_volume_liters   NUMERIC DEFAULT 0,
            pdf_advance_pct       NUMERIC DEFAULT 0,
            pdf_payment_terms     TEXT DEFAULT '',
            is_domestic_producer  BOOLEAN DEFAULT FALSE
        );
        CREATE TABLE IF NOT EXISTS bids (
            id        SERIAL PRIMARY KEY,
            tender_id INT REFERENCES tenders(id) ON DELETE CASCADE,
            company   TEXT,
            price     NUMERIC,
            rank      INT
        );
    """)
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS advance_pct NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS advance_amount NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS delivery_days INT DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS actual_paid_price NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS act_date TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS payment_date TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS act_status TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS payment_after_advance NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS contract_date TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS planned_delivery_date TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS actual_delivery_date TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS total_volume_liters NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS pdf_advance_pct NUMERIC DEFAULT 0;")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS pdf_payment_terms TEXT DEFAULT '';")
    cur.execute("ALTER TABLE tenders ADD COLUMN IF NOT EXISTS is_domestic_producer BOOLEAN DEFAULT FALSE;")
    conn.commit()
    cur.close(); conn.close()
    print("✅ Таблицы готовы")

def save_tender(rec: dict):
    conn = get_conn()
    cur  = conn.cursor()
    bids_str = " | ".join(
        f"{b['company']}: {b['price']:,.0f} тг" for b in rec.get("participants", [])
    )
    cur.execute("""
        INSERT INTO tenders (
            number, name, org, method, date_start, date_end, amount, status, url,
            keyword, search_year, kato, region_name, logistics_zone, delivery_cost, priority,
            subject, unit, quantity, unit_price_plan,
            bid_count, min_bid, max_bid, all_bids,
            winner, win_price, unit_price_win,
            margin_pct, net_profit, our_rec_bid, is_profitable,
            advance_pct, advance_amount, delivery_days,
            actual_paid_price, act_date, payment_date, act_status, payment_after_advance,
            contract_date, planned_delivery_date, actual_delivery_date, total_volume_liters,
            pdf_advance_pct, pdf_payment_terms, is_domestic_producer
        ) VALUES (
            %(number)s,%(name)s,%(org)s,%(method)s,%(date_start)s,%(date_end)s,
            %(amount)s,%(status)s,%(url)s,%(keyword)s,%(search_year)s,
            %(kato)s,%(region_name)s,%(logistics_zone)s,%(delivery_cost)s,%(priority)s,
            %(subject)s,%(unit)s,%(quantity)s,%(unit_price_plan)s,
            %(bid_count)s,%(min_bid)s,%(max_bid)s,%(all_bids)s,
            %(winner)s,%(win_price)s,%(unit_price_win)s,
            %(margin_pct)s,%(net_profit)s,%(our_rec_bid)s,%(is_profitable)s,
            %(advance_pct)s,%(advance_amount)s,%(delivery_days)s,
            %(actual_paid_price)s,%(act_date)s,%(payment_date)s,%(act_status)s,%(payment_after_advance)s,
            %(contract_date)s,%(planned_delivery_date)s,%(actual_delivery_date)s,%(total_volume_liters)s,
            %(pdf_advance_pct)s,%(pdf_payment_terms)s,%(is_domestic_producer)s
        )
        ON CONFLICT (number) DO UPDATE SET
            date_start=EXCLUDED.date_start,
            date_end=EXCLUDED.date_end,
            keyword=EXCLUDED.keyword,
            region_name=EXCLUDED.region_name,
            logistics_zone=EXCLUDED.logistics_zone,
            subject=EXCLUDED.subject,
            unit=EXCLUDED.unit,
            quantity=EXCLUDED.quantity,
            unit_price_plan=EXCLUDED.unit_price_plan,
            bid_count=EXCLUDED.bid_count,
            min_bid=EXCLUDED.min_bid,
            max_bid=EXCLUDED.max_bid,
            all_bids=EXCLUDED.all_bids,
            winner=EXCLUDED.winner,
            win_price=EXCLUDED.win_price,
            unit_price_win=EXCLUDED.unit_price_win,
            margin_pct=EXCLUDED.margin_pct,
            net_profit=EXCLUDED.net_profit,
            our_rec_bid=EXCLUDED.our_rec_bid,
            is_profitable=EXCLUDED.is_profitable,
            advance_pct=EXCLUDED.advance_pct,
            advance_amount=EXCLUDED.advance_amount,
            delivery_days=EXCLUDED.delivery_days,
            actual_paid_price=EXCLUDED.actual_paid_price,
            act_date=EXCLUDED.act_date,
            payment_date=EXCLUDED.payment_date,
            act_status=EXCLUDED.act_status,
            payment_after_advance=EXCLUDED.payment_after_advance,
            contract_date=EXCLUDED.contract_date,
            planned_delivery_date=EXCLUDED.planned_delivery_date,
            actual_delivery_date=EXCLUDED.actual_delivery_date,
            total_volume_liters=COALESCE(EXCLUDED.total_volume_liters, tenders.total_volume_liters),
            pdf_advance_pct=EXCLUDED.pdf_advance_pct,
            pdf_payment_terms=EXCLUDED.pdf_payment_terms,
            is_domestic_producer=EXCLUDED.is_domestic_producer,
            parsed_at=NOW()
        RETURNING id;
    """, {
        "number": rec.get("number",""), "name": rec.get("name",""),
        "org": rec.get("org",""), "method": rec.get("method",""),
        "date_start": rec.get("date_start",""), "date_end": rec.get("date_end",""),
        "amount": rec.get("amount",0), "status": rec.get("status",""),
        "url": rec.get("url",""), "keyword": rec.get("keyword",""), "search_year": SEARCH_YEAR,
        "kato": rec.get("kato",""), "region_name": rec.get("region_name",""),
        "logistics_zone": rec.get("logistics_zone",""),
        "delivery_cost": rec.get("delivery_cost",0), "priority": rec.get("priority",3),
        "subject": rec.get("subject",""), "unit": rec.get("unit",""),
        "quantity": rec.get("quantity",0), "unit_price_plan": rec.get("unit_price_plan",0),
        "bid_count": rec.get("bid_count",0),
        "min_bid": rec.get("min_bid",0), "max_bid": rec.get("max_bid",0),
        "all_bids": bids_str, "winner": rec.get("winner",""),
        "win_price": rec.get("win_price",0) or rec.get("amount",0),
        "unit_price_win": rec.get("unit_price_win",0),
        "margin_pct": rec.get("margin_pct",0), "net_profit": rec.get("net_profit",0),
        "our_rec_bid": rec.get("our_rec_bid",0), "is_profitable": rec.get("is_profitable",""),
        "advance_pct": rec.get("advance_pct",0), "advance_amount": rec.get("advance_amount",0),
        "delivery_days": rec.get("delivery_days",0),
        "actual_paid_price": rec.get("actual_paid_price",0),
        "act_date": rec.get("act_date",""), "payment_date": rec.get("payment_date",""),
        "act_status": rec.get("act_status",""),
        "payment_after_advance": rec.get("payment_after_advance",0),
        "contract_date": rec.get("contract_date",""),
        "planned_delivery_date": rec.get("planned_delivery_date",""),
        "actual_delivery_date": rec.get("actual_delivery_date",""),
        "total_volume_liters": rec.get("total_volume_liters"),
        "pdf_advance_pct": rec.get("pdf_advance_pct",0),
        "pdf_payment_terms": rec.get("pdf_payment_terms",""),
        "is_domestic_producer": rec.get("is_domestic_producer", False),
    })
    row = cur.fetchone()
    tid = row[0] if row else None
    if tid and rec.get("participants"):
        cur.execute("DELETE FROM bids WHERE tender_id=%s", (tid,))
        execute_values(cur,
            "INSERT INTO bids (tender_id, company, price, rank) VALUES %s",
            [(tid, b["company"], b["price"], b.get("rank",0))
             for b in rec["participants"]]
        )
    conn.commit()
    cur.close(); conn.close()

def keyword_summary_from_db(keyword):
    """
    Сводка по keyword из БД (а не из in-memory списка) — верна независимо от того,
    сколько раз процесс перезапускался в ходе обработки этого keyword.
    Возвращает: closed_deals, saved_count, total_vol, fact_sum, total_profit.
    """
    conn = get_conn()
    cur  = conn.cursor()
    cur.execute("""
        SELECT
            count(*) FILTER (WHERE winner <> ''),
            count(*),
            COALESCE(SUM(quantity), 0),
            COALESCE(SUM(COALESCE(NULLIF(actual_paid_price,0), NULLIF(win_price,0), amount, 0)), 0),
            COALESCE(SUM(net_profit), 0)
        FROM tenders
        WHERE keyword = %s
    """, (keyword,))
    row = cur.fetchone()
    cur.close(); conn.close()
    return (int(row[0]), int(row[1]), float(row[2]), float(row[3]), float(row[4]))

# ==========================================
# 3. БРАУЗЕР
# ==========================================

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

def make_driver():
    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--window-size=1920,1080")
    opts.add_argument("--lang=ru-RU,ru")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    opts.add_argument(f"user-agent={random.choice(USER_AGENTS)}")
    service = Service(ChromeDriverManager().install())
    driver  = webdriver.Chrome(service=service, options=opts)
    driver.set_page_load_timeout(40)
    driver.execute_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
    return driver

def safe_get(driver, url, wait_css, retries=MAX_RETRIES):
    for attempt in range(1, retries+1):
        try:
            driver.get(url)
            WebDriverWait(driver, 25).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, wait_css))
            )
            return True
        except (TimeoutException, WebDriverException) as e:
            print(f"    ⚠️  попытка {attempt}/{retries}: {type(e).__name__}")
            if attempt < retries:
                time.sleep(RETRY_PAUSE)
            else:
                return False

def pause(mn=LIST_PAUSE_MIN, mx=LIST_PAUSE_MAX):
    time.sleep(random.uniform(mn, mx))

def get_text(driver, css, default=""):
    try:
        return driver.find_element(By.CSS_SELECTOR, css).text.strip()
    except Exception:
        return default

def to_num(s):
    try:
        return float(re.sub(r"[^\d.,]", "", str(s).replace("\xa0","")).replace(",",".") or 0)
    except Exception:
        return 0.0

def _norm_header(s):
    """Схлопывает неразрывные пробелы (\\xa0) и повторные пробелы, приводит к нижнему регистру."""
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip().lower()

def real_headers(table):
    """
    Заголовки таблицы из строки <tr>, где реально несколько <th>.
    Некоторые таблицы на goszakup имеют перед заголовками отдельную
    строку <tr><th colspan="N">Название лота</th></tr>, которая иначе
    сдвигает индексы при простом table.find_elements(By.TAG_NAME, "th").
    """
    for tr in table.find_elements(By.CSS_SELECTOR, "tr"):
        ths = tr.find_elements(By.TAG_NAME, "th")
        if len(ths) > 1:
            return [_norm_header(th.text) for th in ths]
    all_ths = table.find_elements(By.TAG_NAME, "th")
    return [_norm_header(th.text) for th in all_ths]

# ==========================================
# ЧЕКПОИНТ (переживает kill/перезапуск процесса)
# ==========================================

def _cache_path(keyword):
    os.makedirs(CACHE_DIR, exist_ok=True)
    slug = re.sub(r"[^\w]+", "_", keyword, flags=re.UNICODE).strip("_")
    return os.path.join(CACHE_DIR, f"{slug}.json")

def load_cache(keyword):
    """Возвращает (all_records|None, processed_numbers_set) из предыдущего незавершённого запуска."""
    path = _cache_path(keyword)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("list"), set(data.get("processed", []))
        except Exception:
            pass
    return None, set()

def save_cache(keyword, all_records, processed):
    path = _cache_path(keyword)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"list": all_records, "processed": list(processed)}, f, ensure_ascii=False)
    except Exception:
        pass

def clear_cache(keyword):
    path = _cache_path(keyword)
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass

def _done_path(keyword):
    os.makedirs(CACHE_DIR, exist_ok=True)
    slug = re.sub(r"[^\w]+", "_", keyword, flags=re.UNICODE).strip("_")
    return os.path.join(CACHE_DIR, f"{slug}.done")

def mark_keyword_done(keyword):
    try:
        with open(_done_path(keyword), "w", encoding="utf-8") as f:
            f.write("done")
    except Exception:
        pass

def is_keyword_done(keyword):
    return os.path.exists(_done_path(keyword))

# ==========================================
# 4. СПИСОК ЛОТОВ (РЕЕСТР ЛОТОВ)
# ==========================================

def build_list_url(keyword, page):
    return (
        f"{BASE_URL}/ru/search/lots?"
        f"filter%5Bname%5D={urllib.parse.quote(keyword)}"
        f"&filter%5Byear%5D={SEARCH_YEAR}"
        f"&filter%5Bstatus%5D%5B0%5D={LOTS_STATUS_CODE}"
        f"&count_record=50&page={page}"
    )

def get_total(driver):
    try:
        el = driver.find_element(
            By.XPATH, "//*[contains(text(),'из') and contains(text(),'запис')]"
        )
        m = re.search(r"из\s+([\d\s]+)\s+запис", el.text)
        if m:
            return int(m.group(1).replace(" ",""))
    except Exception:
        pass
    return 0

def parse_list_page(driver, page, keyword):
    """
    Реестр лотов (/ru/search/lots):
    № лота | Наименование объявления | Наименование и описание лота |
    Кол-во | Сумма, тг. | Способ закупки | Статус
    """
    print(f"  стр.{page}...", end=" ", flush=True)
    if not safe_get(driver, build_list_url(keyword, page), "table tbody tr"):
        return [], 0
    total = get_total(driver)

    records = []
    tables = driver.find_elements(By.CSS_SELECTOR, "table")
    for table in tables:
        headers = real_headers(table)
        if not any("№ лота" in h or "статус" in h for h in headers):
            continue
        rows = table.find_elements(By.CSS_SELECTOR, "tbody tr")
        for row in rows:
            try:
                cols = row.find_elements(By.TAG_NAME, "td")
                if len(cols) < 7: continue
                links = cols[1].find_elements(By.TAG_NAME, "a")
                href  = links[0].get_attribute("href").split("?")[0] if links else ""
                name  = cols[1].text.strip()
                amount_num = to_num(cols[4].text)

                records.append({
                    "number": cols[0].text.strip(), "name": name, "org": "",
                    "method": cols[5].text.strip(),
                    "date_start": "", "date_end": "",
                    "amount": amount_num,
                    "status": cols[6].text.strip(),
                    "url": href,
                    "kato":"","region_name":"","logistics_zone":"",
                    "delivery_cost":LOGISTICS_DEFAULT["cost"],
                    "priority":LOGISTICS_DEFAULT["priority"],
                    "subject":"","unit":"","quantity":0.0,"unit_price_plan":0.0,
                    "participants":[],"winner":"","win_price":0.0,
                    "bid_count":0,"min_bid":0.0,"max_bid":0.0,
                    "unit_price_win":0.0,"margin_pct":0.0,
                    "net_profit":0.0,"our_rec_bid":0.0,"is_profitable":"",
                    "advance_pct":0.0,"advance_amount":0.0,"delivery_days":0,"keyword":keyword,
                    "total_volume_liters":None,"pdf_advance_pct":0.0,
                    "pdf_payment_terms":"","is_domestic_producer":False,
                    "actual_paid_price":0.0,"act_date":"","payment_date":"",
                    "act_status":"","payment_after_advance":0.0,"contract_url":"",
                    "contract_date":"","planned_delivery_date":"","actual_delivery_date":"",
                })
            except Exception:
                continue
        break
    print(f"+{len(records)}")
    return records, total

# ==========================================
# 5. ДЕТАЛЬНЫЙ ПАРСИНГ
# ==========================================

def detect_region(text):
    kato_m = re.search(r"\b(\d{9})\b", text)
    if kato_m and kato_m.group(1) in LOGISTICS:
        log = LOGISTICS[kato_m.group(1)]
        return {"kato": kato_m.group(1), **log}
    tl = text.lower()
    for kw, kato in REGION_KEYWORDS.items():
        if kw in tl:
            return {"kato": kato, **LOGISTICS.get(kato, LOGISTICS_DEFAULT)}
    return {"kato": "", **LOGISTICS_DEFAULT}

def parse_tab_lots(driver, base_url, lot_number="", keyword=""):
    """
    Вкладка Лоты (?tab=lots):
    Таблица: № п/п | Номер лота | Заказчик | Наименование |
             Доп. характеристика | Цена за ед. | Кол-во | Ед. изм. | Плановая сумма | ...

    Для "объединённых лотов" (номер вида NNNNNNNN-ОЛ-...) эта же вкладка вместо
    "Номер лота" показывает "Номер пункта плана" — под ОДНИМ номером лота
    перечислено НЕСКОЛЬКО разных товаров (например моющие средства + мыло +
    стиральный порошок одним списком), каждый своей строкой со своими qty/price.
    Раньше код молча брал первую строку с qty>0 — для объединённых лотов это
    почти всегда был случайный, не тот товар, который вообще искали по keyword.

    Сопоставление строки таблицы с нужным товаром, по приоритету:
      1) точное совпадение "Номер лота" == lot_number (обычные, не объединённые лоты);
      2) fallback — текстовое совпадение по словам keyword в Наименование+Доп.характеристике
         (для объединённых лотов, где номера лота на уровне строки просто нет);
      3) fallback последней инстанции — первая строка с qty>0 (прежнее поведение),
         чтобы не терять данные, если ни номер, ни текст не помогли определиться.
    """
    result = {"subject":"","unit":"","quantity":0.0,"unit_price_plan":0.0,"kato":"",
              "region_name":"","logistics_zone":"","delivery_cost":0,"priority":3,
              "advance_pct":0.0,"delivery_days":0}

    url = base_url + "?tab=lots"
    if not safe_get(driver, url, "table, .lot-info, h2"):
        return result

    page_text = driver.find_element(By.TAG_NAME, "body").text
    reg = detect_region(page_text)
    result.update({"kato": reg["kato"], "region_name": reg["name"],
                   "logistics_zone": reg["zone"], "delivery_cost": reg["cost"],
                   "priority": reg["priority"]})

    _kw_stopwords = {"для","с","из","от","на","по","и","у","в","к","до","при","за","под","над","о","об"}
    kw_words = [w for w in re.split(r"\s+", (keyword or "").lower())
                if len(w) >= 3 and w not in _kw_stopwords]

    tables = driver.find_elements(By.CSS_SELECTOR, "table")
    for table in tables:
        headers = real_headers(table)
        if not any(h in " ".join(headers) for h in ["наименование","цена за ед","кол-во","ед. изм"]):
            continue

        lot_col_idx = next((i for i,h in enumerate(headers) if "номер лота" in h), None)

        candidates = []
        rows = table.find_elements(By.CSS_SELECTOR, "tbody tr")
        for row in rows:
            cells = row.find_elements(By.TAG_NAME, "td")
            if len(cells) < 6: continue
            try:
                name_idx = next((i for i,h in enumerate(headers) if "наименование" in h), 3)
                char_idx = next((i for i,h in enumerate(headers) if "характеристик" in h), 4)
                price_idx = next((i for i,h in enumerate(headers) if "цена за" in h), 5)
                qty_idx = next((i for i,h in enumerate(headers) if "кол" in h), 6)
                unit_idx = next((i for i,h in enumerate(headers) if "ед. изм" in h or "единица" in h), 7)
                adv_idx  = next((i for i,h in enumerate(headers) if "аванс" in h), None)
                del_idx  = next((i for i,h in enumerate(headers) if "срок поставки" in h), None)
                kato_idx = next((i for i,h in enumerate(headers) if "като" in h), None)

                name_text = cells[name_idx].text.strip() if len(cells) > name_idx else ""
                char_text = cells[char_idx].text.strip() if len(cells) > char_idx else ""
                subj = char_text or name_text
                unit = cells[unit_idx].text.strip() if len(cells) > unit_idx else ""
                qty  = to_num(cells[qty_idx].text) if len(cells) > qty_idx else 0
                price = to_num(cells[price_idx].text) if len(cells) > price_idx else 0

                advance_pct = to_num(cells[adv_idx].text) if adv_idx is not None and len(cells) > adv_idx else 0.0
                delivery_text = cells[del_idx].text if del_idx is not None and len(cells) > del_idx else ""
                dd_m = re.search(r"(\d+)", delivery_text)
                delivery_days = int(dd_m.group(1)) if dd_m else 0
                kato_text = cells[kato_idx].text if kato_idx is not None and len(cells) > kato_idx else ""
                row_lot_number = cells[lot_col_idx].text.strip() if lot_col_idx is not None and len(cells) > lot_col_idx else ""

                if qty <= 0:
                    continue
                candidates.append({
                    "subject": subj, "unit": unit, "quantity": qty, "unit_price_plan": price,
                    "advance_pct": advance_pct, "delivery_days": delivery_days,
                    "kato_text": kato_text, "row_lot_number": row_lot_number,
                    "match_text": f"{name_text} {char_text}".lower(),
                })
            except Exception:
                continue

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

        result["subject"]         = chosen["subject"]
        result["unit"]            = chosen["unit"]
        result["quantity"]        = chosen["quantity"]
        result["unit_price_plan"] = chosen["unit_price_plan"]
        result["advance_pct"]     = chosen["advance_pct"]
        result["delivery_days"]   = chosen["delivery_days"]
        if chosen["kato_text"].strip():
            reg2 = detect_region(chosen["kato_text"])
            if reg2["kato"]:
                result.update({"kato": reg2["kato"], "region_name": reg2["name"],
                               "logistics_zone": reg2["zone"], "delivery_cost": reg2["cost"],
                               "priority": reg2["priority"]})
        break

    if result["quantity"] == 0:
        for pat in [r"(\d[\d\s,.]*)\s*(литр|л\.?\b|куб\.?\s*дм|мл\.?)",
                    r"(\d[\d\s,.]*)\s*(канистр|флакон|штук|шт\.?)"]:
            m = re.search(pat, page_text, re.IGNORECASE)
            if m:
                try:
                    result["quantity"] = to_num(m.group(1))
                    result["unit"]     = m.group(2)
                except Exception:
                    pass
                break

    return result


def parse_tab_winners(driver, base_url):
    """
    Вкладка Информация о победителях (?tab=winners):
    Таблица: Номер лота | Наименование лота | Плановая сумма | Статус | Победитель | Поставщик 2-е место
    """
    result = {"winner":"","win_price":0.0,"participants":[],"bid_count":0,
              "min_bid":0.0,"max_bid":0.0}

    url = base_url + "?tab=winners"
    if not safe_get(driver, url, "table, .winner-info, h2"):
        return result

    tables = driver.find_elements(By.CSS_SELECTOR, "table")
    for table in tables:
        headers = real_headers(table)
        if any("победитель" in h or "поставщик" in h for h in headers):
            rows = table.find_elements(By.CSS_SELECTOR, "tbody tr")
            for row in rows:
                cells = row.find_elements(By.TAG_NAME, "td")
                if len(cells) < 4: continue
                winner_idx = next((i for i,h in enumerate(headers) if "победитель" in h), 4)
                sum_idx    = next((i for i,h in enumerate(headers) if "сумма" in h or "цена" in h), 2)
                if len(cells) > winner_idx:
                    w = cells[winner_idx].text.strip()
                    if w and w.lower() not in ("", "-", "закупка не состоялась"):
                        result["winner"]    = w
                        result["win_price"] = to_num(cells[sum_idx].text) if len(cells) > sum_idx else 0
            break

    return result


def parse_tab_contracts(driver, base_url):
    """
    Вкладка Договоры (?tab=contracts):
    Итоговая сумма договора, поставщик, исполненная фактическая сумма, ссылка на договор.
    """
    result = {"winner":"","win_price":0.0,"participants":[],
              "actual_paid_price":0.0,"contract_url":""}

    url = base_url + "?tab=contracts"
    if not safe_get(driver, url, "table, .contract-info, h2"):
        return result

    tables = driver.find_elements(By.CSS_SELECTOR, "table")
    for table in tables:
        headers = real_headers(table)
        winner_idx   = next((i for i, h in enumerate(headers) if "наименование поставщика" in h), None)
        price_idx    = next((i for i, h in enumerate(headers) if "сумма по предмету договора" in h), None)
        status_idx   = next((i for i, h in enumerate(headers) if "статус договора" in h), None)
        actual_idx   = next((i for i, h in enumerate(headers) if "исполненная" in h), None)
        contract_idx = next((i for i, h in enumerate(headers) if "номер договора" in h), None)
        if winner_idx is None or price_idx is None:
            continue

        rows = table.find_elements(By.CSS_SELECTOR, "tbody tr")
        bids = []
        for row in rows:
            cells = row.find_elements(By.TAG_NAME, "td")
            if len(cells) <= max(winner_idx, price_idx): continue
            if status_idx is not None and len(cells) > status_idx:
                if "исполнен" not in cells[status_idx].text.strip().lower():
                    continue
            company = cells[winner_idx].text.strip()
            price   = to_num(cells[price_idx].text)
            if company and price > 0:
                bid = {"company": company, "price": price, "rank": len(bids)+1}
                if actual_idx is not None and len(cells) > actual_idx:
                    bid["actual_paid_price"] = to_num(cells[actual_idx].text)
                if contract_idx is not None and len(cells) > contract_idx:
                    links = cells[contract_idx].find_elements(By.TAG_NAME, "a")
                    bid["contract_url"] = links[0].get_attribute("href") if links else ""
                bids.append(bid)
        if bids:
            bids_sorted = sorted(bids, key=lambda x: x["price"])
            result["participants"] = bids_sorted
            result["bid_count"]    = len(bids_sorted)
            result["min_bid"]      = bids_sorted[0]["price"]
            result["max_bid"]      = bids_sorted[-1]["price"]
            result["winner"]       = bids_sorted[0]["company"]
            result["win_price"]    = bids_sorted[0]["price"]
            result["actual_paid_price"] = bids_sorted[0].get("actual_paid_price", 0.0)
            result["contract_url"]      = bids_sorted[0].get("contract_url", "")
        break

    return result


def parse_tab_general(driver, base_url):
    """
    Базовая страница объявления (без ?tab=) — вкладка "Общее":
    "Дата и время начала приема заявок" → date_start
    "Дата и время окончания приема заявок" → date_end
    Реестр лотов (/ru/search/lots) этих дат не содержит вообще — единственное
    место, где они доступны, это сама страница объявления.
    """
    result = {"date_start": "", "date_end": ""}

    if not safe_get(driver, base_url, "table, body"):
        return result

    for table in driver.find_elements(By.CSS_SELECTOR, "table"):
        for row in table.find_elements(By.CSS_SELECTOR, "tr"):
            cells = row.find_elements(By.TAG_NAME, "td")
            if len(cells) < 2:
                continue
            label = _norm_header(cells[0].text)
            value = cells[1].text.strip()
            if "начала приема заявок" in label or "начала приёма заявок" in label:
                result["date_start"] = value
            elif "окончания приема заявок" in label or "окончания приёма заявок" in label:
                result["date_end"] = value

    return result


def parse_contract_detail(driver, contract_url, actual_paid_price_known=0.0):
    """
    Страница договора (egzcontract/cpublic/show/{id}) — вкладка "Общее":
    "Дата заключения договора" → contract_date
    "Планируемая дата исполнения" → planned_delivery_date
    "Фактическая дата исполнения" → actual_delivery_date
    "Срок действия договора" (+ дата заключения) → delivery_days
    Заходим сюда всегда, когда есть contract_url — эти даты доступны только тут.

    Вкладка "Информация об оплате" (egzcontract/cpublic/akts/{id}):
    данные первого акта → act_date / payment_date ("Дата направления") / act_status / payment_after_advance.
    Заходим на неё только если actual_paid_price ещё не известен (actual_paid_price_known <= 0) —
    это самый медленный шаг, и если сумма уже добыта из ?tab=contracts, он не нужен.
    """
    result = {"act_date":"","payment_date":"","act_status":"",
              "payment_after_advance":0.0,"delivery_days":0,"actual_paid_price":0.0,
              "contract_date":"","planned_delivery_date":"","actual_delivery_date":""}
    if not contract_url:
        return result

    if not safe_get(driver, contract_url, "table, body"):
        return result

    contract_date = ""
    validity_end  = ""
    for table in driver.find_elements(By.CSS_SELECTOR, "table"):
        for row in table.find_elements(By.CSS_SELECTOR, "tr"):
            cells = row.find_elements(By.TAG_NAME, "td")
            if len(cells) < 2:
                continue
            label = _norm_header(cells[0].text)
            value = cells[1].text.strip()
            if "дата заключения договора" in label:
                contract_date = value
                result["contract_date"] = value
            elif "срок действия договора" in label:
                validity_end = value
            elif "планируемая дата исполнения" in label:
                result["planned_delivery_date"] = value
            elif "фактическая дата исполнения" in label:
                result["actual_delivery_date"] = value
            elif "общая фактическая сумма договора" in label and not result["actual_paid_price"]:
                result["actual_paid_price"] = to_num(value)

    if contract_date and validity_end:
        try:
            d1 = datetime.strptime(contract_date[:10], "%Y-%m-%d")
            d2 = datetime.strptime(validity_end[:10], "%Y-%m-%d")
            result["delivery_days"] = max((d2 - d1).days, 0)
        except Exception:
            pass

    if actual_paid_price_known > 0:
        return result

    akts_url = re.sub(r"/show/", "/akts/", contract_url)
    if safe_get(driver, akts_url, "table, body"):
        for table in driver.find_elements(By.CSS_SELECTOR, "table"):
            headers = real_headers(table)
            if not any("дата создания" in h for h in headers):
                continue
            created_idx = next((i for i,h in enumerate(headers) if "дата создания" in h), None)
            sent_idx    = next((i for i,h in enumerate(headers) if "дата направления" in h), None)
            status_idx  = next((i for i,h in enumerate(headers) if h == "статус"), None)
            sum_idx     = next((i for i,h in enumerate(headers) if "сумма по акту" in h), None)
            after_idx   = next((i for i,h in enumerate(headers) if "минусом аванса" in h), None)

            rows = table.find_elements(By.CSS_SELECTOR, "tbody tr")
            for row in rows:
                cells = row.find_elements(By.TAG_NAME, "td")
                if not cells:
                    continue
                result["act_date"]     = cells[created_idx].text.strip() if created_idx is not None and len(cells) > created_idx else ""
                result["payment_date"] = cells[sent_idx].text.strip() if sent_idx is not None and len(cells) > sent_idx else ""
                result["act_status"]   = cells[status_idx].text.strip() if status_idx is not None and len(cells) > status_idx else ""
                result["payment_after_advance"] = to_num(cells[after_idx].text) if after_idx is not None and len(cells) > after_idx else 0.0
                if sum_idx is not None and len(cells) > sum_idx:
                    act_sum = to_num(cells[sum_idx].text)
                    if act_sum > 0:
                        result["actual_paid_price"] = result["actual_paid_price"] or act_sum
                break
            break

    return result


# (regex, множитель для перевода quantity в литры).
# Используются lookbehind/lookahead на кириллическую букву, чтобы "литр"
# не срабатывал на словах вроде "миллилитр" (обрабатывается отдельно, раньше).
LITER_UNIT_PATTERNS = [
    (r"гектолитр", 100.0),
    (r"миллилитр", 0.001),
    (r"(?<![а-яё])мл(?![а-яё])", 0.001),
    (r"куб\.?\s*дм", 1.0),
    (r"дм3|дм³", 1.0),
    (r"(?<![а-яё])литр", 1.0),
    (r"(?<![а-яё])л\.", 1.0),
]

def liters_from_unit(unit, quantity):
    """
    Возвращает объём в литрах ТОЛЬКО когда unit сам по себе является
    единицей объёма (Литр/л/мл/миллилитр/куб.дм/дм3/Гектолитр). Для штучных
    единиц (Штука, Упаковка, Флакон, Комплект и т.д.) возвращает None
    (NULL в БД) — для них объём восстанавливается отдельно из subject,
    см. volume_per_unit_from_subject().
    """
    qty = quantity or 0
    if qty <= 0:
        return None
    unit_l = (unit or "").lower()
    for pattern, mult in LITER_UNIT_PATTERNS:
        if re.search(pattern, unit_l):
            return round(qty * mult, 3)
    return None


SUBJECT_VOLUME_PATTERNS = [
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*мл(?![а-яё])"), 0.001),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*литр[а-яё]*"), 1.0),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?<![а-яё])л(?![а-яё])"), 1.0),
]

def volume_per_unit_from_subject(subject):
    """
    Извлекает объём ОДНОЙ единицы товара (флакона/упаковки) из текста
    subject — там часто пишут "5 литров", "1 л", "500 мл", "0,5л".
    Возвращает объём в литрах или None, если в тексте объём не указан.
    """
    if not subject:
        return None
    text = subject.lower()
    for pattern, mult in SUBJECT_VOLUME_PATTERNS:
        m = pattern.search(text)
        if m:
            try:
                return float(m.group(1).replace(",", ".")) * mult
            except ValueError:
                continue
    return None


def download_contract_pdf(driver, contract_url):
    """
    Скачивает оригинальный PDF договора со вкладки "Договор и согласование"
    (egzcontract/cpublic/contract/{id}). Возвращает байты PDF или None.
    """
    docs_url = re.sub(r"/show/", "/contract/", contract_url)
    if not safe_get(driver, docs_url, "table, body"):
        return None
    links = []
    for a in driver.find_elements(By.TAG_NAME, "a"):
        href = a.get_attribute("href") or ""
        if "download_file" in href:
            links.append((a.text or "", href))
    if not links:
        return None
    # Предпочитаем "contract_orig_*" (оригинал) печатной версии "contract_print_*"
    pdf_link = next((h for t, h in links if "orig" in t.lower()), links[0][1])
    try:
        cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
        ua = driver.execute_script("return navigator.userAgent;")
        resp = requests.get(pdf_link, cookies=cookies, headers={"User-Agent": ua}, timeout=30)
        if resp.status_code == 200 and resp.content[:4] == b"%PDF":
            return resp.content
    except Exception:
        pass
    return None


def parse_pdf_contract_terms(pdf_bytes, lot_number="", subject_hint=""):
    """
    Извлекает из PDF договора через pdfplumber (в отличие от pypdf,
    extract_tables() сохраняет структуру колонок, а не только порядок текста):
    - pdf_payment_terms: пункт 2.2 раздела "2 Сумма Договора и условия оплаты"
      (русская часть договора) — условия и сроки оплаты/аванса. Пункт "2.2"
      в договоре может встречаться дважды (дублирование при переносе страницы) —
      берём самый длинный вариант.
    - pdf_advance_pct: колонка "Размер авансового платежа, %" из таблицы
      Приложения 1, строка сопоставляется по номеру лота (lot_number). Если
      под одним номером лота несколько строк (контракт объединяет позиции),
      выбираем строку, чьё наименование пересекается с subject_hint.
    - is_domestic_producer: упоминание "казахстанских товаропроизводителей"
      где-либо в договоре (общее условие, не привязано к конкретному лоту).
    Возвращает нули/пустые значения там, где не удалось уверенно определить.
    """
    result = {"pdf_advance_pct": 0.0, "pdf_payment_terms": "", "is_domestic_producer": False}
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            full_text = "\n".join((p.extract_text() or "") for p in pdf.pages)

            result["is_domestic_producer"] = bool(
                re.search(r"казахстанск\w*\s+товаропроизводител", full_text, re.IGNORECASE)
            )

            sec_m = re.search(
                r"2\s*Сумма\s+Договора\s+и\s+условия\s+оплаты(.*?)3\s*Обязательства\s+Сторон",
                full_text, re.IGNORECASE | re.DOTALL,
            )
            if sec_m:
                clause_matches = re.findall(
                    r"2\.2\s+(.+?)(?=2\.3|\Z)", sec_m.group(1), re.DOTALL
                )
                if clause_matches:
                    longest = max(clause_matches, key=len)
                    result["pdf_payment_terms"] = re.sub(r"\s+", " ", longest).strip()[:2000]

            if lot_number:
                candidates = []
                for page in pdf.pages:
                    page_text = page.extract_text() or ""
                    if "риложени" not in page_text.lower():  # "Приложение"/"қосымша"
                        continue
                    for table in page.extract_tables():
                        if not table or len(table) < 2:
                            continue
                        header = [_norm_header(c) for c in table[0]]
                        adv_idx = next((i for i, h in enumerate(header) if "аванс" in h), None)
                        if adv_idx is None:
                            continue
                        for row in table[1:]:
                            if not row or not row[0] or row[0].strip() != lot_number:
                                continue
                            if adv_idx < len(row) and row[adv_idx] is not None:
                                candidates.append((row, row[adv_idx]))

                if candidates:
                    row, val = candidates[0]
                    if len(candidates) > 1 and subject_hint:
                        hint_words = set(re.findall(r"\w{4,}", subject_hint.lower()))
                        for r, v in candidates:
                            row_words = set(re.findall(r"\w{4,}", " ".join(c for c in r if c).lower()))
                            if hint_words & row_words:
                                row, val = r, v
                                break
                    pct = to_num(val)
                    if 0 <= pct <= 100:
                        result["pdf_advance_pct"] = pct
    except Exception:
        pass

    return result


def parse_detail(driver, rec):
    if not rec.get("url"):
        return rec

    base_url = rec["url"].split("?")[0]

    # --- Базовая страница объявления: даты начала/окончания приёма заявок ---
    general = parse_tab_general(driver, base_url)
    if general.get("date_start"):
        rec["date_start"] = general["date_start"]
    if general.get("date_end"):
        rec["date_end"] = general["date_end"]
    pause(DETAIL_PAUSE_MIN, DETAIL_PAUSE_MAX)

    # --- Вкладка Лоты ---
    lots = parse_tab_lots(driver, base_url, lot_number=rec.get("number", ""), keyword=rec.get("keyword", ""))
    rec.update(lots)
    pause(DETAIL_PAUSE_MIN, DETAIL_PAUSE_MAX)

    # --- Объём в литрах: unit-объёмные единицы, иначе объём флакона из subject.
    # Если quantity==0 (в т.ч. неудачный fetch ?tab=lots) — оставляем None/NULL,
    # чтобы не затирать уже сохранённое значение нулём при временном сбое.
    qty = rec.get("quantity", 0) or 0
    liters = liters_from_unit(rec.get("unit", ""), qty)
    if liters is None and qty > 0:
        vol = volume_per_unit_from_subject(rec.get("subject", ""))
        liters = round(vol * qty, 3) if vol is not None else 0.0
    rec["total_volume_liters"] = liters

    # --- Вкладка Договоры (там финальные суммы) ---
    contracts = parse_tab_contracts(driver, base_url)
    if contracts.get("win_price", 0) > 0:
        rec.update(contracts)
    else:
        winners = parse_tab_winners(driver, base_url)
        if winners.get("winner"):
            rec.update(winners)
        pause(DETAIL_PAUSE_MIN, DETAIL_PAUSE_MAX)

    if rec["win_price"] == 0:
        rec["win_price"] = rec.get("amount", 0)

    # --- Страница договора: даты договора/исполнения, акт оплаты, аванс ---
    # Вкладку "Общее" заходим всегда (там даты contract_date/planned_delivery_date/
    # actual_delivery_date). Вкладку "акты" (/akts/) — только если actual_paid_price
    # ещё не добыт из ?tab=contracts, чтобы не терять весь выигрыш от оптимизации.
    if rec.get("contract_url"):
        pause(DETAIL_PAUSE_MIN, DETAIL_PAUSE_MAX)
        cd = parse_contract_detail(driver, rec["contract_url"], rec.get("actual_paid_price", 0.0))
        if cd.get("actual_paid_price"):
            rec["actual_paid_price"] = rec.get("actual_paid_price") or cd["actual_paid_price"]
        rec["act_date"]              = cd.get("act_date","")
        rec["payment_date"]          = cd.get("payment_date","")
        rec["act_status"]            = cd.get("act_status","")
        rec["payment_after_advance"] = cd.get("payment_after_advance",0.0)
        rec["contract_date"]         = cd.get("contract_date","")
        rec["planned_delivery_date"] = cd.get("planned_delivery_date","")
        rec["actual_delivery_date"]  = cd.get("actual_delivery_date","")
        if cd.get("delivery_days"):
            rec["delivery_days"] = cd["delivery_days"]

    # --- Аванс: считаем математически из факта, а не из текстового поля лота ---
    win_price_val = rec.get("win_price", 0)
    actual_paid    = rec.get("actual_paid_price", 0)
    if win_price_val > 0 and actual_paid > 0:
        advance_amount = win_price_val - actual_paid
        rec["advance_amount"] = round(advance_amount, 2)
        rec["advance_pct"]    = round((advance_amount / win_price_val) * 100, 1)

    # --- PDF договора: раздел 2.2 (условия оплаты) + % аванса из Приложения 1,
    # признак отечественного производителя. Только для крупных лотов в
    # выгодных/нейтральных регионах — скачивание и разбор PDF самый медленный шаг.
    if (rec.get("contract_url")
            and rec.get("win_price", 0) > PDF_MIN_WIN_PRICE
            and rec.get("priority", 3) <= PDF_MAX_PRIORITY):
        pause(DETAIL_PAUSE_MIN, DETAIL_PAUSE_MAX)
        pdf_bytes = download_contract_pdf(driver, rec["contract_url"])
        if pdf_bytes:
            terms = parse_pdf_contract_terms(
                pdf_bytes, lot_number=rec.get("number", ""), subject_hint=rec.get("subject", "")
            )
            rec["pdf_advance_pct"]      = terms["pdf_advance_pct"]
            rec["pdf_payment_terms"]    = terms["pdf_payment_terms"]
            rec["is_domestic_producer"] = terms["is_domestic_producer"]

    # --- Экономика: приоритет цены actual_paid_price → win_price → amount ---
    qty = rec["quantity"]
    wp  = rec.get("actual_paid_price") or rec.get("win_price") or rec.get("amount", 0)
    dc  = rec["delivery_cost"]

    if qty > 0 and wp > 0:
        unit_l = (rec.get("unit") or "").lower()
        is_liquid = any(v in unit_l for v in VALID_UNITS)

        unit_price_win  = wp / qty
        our_bid         = wp * 0.95
        our_bid_per_unit = our_bid / qty

        if is_liquid:
            fcp = BASE_COST_PER_LITER + dc
            margin_per_liter = our_bid_per_unit - fcp
            net_profit = margin_per_liter * qty
            if our_bid_per_unit > 0 and (margin_per_liter / our_bid_per_unit) >= 0.10:
                is_profitable = "Да"
            elif margin_per_liter >= 0:
                is_profitable = "Риск"
            else:
                is_profitable = "Убыток"
            margin_pct = round(margin_per_liter / our_bid_per_unit * 100, 1) if our_bid_per_unit else 0
            net_profit = round(net_profit, 0)
        else:
            margin_pct    = 0
            net_profit    = 0
            is_profitable = "Н/Д"

        rec.update({
            "unit_price_win": round(unit_price_win, 2),
            "margin_pct":     margin_pct,
            "net_profit":     net_profit,
            "our_rec_bid":    round(our_bid, 0),
            "is_profitable":  is_profitable,
        })

    return rec


def passes_filter(rec):
    """Фильтрация мусора: лоты в литрах (полная экономика) или в штуках/флаконах/упаковках (без себестоимости за литр)."""
    unit = (rec.get("unit") or "").lower()
    qty  = rec.get("quantity", 0)
    upw  = rec.get("unit_price_win", 0)

    is_liquid = any(v in unit for v in VALID_UNITS)
    is_piece  = any(v in unit for v in PIECE_UNITS)
    if not (is_liquid or is_piece):
        return False
    if not (QTY_MIN <= qty <= QTY_MAX):
        return False
    if is_liquid and not (UNIT_PRICE_MIN <= upw <= UNIT_PRICE_MAX):
        return False
    return True

# ==========================================
# 6. MAIN
# ==========================================

def run_keyword(keyword):
    print("\n" + "="*60)
    print(f"Keyword: {keyword} | Год: {SEARCH_YEAR}")
    print("-"*60)

    cached_list, processed = load_cache(keyword)
    all_records = cached_list if cached_list else []
    total_records = len(all_records) if cached_list else 0

    driver = make_driver()

    try:
        if cached_list:
            print(f"[1/2] Список восстановлен из чекпоинта: {len(all_records)} лотов "
                  f"(уже обработано ранее: {len(processed)})")
        else:
            print("[1/2] Сбор списка...")
            page = 1
            while page <= MAX_PAGES:
                if page > 1 and (page-1) % RESTART_EVERY == 0:
                    print(f"\n  🔄 Перезапуск браузера (стр.{page})...")
                    try: driver.quit()
                    except: pass
                    time.sleep(5)
                    driver = make_driver()

                items, total = parse_list_page(driver, page, keyword)
                if total and not total_records:
                    total_records = total
                    print(f"  Всего: {total} | страниц: {(total//50)+1}")
                if not items:
                    break
                all_records.extend(items)
                print(f"  итого: {len(all_records)}/{total_records}")
                if len(all_records) >= total_records > 0:
                    break
                page += 1
                pause(LIST_PAUSE_MIN, LIST_PAUSE_MAX)

            print(f"\nСобрано: {len(all_records)} лотов")
            save_cache(keyword, all_records, processed)

        print(f"\n[2/2] Детали по вкладкам + запись в БД...")
        limit = min(len(all_records), DETAIL_LIMIT)

        for i, rec in enumerate(all_records[:limit], 1):
            number = rec.get("number") or ""
            if number and number in processed:
                continue

            if i > 1 and (i-1) % RESTART_EVERY == 0:
                print(f"\n  🔄 Перезапуск браузера (лот {i})...")
                try: driver.quit()
                except: pass
                time.sleep(5)
                driver = make_driver()

            rec = parse_detail(driver, rec)
            all_records[i-1] = rec

            if passes_filter(rec):
                save_tender(rec)
                profit_str = f"{rec['net_profit']:,.0f} тг" if rec['net_profit'] else "нет данных"
                qty_str    = f"{rec['quantity']:,.0f} {rec['unit']}" if rec['quantity'] else "?"
                print(f"  [{i}/{limit}] {rec['number']} | {rec['region_name']} | "
                      f"{qty_str} | {rec['winner'][:20] if rec['winner'] else 'нет победителя'} | "
                      f"прибыль: {profit_str}")
            else:
                print(f"  [{i}/{limit}] {rec['number']} | пропущен (не прошёл фильтр)")

            if number:
                processed.add(number)
            if i % 20 == 0:
                save_cache(keyword, all_records, processed)

    finally:
        try: driver.quit()
        except: pass
        save_cache(keyword, all_records, processed)

    # Сводка считается из БД — верна независимо от того, сколько раз этот keyword перезапускался
    closed_deals, saved_count, total_vol, fact_sum, total_profit = keyword_summary_from_db(keyword)
    avg_price     = (fact_sum / total_vol) if total_vol else 0
    monthly       = total_profit / 12
    skipped_total = max(len(processed) - saved_count, 0)

    print("\n" + "="*60)
    print(f"Keyword: {keyword} | Год: {SEARCH_YEAR}")
    print("-"*60)
    print(f"Лотов собрано       : {len(all_records)}")
    print(f"Закупка состоялась  : {closed_deals}")
    print(f"Объём               : {total_vol:,.0f} единиц")
    print(f"Факт сумма оплат    : {fact_sum:,.0f} тг")
    print(f"Средняя цена/ед     : {avg_price:,.0f} тг")
    print(f"Наша потенц. прибыль: {total_profit:,.0f} тг")
    print(f"В месяц             : {monthly:,.0f} тг")
    print(f"Пропущено (мусор)   : {skipped_total}")
    print("="*60)

    clear_cache(keyword)
    mark_keyword_done(keyword)


def main():

    print("="*60)
    print("Парсер goszakup → Supabase v5.0 (реестр лотов, multi-keyword)")
    print(f"Ключевых слов: {len(KEYWORDS)} | Год: {SEARCH_YEAR} | Закупка состоялась")
    print("="*60)

    init_db()

    for keyword in KEYWORDS:
        if is_keyword_done(keyword):
            print(f"\n⏭  Keyword «{keyword}» уже полностью обработан ранее — пропускаю.")
            continue
        try:
            run_keyword(keyword)
        except Exception as e:
            print(f"\n‼️  Ошибка на keyword «{keyword}»: {type(e).__name__}: {e}")
            continue

    print("\n" + "="*60)
    print("ВСЕ KEYWORDS ОБРАБОТАНЫ")
    print("="*60)

if __name__ == "__main__":
    main()
