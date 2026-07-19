"""
✈️ Smart Flight Bot
- Aviasales: selenium-парсинг
- Skyscanner + Google Flights + Kayak: через RapidAPI (Sky Scrapper)
- Поиск прямых, стыковочных, маршрутов через хабы
"""

import os
import telebot
from telebot import types
import time
import threading
import re
import requests
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

# ══════════════════════════════════════════════════════
# ТОКЕНЫ
# ══════════════════════════════════════════════════════
TELEGRAM_TOKEN  = os.environ["TICKETS_TELEGRAM_TOKEN"]
RAPIDAPI_KEY    = os.environ["RAPIDAPI_KEY"]   # rapidapi.com → Sky Scrapper

CHECK_INTERVAL  = 1800
PAGE_WAIT       = 22

bot           = telebot.TeleBot(TELEGRAM_TOKEN)
is_monitoring = False
CHAT_ID       = None
timer_event   = threading.Event()

search_params = {
    "origin": "", "destination": "", "depart_date": "",
    "return_date": "", "max_price": 0, "passengers": 1,
    # Отель
    "hotel_max_night": 0,      # макс цена за ночь в ₸
    "hotel_districts": [],     # районы
    "hotel_name": "",          # конкретный отель
    "search_hotel": False,     # искать ли отель
}

# ══════════════════════════════════════════════════════
# ГОРОДА И ХАБЫ
# ══════════════════════════════════════════════════════
CITIES = {
    "астана": "NQZ", "нур-султан": "NQZ",
    "алматы": "ALA", "алма-ата": "ALA",
    "шымкент": "CIT", "актау": "SCO", "атырау": "GUW",
    "шэньчжэнь": "SZX", "шеньчжень": "SZX",
    "пекин": "PEK", "шанхай": "PVG", "гуанчжоу": "CAN",
    "гонконг": "HKG", "урумчи": "URC", "чэнду": "CTU",
    "дубай": "DXB", "абу-даби": "AUH", "доха": "DOH",
    "стамбул": "IST", "анталья": "AYT", "анкара": "ESB",
    "бангкок": "BKK", "сингапур": "SIN", "куала-лумпур": "KUL",
    "сеул": "ICN", "токио": "NRT", "дели": "DEL",
    "ташкент": "TAS", "бишкек": "FRU", "тбилиси": "TBS",
    "баку": "GYD", "москва": "SVO",
    "лондон": "LHR", "париж": "CDG", "франкфурт": "FRA",
    "амстердам": "AMS", "вена": "VIE", "берлин": "BER",
    "нью-йорк": "JFK", "лос-анджелес": "LAX",
    "бали": "DPS", "пхукет": "HKT",
}

KZ_CODES = {"NQZ","ALA","CIT","SCO","GUW"}

# Альтернативные коды для API которые не знают новые коды КЗ
ALT_CODES = {
    "NQZ": ["NQZ", "TSE"],   # Астана (старый код TSE)
    "ALA": ["ALA"],
    "CIT": ["CIT"],
}

def get_alt_codes(iata):
    """Возвращает список кодов для перебора в API."""
    return ALT_CODES.get(iata, [iata])
CN_CODES = {"SZX","PEK","PVG","CAN","HKG","URC","CTU"}
EU_CODES = {"LHR","CDG","FRA","AMS","VIE","BER","WAW","PRG"}

ALL_HUBS = [
    ("DXB","Дубай",        "Emirates/flydubai"),
    ("DOH","Доха",         "Qatar Airways"),
    ("AUH","Абу-Даби",     "Etihad"),
    ("IST","Стамбул",      "Turkish Airlines"),
    ("ICN","Сеул",         "Korean Air/Asiana"),
    ("BKK","Бангкок",      "Thai/AirAsia"),
    ("KUL","Куала-Лумпур", "AirAsia/Malaysia"),
    ("SIN","Сингапур",     "Singapore Airlines"),
    ("HKG","Гонконг",      "Cathay Pacific"),
    ("URC","Урумчи",       "China Southern"),
    ("NRT","Токио",        "ANA/JAL"),
    ("PEK","Пекин",        "Air China"),
    ("TAS","Ташкент",      "Uzbekistan Airways"),
    ("SVO","Москва",       "Аэрофлот"),
    ("FRA","Франкфурт",    "Lufthansa"),
]

def get_hubs(orig, dest):
    if orig in KZ_CODES and dest in CN_CODES:
        priority = {"DXB","DOH","ICN","BKK","KUL","HKG","URC","SIN"}
    elif orig in KZ_CODES and dest in EU_CODES:
        priority = {"DXB","IST","DOH","SVO"}
    else:
        priority = {"DXB","DOH","IST","ICN","BKK","SIN"}
    ordered = [h for h in ALL_HUBS if h[0] in priority and h[0] not in {orig,dest}]
    rest    = [h for h in ALL_HUBS if h[0] not in priority and h[0] not in {orig,dest}]
    return (ordered + rest)[:6]

def get_code(name):
    c = name.strip().lower()
    if len(c) == 3 and c.isascii() and c.isalpha():
        return c.upper()
    return CITIES.get(c, c.upper())

# ══════════════════════════════════════════════════════
# ПОСТРОЕНИЕ ССЫЛОК
# ══════════════════════════════════════════════════════
def ddmm_to_iso(s):
    if len(s) == 8:
        return f"{s[4:]}-{s[2:4]}-{s[:2]}"
    if len(s) == 4:
        return f"2026-{s[2:4]}-{s[:2]}"
    return s

def url_avia(o, d, dep, ret, pax, stops=""):
    base = f"https://www.aviasales.kz/search/{o}{dep}{d}{ret}{pax}"
    return base + (f"?stops={stops}&sort=price" if stops else "?sort=price")

def url_sky(o, d, dep, ret, pax):
    di = ddmm_to_iso(dep)
    ri = ddmm_to_iso(ret) if ret else ""
    if ri:
        return (f"https://www.skyscanner.com/transport/flights/{o}/{d}/"
                f"{di}/{ri}/?adults={pax}&currency=KZT&sort=price_asc")
    return (f"https://www.skyscanner.com/transport/flights/{o}/{d}/"
            f"{di}/?adults={pax}&currency=KZT&sort=price_asc")

def url_google(o, d, dep, ret, pax):
    di = ddmm_to_iso(dep)
    ri = ddmm_to_iso(ret) if ret else ""
    if ri:
        return (f"https://www.google.com/travel/flights?q=Flights+from+"
                f"{o}+to+{d}+on+{di}+returning+{ri}&adults={pax}&curr=KZT")
    return (f"https://www.google.com/travel/flights?q=Flights+from+"
            f"{o}+to+{d}+on+{di}&adults={pax}&curr=KZT")

def url_kayak(o, d, dep, ret, pax):
    di = ddmm_to_iso(dep)
    ri = ddmm_to_iso(ret) if ret else ""
    if ri:
        return f"https://www.kayak.com/flights/{o}-{d}/{di}/{ri}/{pax}adults?sort=price_a"
    return f"https://www.kayak.com/flights/{o}-{d}/{di}/{pax}adults?sort=price_a"

# ══════════════════════════════════════════════════════
# RAPIDAPI — Sky Scrapper (Skyscanner данные)
# ══════════════════════════════════════════════════════
# sky-scrapper для билетов
RAPID_HOST    = "sky-scrapper.p.rapidapi.com"
RAPID_HEADERS = {
    "X-RapidAPI-Key":  RAPIDAPI_KEY,
    "X-RapidAPI-Host": RAPID_HOST,
}

# booking-com15 для билетов И отелей
BOOKING15_HOST    = "booking-com15.p.rapidapi.com"
BOOKING15_HEADERS = {
    "X-RapidAPI-Key":  RAPIDAPI_KEY,
    "X-RapidAPI-Host": BOOKING15_HOST,
}

def booking15_search_flights(orig, dest, dep_iso, ret_iso, pax, stops="ECONOMY"):
    """
    Поиск билетов через booking-com15.
    Возвращает список [(цена, авиалиния, время_вылета, время_прилёта, прямая_ссылка, тип)]
    """
    import json
    try:
        # Пробуем альтернативные коды (NQZ может быть TSE в старых системах)
        orig_codes = get_alt_codes(orig)
        dest_codes = get_alt_codes(dest)
        orig_api = orig_codes[0]
        dest_api = dest_codes[0]

        legs = [{"fromId": f"{orig_api}.AIRPORT", "toId": f"{dest_api}.AIRPORT", "date": dep_iso}]
        if ret_iso:
            legs.append({"fromId": f"{dest_api}.AIRPORT", "toId": f"{orig_api}.AIRPORT", "date": ret_iso})

        r = requests.get(
            "https://booking-com15.p.rapidapi.com/api/v1/flights/getMinPriceMultiStops",
            params={
                "legs":          json.dumps(legs),
                "cabinClass":    "ECONOMY",
                "currency_code": "KZT",
                "adults":        str(pax),
            },
            headers=BOOKING15_HEADERS,
            timeout=20
        )
        data = r.json()

        results = []
        offers  = data.get("data", {}).get("flightOffers", [])

        for offer in offers:
            price_info = offer.get("priceBreakdown", {})
            total_kzt  = int(price_info.get("total", {}).get("units", 0))
            if not total_kzt:
                continue

            # Авиалиния и рейс
            segments   = offer.get("segments", [])
            airlines   = []
            dep_time   = ""
            arr_time   = ""
            stops_count = 0

            for seg in segments:
                legs_seg = seg.get("legs", [])
                stops_count += max(0, len(legs_seg) - 1)
                for leg in legs_seg:
                    carrier = leg.get("carriersData", [{}])[0]
                    airlines.append(carrier.get("name", ""))
                if legs_seg:
                    dep_time = legs_seg[0].get("departureTime", "")[:16].replace("T", " ")
                    arr_time = legs_seg[-1].get("arrivalTime", "")[:16].replace("T", " ")

            airline_str = " + ".join(filter(None, dict.fromkeys(airlines)))
            rtype = "direct" if stops_count == 0 else "stopover"

            # Ссылка на покупку — booking deeplink
            token = offer.get("token", "")
            if token:
                buy_url = (f"https://www.booking.com/flights/confirmation.html"
                           f"?token={token}&currency=KZT")
            else:
                dep_enc = dep_iso.replace("-","")
                ret_enc = ret_iso.replace("-","") if ret_iso else ""
                buy_url = (f"https://www.booking.com/flights/search.html"
                           f"?from={orig}&to={dest}&depart={dep_enc}"
                           f"&return={ret_enc}&adults={pax}&currency=KZT")

            results.append({
                "price":    total_kzt,
                "airline":  airline_str or "Неизвестно",
                "dep_time": dep_time,
                "arr_time": arr_time,
                "stops":    stops_count,
                "url":      buy_url,
                "type":     rtype,
            })
            print(f"[Booking15] {airline_str} {dep_time}→{arr_time} stops={stops_count} price={total_kzt}")

        return sorted(results, key=lambda x: x["price"])

    except Exception as e:
        print(f"[Booking15 flights] Ошибка: {e}")
        return []

def booking15_search_hotels(city_name, checkin_iso, checkout_iso, guests, hotel_name="", district=""):
    """
    Поиск отелей через booking-com15 API.
    Возвращает (прямая_ссылка, цена/ночь, итого, название).
    """
    try:
        # Шаг 1: получаем dest_id города
        query = hotel_name if hotel_name else f"{district} {city_name}".strip()
        r = requests.get(
            "https://booking-com15.p.rapidapi.com/api/v1/hotels/searchDestination",
            params={"query": query, "languagecode": "ru"},
            headers=BOOKING15_HEADERS,
            timeout=15
        )
        data = r.json()
        dest_list = data.get("data", [])
        if not dest_list:
            return None, None, None, query

        # Берём первый результат
        dest = dest_list[0]
        dest_id   = dest.get("dest_id", "")
        dest_type = dest.get("search_type", "city")

        # Шаг 2: поиск отелей
        r2 = requests.get(
            "https://booking-com15.p.rapidapi.com/api/v1/hotels/searchHotels",
            params={
                "dest_id":      dest_id,
                "search_type":  dest_type,
                "arrival_date": checkin_iso,
                "departure_date": checkout_iso,
                "adults":       str(guests),
                "room_qty":     "1",
                "currency_code":"KZT",
                "languagecode": "ru",
                "sort_by":      "popularity",
            },
            headers=BOOKING15_HEADERS,
            timeout=20
        )
        data2 = r2.json()
        hotels = data2.get("data", {}).get("hotels", [])

        if not hotels:
            return None, None, None, query

        # Ищем по названию если указано
        best = None
        if hotel_name:
            hn_lower = hotel_name.lower()
            for h in hotels:
                name = h.get("property", {}).get("name", "")
                if hn_lower in name.lower():
                    best = h
                    break
        if not best:
            best = hotels[0]

        prop      = best.get("property", {})
        full_name = prop.get("name", query)
        hotel_id  = prop.get("id", "")
        cc        = prop.get("countryCode", "cn").lower()

        # Цена
        price_info = best.get("priceBreakdown", {})
        gross      = price_info.get("grossPrice", {})
        total_kzt  = int(gross.get("value", 0))

        # Ночи
        try:
            from datetime import datetime
            nights = max(1, (datetime.strptime(checkout_iso, "%Y-%m-%d") -
                             datetime.strptime(checkin_iso, "%Y-%m-%d")).days)
        except:
            nights = 1

        ppn = total_kzt // nights if nights > 0 and total_kzt > 0 else 0

        # Прямая ссылка на отель
        slug = full_name.lower().replace(" ", "-")
        direct_url = (f"https://www.booking.com/hotel/{cc}/{slug}.ru.html"
                      f"?checkin={checkin_iso}&checkout={checkout_iso}"
                      f"&group_adults={guests}&no_rooms=1")

        print(f"[Booking15 hotels] {full_name}: {fp(ppn)} ₸/ночь × {nights} = {fp(total_kzt)} ₸")
        return direct_url, ppn, total_kzt, full_name

    except Exception as e:
        print(f"[Booking15 hotels] Ошибка: {e}")
        return None, None, None, query

def rapid_search_flights(orig, dest, dep_iso, ret_iso, pax, stops="any"):
    """
    Поиск через Sky Scrapper API.
    stops: "direct" | "1stop" | "any"
    Возвращает список цен в тенге или пустой список.
    """
    try:
        # Известные entityId — не делаем лишних запросов
        KNOWN_ENTITIES = {
            "NQZ": ("NQZ", "95673529"),
            "ALA": ("ALA", "95673487"),
            "SZX": ("SZX", "95674770"),
            "PEK": ("PEK", "95674655"),
            "PVG": ("PVG", "95674753"),
            "CAN": ("CAN", "95674547"),
            "HKG": ("HKG", "95674558"),
            "URC": ("URC", "95674791"),
            "CTU": ("CTU", "95674549"),
            "DXB": ("DXB", "95673506"),
            "DOH": ("DOH", "95673715"),
            "AUH": ("AUH", "95673488"),
            "IST": ("IST", "95673617"),
            "ICN": ("ICN", "95674568"),
            "BKK": ("BKK", "95674541"),
            "KUL": ("KUL", "95674604"),
            "SIN": ("SIN", "95674760"),
            "NRT": ("NRT", "95674644"),
            "LHR": ("LON", "95565050"),
            "CDG": ("PAR", "95565041"),
            "FRA": ("FRA", "95565026"),
            "SVO": ("SVO", "95673638"),
            "TAS": ("TAS", "95673672"),
            "FRU": ("FRU", "95673521"),
            "GYD": ("GYD", "95673512"),
            "TBS": ("TBS", "95673669"),
        }

        def get_entity(code):
            if code in KNOWN_ENTITIES:
                return KNOWN_ENTITIES[code]
            try:
                r = requests.get(
                    "https://sky-scrapper.p.rapidapi.com/api/v1/flights/searchAirport",
                    params={"query": code, "locale": "en-US"},
                    headers=RAPID_HEADERS, timeout=15
                )
                items = r.json().get("data", [])
                for item in items:
                    if item.get("skyId","").upper() == code.upper():
                        return (item.get("skyId", code), item.get("entityId",""))
                if items:
                    return (items[0].get("skyId", code), items[0].get("entityId",""))
            except Exception as e:
                print(f"[get_entity {code}] {e}")
            return (code, "")

        orig_sky, orig_id = get_entity(orig)
        dest_sky, dest_id = get_entity(dest)
        if not orig_id or not dest_id:
            print(f"[RapidAPI] Не найден entityId для {orig} или {dest}")
            return []

        # Шаг 2: поиск рейсов
        params = {
            "originSkyId":        orig_sky,
            "destinationSkyId":   dest_sky,
            "originEntityId":     orig_id,
            "destinationEntityId":dest_id,
            "date":               dep_iso,
            "adults":             str(pax),
            "currency":           "KZT",
            "market":             "KZ",
            "locale":             "ru-RU",
            "sortBy":             "price_high",
            "limit":              "10",
        }
        if ret_iso:
            params["returnDate"] = ret_iso

        # Фильтр пересадок
        if stops == "direct":
            params["stops"] = "direct"
        elif stops == "1stop":
            params["stops"] = "1stop"

        endpoint = ("https://sky-scrapper.p.rapidapi.com/api/v2/flights/searchFlightsComplete"
                    if ret_iso else
                    "https://sky-scrapper.p.rapidapi.com/api/v2/flights/searchFlightsComplete")

        r = requests.get(endpoint, params=params, headers=RAPID_HEADERS, timeout=30)
        data = r.json()

        prices = []
        itineraries = data.get("data", {}).get("itineraries", [])
        for it in itineraries:
            raw = it.get("price", {}).get("raw", 0)
            if raw and raw > 0:
                prices.append(int(raw))

        print(f"[RapidAPI {orig}→{dest} stops={stops}] prices={sorted(prices)[:3]}")
        return sorted(prices)

    except Exception as e:
        print(f"[RapidAPI] Ошибка: {e}")
        return []

# ══════════════════════════════════════════════════════
# AVIASALES — selenium парсинг
# ══════════════════════════════════════════════════════
def make_browser():
    opts = Options()
    for a in ["--headless","--disable-gpu","--no-sandbox",
              "--disable-dev-shm-usage","--window-size=1920,1080",
              "--disable-blink-features=AutomationControlled"]:
        opts.add_argument(a)
    opts.add_experimental_option("excludeSwitches",["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    opts.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
    drv = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=opts)
    drv.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument",
        {"source":"Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"})
    return drv

def fetch_avia(url):
    """Парсит минимальную цену с Aviasales. Возвращает (min|None, top3)."""
    drv = None
    try:
        drv = make_browser()
        drv.get(url)
        try:
            WebDriverWait(drv, PAGE_WAIT).until(
                EC.presence_of_element_located(
                    (By.XPATH, "//*[contains(text(),'₸')]")))
        except:
            time.sleep(PAGE_WAIT)

        text = BeautifulSoup(drv.page_source, "html.parser").get_text(" ")
        vals = []
        for m in re.findall(
                r'(\d{1,3}(?:[\s\u202f\xa0]\d{3})+)\s*(?:₸|тг\.?)', text, re.I):
            v = int(re.sub(r"\D","",m))
            if 30_000 < v < 10_000_000:
                vals.append(v)
        if not vals:
            return None, []
        vals.sort()
        mn = vals[0]
        return (mn if mn <= search_params["max_price"] else None), vals[:3]
    except Exception as e:
        print(f"[Aviasales] {e}")
        return None, []
    finally:
        if drv: drv.quit()

# ══════════════════════════════════════════════════════
# ПАРСИНГ ЦЕНЫ ОТЕЛЯ С BOOKING.COM
# ══════════════════════════════════════════════════════
def search_hotel_by_name(hotel_name, city, checkin_iso, checkout_iso, guests):
    """
    Ищет конкретный отель через booking-com15 API (прямая ссылка + цена).
    Fallback на selenium если API не дал результат.
    """
    # Сначала пробуем через booking-com15
    url, ppn, total, name = booking15_search_hotels(
        city, checkin_iso, checkout_iso, guests, hotel_name=hotel_name)
    if url and ppn:
        return url, ppn, total, name

    # Fallback — старый метод через RapidAPI Booking
    """
    try:
        # Шаг 1: поиск отеля по названию
        r = requests.get(
            "https://booking-com.p.rapidapi.com/v1/hotels/search-by-coordinates",
            params={
                "locale": "ru",
                "room_number": "1",
                "checkin_date": checkin_iso,
                "checkout_date": checkout_iso,
                "filter_by_currency": "KZT",
                "adults_number": str(guests),
                "units": "metric",
                "order_by": "popularity",
                "latitude": "0",
                "longitude": "0",
            },
            headers={
                "X-RapidAPI-Key": RAPIDAPI_KEY,
                "X-RapidAPI-Host": "booking-com.p.rapidapi.com",
            },
            timeout=15
        )
        # Используем text search вместо coordinates
        r2 = requests.get(
            "https://booking-com.p.rapidapi.com/v1/hotels/search",
            params={
                "locale": "ru",
                "dest_type": "city",
                "dest_id": city,
                "room_number": "1",
                "checkin_date": checkin_iso,
                "checkout_date": checkout_iso,
                "filter_by_currency": "KZT",
                "adults_number": str(guests),
                "order_by": "price",
                "units": "metric",
                "search_filter": hotel_name,
            },
            headers={
                "X-RapidAPI-Key": RAPIDAPI_KEY,
                "X-RapidAPI-Host": "booking-com.p.rapidapi.com",
            },
            timeout=15
        )
        data = r2.json()
        results = data.get("result", [])

        # Ищем отель с похожим названием
        hotel_name_lower = hotel_name.lower()
        best = None
        for h in results:
            name = h.get("hotel_name", "")
            if hotel_name_lower in name.lower() or name.lower() in hotel_name_lower:
                best = h
                break
        if not best and results:
            best = results[0]  # берём первый если точного совпадения нет

        if best:
            hotel_id   = best.get("hotel_id")
            full_name  = best.get("hotel_name", hotel_name)
            price_raw  = best.get("min_total_price", 0)
            price_ppn  = best.get("price_breakdown", {}).get("gross_price", 0)
            url        = best.get("url", "")

            if not url and hotel_id:
                url = f"https://www.booking.com/hotel/cn/hotel-{hotel_id}.ru.html"

            # Считаем ночи
            try:
                from datetime import datetime
                nights = max(1, (datetime.strptime(checkout_iso, "%Y-%m-%d") -
                                 datetime.strptime(checkin_iso, "%Y-%m-%d")).days)
            except:
                nights = 1

            total = int(price_raw) if price_raw else 0
            ppn   = total // nights if nights > 0 and total > 0 else int(price_ppn or 0)

            print(f"[HotelAPI] Найден: {full_name}, {fp(ppn)} ₸/ночь, итого {fp(total)} ₸")
            return url, ppn, total, full_name

    except Exception as e:
        print(f"[HotelAPI] Ошибка: {e}")

    return None, None, None, hotel_name
    """
    return None, None, None, hotel_name

def fetch_hotel_price(city, checkin_iso, checkout_iso, guests, district="", hotel_name=""):
    """Парсит минимальную цену с Booking.com. Возвращает (цена/ночь, итого, название)."""
    query = f"{hotel_name} {city}".strip() if hotel_name else (
            f"{district} {city}".strip() if district else city)
    q_enc = query.replace(" ", "+")

    try:
        from datetime import datetime
        nights = max(1, (datetime.strptime(checkout_iso, "%Y-%m-%d") -
                         datetime.strptime(checkin_iso, "%Y-%m-%d")).days)
    except:
        nights = 1

    url = (f"https://www.booking.com/searchresults.ru.html"
           f"?ss={q_enc}&checkin={checkin_iso}&checkout={checkout_iso}"
           f"&group_adults={guests}&no_rooms=1&order=price")

    drv = None
    try:
        drv = make_browser()
        drv.get(url)
        try:
            WebDriverWait(drv, PAGE_WAIT).until(
                EC.presence_of_element_located(
                    (By.XPATH, "//*[contains(@data-testid,'price') or "
                               "contains(text(),'₸') or contains(text(),'KZT')]")))
        except:
            time.sleep(PAGE_WAIT)

        text = BeautifulSoup(drv.page_source, "html.parser").get_text(" ")

        vals = []
        for m in re.findall(r'(\d{1,3}(?:[\s\u202f\xa0,]\d{3})+)\s*(?:₸|KZT|тг\.?)', text, re.I):
            v = int(re.sub(r"\D","",m))
            if 5_000 < v < 50_000_000:
                vals.append(v)

        if not vals:
            for m in re.findall(r'\b(\d{4,8})\b', text):
                v = int(m)
                if 10_000 < v < 5_000_000:
                    vals.append(v)

        if not vals:
            print(f"[Hotel] Цены не найдены: {query}")
            return None, None, query

        vals.sort()
        min_val = vals[0]

        # Booking показывает цену за весь период
        if nights > 1 and min_val > 50_000:
            ppn   = min_val // nights
            total = min_val
        else:
            ppn   = min_val
            total = min_val * nights

        # Название первого отеля
        found_name = query
        try:
            el = drv.find_element(By.CSS_SELECTOR,
                "[data-testid='title'], .sr-hotel__name, h3.e6e585da68")
            found_name = el.text.strip()[:60]
        except:
            pass

        print(f"[Hotel] {query} → {fp(ppn)} ₸/ночь × {nights} = {fp(total)} ₸")
        return ppn, total, found_name

    except Exception as e:
        print(f"[Hotel] Ошибка: {e}")
        return None, None, query
    finally:
        if drv: drv.quit()

# ══════════════════════════════════════════════════════
# ОСНОВНАЯ ПРОВЕРКА
# ══════════════════════════════════════════════════════
def run_check():
    p   = search_params
    o, d = p["origin"], p["destination"]
    dep, ret, pax = p["depart_date"], p["return_date"], p["passengers"]
    dep_iso = ddmm_to_iso(dep)
    ret_iso = ddmm_to_iso(ret) if ret else ""
    maxp    = p["max_price"]

    hits  = []
    shown = []

    # ── 1. Aviasales прямые (selenium) ──
    u = url_avia(o, d, dep, ret, pax, "0")
    mn, top = fetch_avia(u)
    print(f"[DIRECT Aviasales] {mn} / {top}")
    shown.append(("direct","🟠 Aviasales", top[0] if top else 0, u))
    if mn:
        hits.append(("direct","✈️ Прямой — Aviasales", mn, u, ""))

    # ── 2. Aviasales стыковочные (selenium) ──
    u = url_avia(o, d, dep, ret, pax, "1,2")
    mn, top = fetch_avia(u)
    print(f"[STOP Aviasales] {mn} / {top}")
    shown.append(("stopover","🟠 Aviasales", top[0] if top else 0, u))
    if mn:
        hits.append(("stopover","🔄 Стыковочный — Aviasales", mn, u, ""))

    # ── 3. Skyscanner прямые (RapidAPI) ──
    prices = rapid_search_flights(o, d, dep_iso, ret_iso, pax, "direct")
    u = url_sky(o, d, dep, ret, pax)
    if prices:
        mn = prices[0]
        shown.append(("direct","🟣 Skyscanner", mn, u))
        if mn <= maxp:
            hits.append(("direct","✈️ Прямой — Skyscanner", mn, u, ""))
    else:
        shown.append(("direct","🟣 Skyscanner", 0, u))

    # ── 4. Skyscanner стыковочные (RapidAPI) ──
    prices = rapid_search_flights(o, d, dep_iso, ret_iso, pax, "any")
    if prices:
        mn = prices[0]
        shown.append(("stopover","🟣 Skyscanner", mn, u))
        if mn <= maxp:
            hits.append(("stopover","🔄 Стыковочный — Skyscanner", mn, u, ""))

    # ── 5. Booking15 — конкретные рейсы со ссылками на покупку ──
    u_kayak = url_kayak(o, d, dep, ret, pax)
    b15_offers = booking15_search_flights(o, d, dep_iso, ret_iso, pax)
    for offer in b15_offers[:5]:  # топ-5 предложений
        pr    = offer["price"]
        lbl   = (f"{'✈️ Прямой' if offer['stops']==0 else '🔄 Стыковочный'} "
                 f"— {offer['airline']}")
        if offer["dep_time"]:
            lbl += f" ({offer['dep_time']}→{offer['arr_time']})"
        rtype = offer["type"]
        shown.append((rtype, f"🔵 Booking ({offer['airline']})", pr, offer["url"]))
        if pr <= maxp:
            hits.append((rtype, lbl, pr, offer["url"], ""))

    # ── 6. Google Flights ссылка (не парсится нигде) ──
    u_google = url_google(o, d, dep, ret, pax)
    # Добавляем в shown для показа в инфо-сообщении
    shown.append(("direct","🔵 Google Flights", 0, u_google))

    # ── 7. Два билета через хаб (Aviasales) ──
    for hcode, hname, hline in get_hubs(o, d):
        u1 = url_avia(o, hcode, dep, "", pax)
        u2 = url_avia(hcode, d, dep, ret, pax)
        m1, t1 = fetch_avia(u1)
        m2, t2 = fetch_avia(u2)
        c1 = m1 or (t1[0] if t1 else None)
        c2 = m2 or (t2[0] if t2 else None)
        if c1 and c2:
            total = c1 + c2
            label = f"🛑 2 билета через {hname} ({hline})"
            shown.append(("split", hname, total, u1))
            if total <= maxp and m1 and m2:
                hits.append(("split", label, total, u1, u2))

    return hits, shown

# ══════════════════════════════════════════════════════
# ФОРМАТИРОВАНИЕ
# ══════════════════════════════════════════════════════
def fp(n): return f"{n:,}".replace(",", " ")
ORDER = {"direct":0,"stopover":1,"split":2}

def msg_found(hits):
    p    = search_params
    hits = sorted(hits, key=lambda x: (ORDER.get(x[0],9), x[2]))
    best = hits[0]

    MONTHS = {"01":"янв","02":"фев","03":"мар","04":"апр","05":"май","06":"июн",
              "07":"июл","08":"авг","09":"сент","10":"окт","11":"ноя","12":"дек"}
    def pdate(ddmm):
        if not ddmm or len(ddmm)<4: return ddmm
        return f"{ddmm[:2]} {MONTHS.get(ddmm[2:4], ddmm[2:4])} 2026"

    city_map = {v: k.capitalize() for k, v in CITIES.items()}
    orig_name = city_map.get(p["origin"], p["origin"])
    dest_name = city_map.get(p["destination"], p["destination"])

    msg = (f"🔥 <b>БИЛЕТЫ В БЮДЖЕТЕ!</b>\n\n"
           f"✈️ <b>{orig_name} → {dest_name}</b>\n"
           f"📅 {pdate(p['depart_date'])} → {pdate(p['return_date']) if p['return_date'] else 'в одну сторону'}\n"
           f"👥 {p['passengers']} пасс. | 💰 лимит {fp(p['max_price'])} ₸\n\n"
           f"🏆 <b>Лучший вариант:</b>\n"
           f"{best[1]}\n"
           f"💰 <b>{fp(best[2])} ₸</b>\n"
           f"🛒 <a href='{best[3]}'>Купить билет →</a>\n")
    if best[4]:
        msg += f"🛒 <a href='{best[4]}'>Купить билет 2 (хаб→назначение) →</a>\n"

    if len(hits) > 1:
        msg += "\n📋 <b>Все варианты в бюджете:</b>\n"
        for rt, lbl, pr, u1, u2 in sorted(hits[1:], key=lambda x: x[2])[:8]:
            msg += f"\n{lbl}\n💰 <b>{fp(pr)} ₸</b> | 🛒 <a href='{u1}'>Купить →</a>\n"
            if u2:
                msg += f"🛒 <a href='{u2}'>Купить билет 2 →</a>\n"
    return msg

def msg_empty(shown):
    p   = search_params
    msg = f"😔 <b>Дешевле {fp(p['max_price'])} ₸ пока нет.</b>\n\n📈 <b>Текущие минимумы:</b>\n"

    best = {}
    for rt, name, pr, url in shown:
        if pr > 0 and (rt not in best or pr < best[rt][0]):
            best[rt] = (pr, name, url)

    icons = {"direct":"✈️ Прямые","stopover":"🔄 Стыковочные","split":"🛑 Через хаб"}
    for rt, label in icons.items():
        if rt in best:
            pr, name, url = best[rt]
            msg += f"  {label}: от <b>{fp(pr)} ₸</b> ({name})\n"

    # Google Flights — всегда добавляем ссылку
    u_google = url_google(
        p["origin"], p["destination"],
        p["depart_date"], p["return_date"], p["passengers"])
    msg += f"\n🔵 <a href='{u_google}'>Проверить Google Flights вручную</a>\n"
    msg += "\n⏰ Следующая проверка через 30 минут."
    return msg

# ══════════════════════════════════════════════════════
# ФОНОВЫЙ МОНИТОРИНГ
# ══════════════════════════════════════════════════════
def monitor_loop():
    global is_monitoring, CHAT_ID
    while True:
        if is_monitoring and CHAT_ID:
            try:
                bot.send_message(CHAT_ID,
                    "🔍 <b>Начинаю проверку...</b>\n"
                    "Aviasales (браузер) + Skyscanner/Kayak (API) + хабы\n"
                    "⏳ Займёт несколько минут.",
                    parse_mode="HTML", reply_markup=kb())

                hits, shown = run_check()

                if search_params.get("search_hotel"):
                    # Отель ищем ВСЕГДА — и когда билеты в бюджете, и когда нет
                    msg = msg_combined(hits, shown)
                    bot.send_message(CHAT_ID, msg,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        reply_markup=kb())
                    if hits:
                        is_monitoring = False
                        bot.send_message(CHAT_ID,
                            "✅ Билеты в бюджете найдены! Мониторинг завершён.\n"
                            "Для нового поиска отправь параметры заново.",
                            reply_markup=kb())
                    else:
                        if timer_event.is_set():
                            bot.send_message(CHAT_ID,
                                "⏰ Билеты пока дороже лимита. Слежу дальше каждые 30 минут.",
                                reply_markup=kb())
                else:
                    if hits:
                        bot.send_message(CHAT_ID, msg_found(hits),
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                            reply_markup=kb())
                        is_monitoring = False
                        bot.send_message(CHAT_ID,
                            "✅ Мониторинг завершён — билеты найдены!\n"
                            "Для нового поиска отправь параметры заново.",
                            reply_markup=kb())
                    else:
                        if timer_event.is_set():
                            bot.send_message(CHAT_ID, msg_empty(shown),
                                parse_mode="HTML", reply_markup=kb())

            except Exception as e:
                print(f"[Monitor] {e}")
                if CHAT_ID:
                    bot.send_message(CHAT_ID,
                        f"⚠️ Ошибка при проверке: {e}\nПопробую снова через 30 минут.",
                        reply_markup=kb())

        timer_event.clear()
        timer_event.wait(CHECK_INTERVAL)

# ══════════════════════════════════════════════════════
# КЛАВИАТУРА
# ══════════════════════════════════════════════════════
def kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=1)
    m.add(
        types.KeyboardButton("🔍 Проверить сейчас"),
        types.KeyboardButton("📊 Статус"),
        types.KeyboardButton("🏨 Найти отель"),
        types.KeyboardButton("⏹ Остановить мониторинг"),
        types.KeyboardButton("ℹ️ Помощь / Формат команды"),
    )
    return m

# ══════════════════════════════════════════════════════
# ОБРАБОТЧИКИ
# ══════════════════════════════════════════════════════
HELP_TEXT = (
    "📖 <b>Формат команды:</b>\n"
    "<code>ОТКУДА КУДА ДАТА_ТУДА ДАТА_ОБРАТНО ЦЕНА [ПАССАЖИРЫ]</code>\n\n"
    "📌 <b>Примеры:</b>\n"
    "<code>Астана Шэньчжэнь 25092026 23102026 500000 2</code>\n"
    "<code>Алматы Дубай 01072026 10072026 300000</code>\n"
    "<code>NQZ BKK 15082026 - 250000</code>\n\n"
    "💡 Дата — DDMMYYYY\n"
    "💡 Без обратного билета — поставь <code>-</code>\n"
    "💡 Пассажиры — необязательно (по умолчанию 1)\n\n"
    "🔍 <b>Что ищу:</b>\n"
    "  ✈️ Прямые\n"
    "  🔄 Стыковочные (один билет)\n"
    "  🛑 Два билета через хаб\n\n"
    "📡 <b>Платформы:</b>\n"
    "  🟠 Aviasales (браузер)\n"
    "  🟣 Skyscanner (API)\n"
    "  🟡 Kayak (API)\n"
    "  🔵 Google Flights (ссылка)\n\n"
    "⏱ Проверка каждые 30 минут\n\n"
    "🏨 <b>Поиск отелей:</b>\n"
    "<code>Отель ГОРОД ЗАЕЗД ВЫЕЗД ГОСТЕЙ [РАЙОН1 РАЙОН2 ...]</code>\n\n"
    "📌 <b>Примеры отелей:</b>\n"
    "<code>Отель Шэньчжэнь 25092026 23102026 2 Хуаду Наньшань</code>\n"
    "<code>Отель Анталья 01072026 10072026 2 Белек Кемер</code>\n"
    "<code>Отель Дубай 15082026 22082026 1 Марина Даунтаун</code>\n\n"
    "💡 Районов можно указать до 6 штук\n"
    "💡 Без района — покажу популярные районы города\n\n"
    "📡 <b>Платформы отелей:</b> Booking · Agoda · Hotels.com · TripAdvisor"
)

@bot.message_handler(commands=["start"])
def cmd_start(m):
    bot.send_message(m.chat.id,
        "✈️ <b>Smart Flight Bot</b>\n\n"
        "Отправь параметры — начну мониторить цены каждые 30 минут.\n"
        "Как только найду в бюджете — пришлю уведомление!\n\n"
        + HELP_TEXT,
        parse_mode="HTML", reply_markup=kb())

@bot.message_handler(content_types=["text"])
def handle(m):
    global is_monitoring, CHAT_ID
    text    = m.text.strip()
    chat_id = m.chat.id
    CHAT_ID = chat_id

    if text == "⏹ Остановить мониторинг":
        is_monitoring = False
        bot.send_message(chat_id, "🛑 Мониторинг остановлен.", reply_markup=kb())
        return

    if text == "🏨 Найти отель":
        p = search_params
        if p.get("destination"):
            city = p["destination"]
            # Определяем название города по коду
            city_names = {v: k.capitalize() for k, v in CITIES.items()}
            city_name = city_names.get(city, city)
            popular = get_districts(city_name.lower())
            msg = (f"🏨 <b>Поиск отеля в {city_name}</b>\n\n"
                   f"Отправь команду:\n"
                   f"<code>Отель {city_name} ДАТА_ЗАЕЗДА ДАТА_ВЫЕЗДА ГОСТЕЙ [РАЙОНЫ]</code>\n\n")
            if popular:
                msg += f"📍 <b>Популярные районы {city_name}:</b>\n"
                for i, d in enumerate(popular, 1):
                    msg += f"  {i}. {d}\n"
                msg += f"\nПример:\n<code>Отель {city_name} {p.get('depart_date','01012026')} {p.get('return_date','10012026')} {p.get('passengers',1)} {popular[0]}</code>"
            bot.send_message(chat_id, msg, parse_mode="HTML", reply_markup=kb())
        else:
            bot.send_message(chat_id,
                "🏨 <b>Поиск отеля</b>\n\nПример:\n"
                "<code>Отель Шэньчжэнь 25092026 23102026 2 Хуаду Наньшань</code>\n"
                "<code>Отель Анталья 01072026 10072026 2 Белек Кемер</code>",
                parse_mode="HTML", reply_markup=kb())
        return

    if text == "🔍 Проверить сейчас":
        if not is_monitoring:
            bot.send_message(chat_id,
                "❗ Мониторинг не активен.\n"
                "Сначала отправь параметры:\n"
                "<code>Астана Шэньчжэнь 25092026 23102026 500000 2</code>",
                parse_mode="HTML", reply_markup=kb())
            return
        def check_now():
            global is_monitoring
            try:
                p = search_params
                bot.send_message(chat_id,
                    f"🔍 <b>Внеплановая проверка...</b>\n"
                    f"✈️ {p['origin']} → {p['destination']}\n"
                    f"💰 Лимит: {fp(p['max_price'])} ₸\n⏳ Подождите.",
                    parse_mode="HTML", reply_markup=kb())
                hits, shown = run_check()
                if search_params.get("search_hotel"):
                    msg = msg_combined(hits, shown)
                    bot.send_message(chat_id, msg,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        reply_markup=kb())
                    if hits:
                        is_monitoring = False
                elif hits:
                    bot.send_message(chat_id, msg_found(hits),
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        reply_markup=kb())
                    is_monitoring = False
                else:
                    bot.send_message(chat_id, msg_empty(shown),
                        parse_mode="HTML", reply_markup=kb())
            except Exception as e:
                bot.send_message(chat_id, f"⚠️ Ошибка: {e}", reply_markup=kb())
        threading.Thread(target=check_now, daemon=True).start()
        return

    if text == "📊 Статус":
        p = search_params
        if is_monitoring:
            msg = (f"🟢 <b>МОНИТОРИНГ АКТИВЕН</b>\n\n"
                   f"✈️ <b>{p['origin']} → {p['destination']}</b>\n"
                   f"📅 Туда: <b>{p['depart_date']}</b>\n"
                   f"↩️ Обратно: <b>{p['return_date'] or 'в одну сторону'}</b>\n"
                   f"👥 Пассажиров: <b>{p['passengers']}</b>\n"
                   f"💰 Лимит: <b>{fp(p['max_price'])} ₸</b>\n\n"
                   f"📡 Aviasales · Skyscanner · Kayak · Google\n"
                   f"⏱ Каждые 30 минут")
        else:
            msg = ("🔴 <b>Мониторинг не активен.</b>\n\n"
                   "Пример:\n"
                   "<code>Астана Шэньчжэнь 25092026 23102026 500000 2</code>")
        bot.send_message(chat_id, msg, parse_mode="HTML", reply_markup=kb())
        return

    if text == "ℹ️ Помощь / Формат команды":
        bot.send_message(chat_id, HELP_TEXT, parse_mode="HTML", reply_markup=kb())
        return

    # ── Команда отеля ──
    if text.lower().startswith("отель "):
        parts = text.split()
        handle_hotel_search(chat_id, parts)
        return

    # ── Парсинг параметров билетов ──
    parts = text.split()

    def smart_parse(parts):
        """
        Строгий парсер:
        parts[0] = откуда
        parts[1] = куда
        parts[2] = дата туда (DDMMYYYY, строго 8 цифр)
        parts[3] = дата обратно (DDMMYYYY или -)
        parts[4] = цена (только цифры, >= 4 знаков)
        parts[5] = пассажиры (1 цифра, необязательно)
        parts[6+] = параметры отеля
        """
        if len(parts) < 5:
            return None

        cities = parts[:2]

        # Даты — строго проверяем формат DDMMYYYY или -
        dep_raw = parts[2]
        ret_raw = parts[3] if len(parts) > 3 else "-"

        dep_digits = re.sub(r"\D","",dep_raw)
        if len(dep_digits) != 8 and dep_raw != "-":
            return None  # неверный формат даты

        ret_digits = re.sub(r"\D","",ret_raw)
        if len(ret_digits) != 8 and ret_raw != "-":
            return None

        dates = [dep_raw, ret_raw]

        # Цена — parts[4], только цифры
        if len(parts) < 5:
            return None
        price_str = re.sub(r"\D","",parts[4])
        if not price_str or len(price_str) < 4:
            return None

        # Пассажиры — parts[5] если это 1 цифра и нет "отель:"
        pax_str = "1"
        if len(parts) > 5:
            chunk = parts[5]
            if chunk.isdigit() and len(chunk) == 1 and not chunk.lower().startswith("отель"):
                pax_str = chunk

        return cities + dates + [price_str, pax_str]

    parsed = smart_parse(parts)
    if not parsed:
        bot.send_message(chat_id,
            "❓ Не распознал команду.\n\n"
            "Пример:\n"
            "<code>Астана Шэньчжэнь 25092026 23102026 500000 2</code>",
            parse_mode="HTML", reply_markup=kb())
        return

    try:
        orig = get_code(parsed[0])
        dest = get_code(parsed[1])
        dep  = parsed[2][:4] if parsed[2] != "-" else ""
        ret  = parsed[3][:4] if parsed[3] != "-" else ""
        maxp = int(re.sub(r"\D","",parsed[4]))
        pax  = int(parsed[5]) if len(parsed) >= 6 else 1

        if not dep:
            raise ValueError("Укажите дату вылета")
        if pax < 1 or pax > 9:
            raise ValueError("Пассажиров: от 1 до 9")
        if maxp < 10_000:
            raise ValueError("Лимит слишком мал")

        # Парсим параметры отеля из команды
        # Формат доп параметров: отель:50000 Хуаду Наньшань ИЛИ отель:Marriott
        hotel_ppn    = 0
        hotel_dist   = []
        hotel_nm     = ""
        search_hotel = False

        raw_text = text  # оригинальный текст для поиска отель:
        hotel_match = re.search(r"отель:(\S+)", raw_text, re.I)
        if hotel_match:
            search_hotel = True
            val = hotel_match.group(1)
            digits = re.sub(r"\D","",val)
            if digits and val == digits:
                hotel_ppn = int(digits)
            else:
                hotel_nm = val
            # Районы — слова после отель:XXX
            after = raw_text[hotel_match.end():].strip()
            hotel_dist = after.split()[:6]

        search_params.update({
            "origin": orig, "destination": dest,
            "depart_date": dep, "return_date": ret,
            "max_price": maxp, "passengers": pax,
            "hotel_max_night": hotel_ppn,
            "hotel_districts": hotel_dist,
            "hotel_name": hotel_nm,
            "search_hotel": search_hotel,
        })
        is_monitoring = True

        hubs = get_hubs(orig, dest)
        hub_names = ", ".join(h[1] for h in hubs)

        hotel_info = ""
        if search_hotel:
            hotel_info = f"\n  🏨 Отель в {dest}"
            if hotel_ppn:
                hotel_info += f" до {fp(hotel_ppn)} ₸ за всё время"
            if hotel_nm:
                hotel_info += f" — {hotel_nm}"
            if hotel_dist:
                hotel_info += f" ({', '.join(hotel_dist)})"

        # Красивые даты: "2509" → "25 сент 2026"
        MONTHS = {
            "01":"янв","02":"фев","03":"мар","04":"апр",
            "05":"май","06":"июн","07":"июл","08":"авг",
            "09":"сент","10":"окт","11":"ноя","12":"дек"
        }
        def pretty_date(ddmm):
            if not ddmm or len(ddmm) < 4:
                return ddmm
            return f"{ddmm[:2]} {MONTHS.get(ddmm[2:4], ddmm[2:4])} 2026"

        # Читаемые названия городов
        city_names_map = {v: k.capitalize() for k, v in CITIES.items()}
        orig_name = city_names_map.get(orig, orig)
        dest_name = city_names_map.get(dest, dest)

        bot.send_message(chat_id,
            f"✅ <b>Принято! Начинаю мониторинг.</b>\n\n"
            f"✈️ <b>{orig_name} ({orig}) → {dest_name} ({dest})</b>\n"
            f"📅 Туда: <b>{pretty_date(dep)}</b>  |  Обратно: <b>{pretty_date(ret) if ret else '—'}</b>\n"
            f"👥 Пассажиров: <b>{pax}</b>\n"
            f"💰 Лимит билеты: <b>{fp(maxp)} ₸</b>\n\n"
            f"🔍 <b>Проверяю:</b>\n"
            f"  ✈️ Прямые — Aviasales + Skyscanner\n"
            f"  🔄 Стыковочные — Aviasales + Skyscanner + Kayak\n"
            f"  🛑 2 билета через: {hub_names}"
            f"{hotel_info}\n\n"
            f"⏳ Запускаю первую проверку...",
            parse_mode="HTML", reply_markup=kb())

        timer_event.set()

    except ValueError as e:
        bot.send_message(chat_id,
            f"❌ Ошибка: {e}\n\n"
            "Пример: <code>Астана Шэньчжэнь 25092026 23102026 500000 2</code>",
            parse_mode="HTML", reply_markup=kb())

# ══════════════════════════════════════════════════════
# КОМБИНИРОВАННЫЙ РЕЗУЛЬТАТ: БИЛЕТЫ + ОТЕЛЬ
# ══════════════════════════════════════════════════════
def msg_combined(hits, shown):
    """Парсит цену отеля с Booking, формирует итоговое сообщение билеты+отель."""
    p = search_params
    o, d = p["origin"], p["destination"]
    dep, ret = p["depart_date"], p["return_date"]
    pax = p["passengers"]
    hotel_ppn = p.get("hotel_max_night", 0)
    districts = p.get("hotel_districts", [])
    hotel_name = p.get("hotel_name", "")

    # Ночей между датами
    try:
        from datetime import datetime
        d1 = datetime.strptime(ddmm_to_iso(dep), "%Y-%m-%d")
        d2 = datetime.strptime(ddmm_to_iso(ret), "%Y-%m-%d")
        nights = (d2 - d1).days
    except:
        nights = 0

    checkin_iso  = ddmm_to_iso(dep)
    checkout_iso = ddmm_to_iso(ret) if ret else ""

    # Город назначения для отеля
    city_names = {v: k.capitalize() for k, v in CITIES.items()}
    city_name  = city_names.get(d, d)

    msg = (f"🎯 <b>БИЛЕТЫ + ОТЕЛЬ — {o} → {d}</b>\n"
           f"📅 {dep} → {ret or '—'} | 👥 {pax} пасс.\n\n")

    # ── Билеты ──
    if hits:
        hits_sorted = sorted(hits, key=lambda x: (ORDER.get(x[0],9), x[2]))
        best = hits_sorted[0]
        ticket_price = best[2]
        msg += (f"✈️ <b>Лучший билет:</b>\n"
                f"{best[1]} — <b>{fp(ticket_price)} ₸</b>\n"
                f"🔗 <a href='{best[3]}'>Купить билет</a>\n")
        if best[4]:
            msg += f"🔗 <a href='{best[4]}'>Билет 2</a>\n"

        if len(hits_sorted) > 1:
            msg += "\n<i>Другие варианты билетов:</i>\n"
            for rt, lbl, pr, u1, u2 in hits_sorted[1:4]:
                msg += f"  {lbl} — {fp(pr)} ₸ | <a href='{u1}'>→</a>\n"
    else:
        ticket_price = 0
        # Минималка из shown
        prices = [pr for rt,nm,pr,url in shown if pr > 0]
        min_shown = min(prices) if prices else 0
        msg += f"✈️ <b>Билеты:</b> от <b>{fp(min_shown)} ₸</b> (выше лимита)\n"

    msg += "\n"

    # ── Отель ──
    msg += f"🏨 <b>Отели в {city_name}</b>\n"
    if nights > 0:
        msg += f"📅 {checkin_iso} → {checkout_iso} ({nights} ночей)\n"
    if hotel_ppn:
        hotel_total = hotel_ppn  # это уже итоговая сумма за всё время
        ppn_est = hotel_ppn // nights if nights > 0 else hotel_ppn
        msg += f"💰 До {fp(hotel_ppn)} ₸ за всё время"
        if nights > 0:
            msg += f" (~{fp(ppn_est)} ₸/ночь × {nights} ночей)"
        msg += "\n"
    else:
        hotel_total = 0
        ppn_est = 0

    msg += "\n"

    # ── Парсим цену отеля с Booking.com ──
    search_targets = []
    if hotel_name:
        search_targets = [(hotel_name, "")]
    elif districts:
        search_targets = [(d, d) for d in districts[:3]]
    else:
        popular = get_districts(city_name.lower())
        targets = popular[:2] if popular else [city_name]
        search_targets = [(t, t) for t in targets]

    real_hotel_price_ppn   = None
    real_hotel_price_total = None
    real_hotel_name        = None

    msg += f"🏨 <b>Ищу отели в {city_name}...</b>\n"

    for target_name, district in search_targets:
        q_enc = f"{target_name} {city_name}".replace(" ", "+")
        booking_search = (f"https://www.booking.com/searchresults.ru.html"
                          f"?ss={q_enc}&checkin={checkin_iso}&checkout={checkout_iso}"
                          f"&group_adults={pax}&no_rooms=1&order=price")
        agoda_url = (f"https://www.agoda.com/search?city={q_enc}"
                     f"&checkIn={checkin_iso}&checkOut={checkout_iso}"
                     f"&numOfAdults={pax}&sort=priceLowToHigh")

        if hotel_name:
            # Конкретный отель — ищем прямую ссылку через API
            direct_url, ppn, total_h, found = search_hotel_by_name(
                target_name, city_name, checkin_iso, checkout_iso, pax)

            # Fallback на selenium если API не дал результат
            if not ppn:
                ppn, total_h, found = fetch_hotel_price(
                    city_name, checkin_iso, checkout_iso, pax, "", target_name)
                direct_url = booking_search

            # Проверяем лимит
            if hotel_ppn and total_h and total_h > hotel_ppn:
                msg += (f"\n🏨 <b>{found or target_name}</b>\n"
                        f"  ⚠️ Цена {fp(total_h)} ₸ превышает лимит {fp(hotel_ppn)} ₸\n"
                        f"  🔵 <a href='{direct_url or booking_search}'>Смотреть на Booking</a>\n")
            elif ppn:
                msg += (f"\n🏨 <b>{found}</b>\n"
                        f"  💰 <b>{fp(ppn)} ₸/ночь</b> × {nights} = <b>{fp(total_h)} ₸</b>\n"
                        f"  🔵 <a href='{direct_url}'>Открыть отель на Booking</a> | "
                        f"🟣 <a href='{agoda_url}'>Agoda</a>\n")
                if real_hotel_price_total is None or total_h < real_hotel_price_total:
                    real_hotel_price_ppn   = ppn
                    real_hotel_price_total = total_h
                    real_hotel_name        = found
            else:
                msg += (f"\n🏨 <b>{target_name}</b> — не удалось найти цену\n"
                        f"  🔵 <a href='{booking_search}'>Поиск на Booking</a>\n")
        else:
            # Район — парсим через selenium
            ppn, total_h, found = fetch_hotel_price(
                city_name, checkin_iso, checkout_iso, pax, district, "")
            if hotel_ppn and total_h and total_h > hotel_ppn:
                ppn, total_h = None, None

            if ppn:
                msg += (f"\n📍 <b>Район: {target_name}</b>\n"
                        f"  🏷 {found}\n"
                        f"  💰 <b>{fp(ppn)} ₸/ночь</b> × {nights} = <b>{fp(total_h)} ₸</b>\n"
                        f"  🔵 <a href='{booking_search}'>Booking</a> | "
                        f"🟣 <a href='{agoda_url}'>Agoda</a>\n")
                if real_hotel_price_total is None or total_h < real_hotel_price_total:
                    real_hotel_price_ppn   = ppn
                    real_hotel_price_total = total_h
                    real_hotel_name        = found
            else:
                msg += (f"\n📍 <b>Район: {target_name}</b> — цену не удалось получить\n"
                        f"  🔵 <a href='{booking_search}'>Booking</a> | "
                        f"🟣 <a href='{agoda_url}'>Agoda</a>\n")

    msg += "\n"

    # ── Общая стоимость ──
    if ticket_price > 0 and real_hotel_price_total:
        grand_total = ticket_price + real_hotel_price_total
        msg += (f"━━━━━━━━━━━━━━━━\n"
                f"💳 <b>ОБЩАЯ СТОИМОСТЬ ПОЕЗДКИ:</b>\n"
                f"  ✈️ Билеты ({pax} пасс.): <b>{fp(ticket_price)} ₸</b>\n"
                f"  🏨 Отель ({nights} ночей, {real_hotel_name[:30]}): "
                f"<b>{fp(real_hotel_price_ppn)} ₸/ночь = {fp(real_hotel_price_total)} ₸</b>\n"
                f"  \n"
                f"  🏷 <b>ИТОГО: {fp(grand_total)} ₸</b>\n")
    elif ticket_price > 0 and hotel_ppn > 0:
        grand_total = ticket_price + hotel_ppn
        ppn_est = hotel_ppn // nights if nights > 0 else hotel_ppn
        msg += (f"━━━━━━━━━━━━━━━━\n"
                f"💳 <b>ПРИМЕРНАЯ СТОИМОСТЬ:</b>\n"
                f"  ✈️ Билеты: <b>{fp(ticket_price)} ₸</b>\n"
                f"  🏨 Отель (лимит {fp(hotel_ppn)} ₸ за {nights} ночей, "
                f"~{fp(ppn_est)} ₸/ночь): итого до <b>{fp(hotel_ppn)} ₸</b>\n"
                f"  \n"
                f"  🏷 <b>ИТОГО: до {fp(grand_total)} ₸</b>\n")
    elif ticket_price > 0:
        msg += (f"━━━━━━━━━━━━━━━━\n"
                f"✈️ <b>Билеты: {fp(ticket_price)} ₸</b>\n"
                f"🏨 Отель: смотри ссылки выше\n")

    return msg

# ══════════════════════════════════════════════════════
# ОТЕЛИ — ПОПУЛЯРНЫЕ РАЙОНЫ
# ══════════════════════════════════════════════════════
POPULAR_DISTRICTS = {
    # Китай
    "шэньчжэнь":  ["Хуаду", "Наньшань", "Футянь", "Лохоу", "Баоань", "Лунхуа"],
    "гуанчжоу":   ["Хуаду", "Тяньхэ", "Юэсю", "Хайчжу", "Паньюй", "Байюнь"],
    "пекин":      ["Чаоян", "Хайдянь", "Дунчэн", "Сичэн", "Шуньи", "Тунчжоу"],
    "шанхай":     ["Пудун", "Хуанпу", "Цзинань", "Чанин", "Минхан", "Сюйхуэй"],
    "гонконг":    ["Коулун", "Цзюлун", "Монгкок", "Цим Ша Цуй", "Ваньчай", "Центр"],
    # Турция
    "анталья":    ["Белек", "Кемер", "Лара", "Коньяалты", "Сиде", "Алания"],
    "стамбул":    ["Султанахмет", "Таксим", "Бешикташ", "Кадыкёй", "Лейлент", "Шишли"],
    "бодрум":     ["Центр", "Ялыкавак", "Тюрбюки", "Гюмбет", "Битез", "Ортакент"],
    # ОАЭ
    "дубай":      ["Дейра", "Барша", "Марина", "Даунтаун", "JBR", "Джумейра"],
    # Тайланд
    "бангкок":    ["Сукхумвит", "Силом", "Каосан", "Чатучак", "Асок", "Оннут"],
    "пхукет":     ["Патонг", "Карон", "Ката", "Камала", "Банг Тао", "Раваи"],
    # Другие
    "сингапур":   ["Орчард", "Марина Бэй", "Чайнатаун", "Сентоса", "Кларк Ки", "Литл Индия"],
    "сеул":       ["Мёндон", "Хондэ", "Итэвон", "Каннам", "Инсадон", "Чонно"],
}

def get_districts(city):
    return POPULAR_DISTRICTS.get(city.strip().lower(), [])

# ══════════════════════════════════════════════════════
# ССЫЛКИ НА ОТЕЛИ
# ══════════════════════════════════════════════════════
def hotel_links(city, checkin_iso, checkout_iso, guests, district=""):
    query = f"{district} {city}".strip() if district else city
    q_enc = query.replace(" ", "+")

    booking = (f"https://www.booking.com/searchresults.ru.html"
               f"?ss={q_enc}&checkin={checkin_iso}&checkout={checkout_iso}"
               f"&group_adults={guests}&no_rooms=1&order=price")

    agoda = (f"https://www.agoda.com/search"
             f"?city={q_enc}&checkIn={checkin_iso}&checkOut={checkout_iso}"
             f"&numOfAdults={guests}&sort=priceLowToHigh")

    hotels = (f"https://www.hotels.com/search.do"
              f"?q-destination={q_enc}&q-check-in={checkin_iso}"
              f"&q-check-out={checkout_iso}&q-rooms=1&q-room-0-adults={guests}")

    tripadvisor = (f"https://www.tripadvisor.com/Search?q={q_enc}"
                   f"&searchSessionId=&sid=&blockRedirect=true")

    return {
        "🔵 Booking.com": booking,
        "🟣 Agoda":       agoda,
        "🟠 Hotels.com":  hotels,
        "🟢 TripAdvisor": tripadvisor,
    }

def handle_hotel_search(chat_id, parts):
    """
    Формат: Отель ГОРОД ЗАЕЗД ВЫЕЗД ГОСТЕЙ [ЦЕНА] [НАЗВАНИЕ_ОТЕЛЯ или РАЙОНЫ до 6]

    Примеры:
      Отель Шэньчжэнь 25092026 23102026 2 50000 Хуаду Наньшань
      Отель Анталья 01072026 10072026 2 Rixos
      Отель Дубай 15082026 22082026 1 30000 Марина
      Отель Гуанчжоу 10102026 20102026 2 Хуаду   (без цены)
    """
    if len(parts) < 5:
        bot.send_message(chat_id,
            "❓ Неверный формат.\n\n"
            "📌 <b>Примеры:</b>\n"
            "<code>Отель Шэньчжэнь 25092026 23102026 2 50000 Хуаду</code>\n"
            "<code>Отель Анталья 01072026 10072026 2 Rixos</code>\n"
            "<code>Отель Дубай 15082026 22082026 1 30000</code>\n\n"
            "💡 Цена за всё время и районы/отель — необязательны",
            parse_mode="HTML", reply_markup=kb())
        return

    city_raw     = parts[1]
    checkin_raw  = parts[2]
    checkout_raw = parts[3]
    guests       = int(re.sub(r"\D","",parts[4])) if len(parts) > 4 else 1

    checkin_iso  = ddmm_to_iso(checkin_raw)
    checkout_iso = ddmm_to_iso(checkout_raw)
    city_lower   = city_raw.lower()

    # Разбираем остаток: parts[5:] — цена и/или районы/название отеля
    rest = parts[5:]
    max_price_night = None
    hotel_name      = None
    districts       = []

    for token in rest:
        digits = re.sub(r"\D","",token)
        if digits and len(digits) >= 4 and token == digits:
            # Чисто числовой токен >= 4 цифр — это цена
            max_price_night = int(digits)
        else:
            # Текст — район или название отеля
            districts.append(token)

    districts = districts[:6]  # максимум 6

    # Если первый текстовый токен длиннее 2 слов — вероятно название отеля
    # Эвристика: если не совпадает с популярными районами — считаем названием отеля
    popular = get_districts(city_lower)
    popular_lower = [d.lower() for d in popular]
    named_hotels = [d for d in districts if d.lower() not in popular_lower]
    named_districts = [d for d in districts if d.lower() in popular_lower]

    # Если указано название отеля (не район) — ищем конкретный отель
    specific_hotel = " ".join(named_hotels) if named_hotels and not named_districts else None

    # Ночей
    try:
        from datetime import datetime
        d1 = datetime.strptime(checkin_iso, "%Y-%m-%d")
        d2 = datetime.strptime(checkout_iso, "%Y-%m-%d")
        nights = (d2 - d1).days
    except:
        nights = 0

    # Формируем заголовок
    msg = f"🏨 <b>Отели — {city_raw.capitalize()}</b>\n"
    msg += f"📅 {checkin_iso} → {checkout_iso}"
    if nights > 0:
        msg += f" ({nights} ночей)"
    msg += f"\n👥 {guests} гостей"
    if max_price_night:
        total = max_price_night * nights if nights > 0 else max_price_night
        msg += f"\n💰 До {fp(max_price_night)} ₸ за всё время"
        if nights > 0:
            msg += f" (итого ~{fp(total)} ₸)"
    msg += "\n\n"

    def build_links_with_price(query, price=None):
        q_enc = query.replace(" ", "+")
        price_usd = int(price / 500) if price else None  # грубый курс ₸→$

        booking = (f"https://www.booking.com/searchresults.ru.html"
                   f"?ss={q_enc}&checkin={checkin_iso}&checkout={checkout_iso}"
                   f"&group_adults={guests}&no_rooms=1&order=price")
        if price_usd:
            booking += f"&nflt=price%3DKZT-min-{price_usd}-1"

        agoda = (f"https://www.agoda.com/search"
                 f"?city={q_enc}&checkIn={checkin_iso}&checkOut={checkout_iso}"
                 f"&numOfAdults={guests}&sort=priceLowToHigh")
        if price_usd:
            agoda += f"&maxPrice={price_usd}"

        hotels_com = (f"https://www.hotels.com/search.do"
                      f"?q-destination={q_enc}&q-check-in={checkin_iso}"
                      f"&q-check-out={checkout_iso}&q-rooms=1&q-room-0-adults={guests}")

        tripadvisor = f"https://www.tripadvisor.com/Search?q={q_enc}+hotel"

        return {
            "🔵 Booking.com": booking,
            "🟣 Agoda":       agoda,
            "🟠 Hotels.com":  hotels_com,
            "🟢 TripAdvisor": tripadvisor,
        }

    # Случай 1: указан конкретный отель
    if specific_hotel:
        query = f"{specific_hotel} {city_raw}"
        links = build_links_with_price(query, max_price_night)
        msg += f"🔎 <b>Ищу отель: {specific_hotel}</b>\n"
        for name, url in links.items():
            msg += f"  {name}: <a href=\'{url}\'>Смотреть</a>\n"
        bot.send_message(chat_id, msg, parse_mode="HTML",
                         disable_web_page_preview=True, reply_markup=kb())
        return

    # Случай 2: указаны районы
    if named_districts or districts:
        search_list = named_districts if named_districts else districts
        for district in search_list:
            query = f"{district} {city_raw}"
            links = build_links_with_price(query, max_price_night)
            msg += f"📍 <b>Район: {district}</b>\n"
            for name, url in links.items():
                msg += f"  {name}: <a href=\'{url}\'>Смотреть</a>\n"
            msg += "\n"
        bot.send_message(chat_id, msg, parse_mode="HTML",
                         disable_web_page_preview=True, reply_markup=kb())
        return

    # Случай 3: ни района ни отеля — показываем популярные районы + ссылки по городу
    if popular:
        msg += f"💡 <b>Популярные районы {city_raw.capitalize()}:</b>\n"
        for i, d in enumerate(popular, 1):
            example_price = f" {max_price_night}" if max_price_night else ""
            msg += f"  {i}. {d}\n"
        msg += "\n"
        ex_price = f" {max_price_night}" if max_price_night else ""
        msg += (f"Добавь район к команде:\n"
                f"<code>Отель {city_raw} {checkin_raw} {checkout_raw} {guests}{ex_price} {popular[0]}</code>\n\n")

    # Ссылки по всему городу
    links = build_links_with_price(city_raw, max_price_night)
    msg += f"🌆 <b>Весь {city_raw.capitalize()}:</b>\n"
    for name, url in links.items():
        msg += f"  {name}: <a href=\'{url}\'>Смотреть</a>\n"

    bot.send_message(chat_id, msg, parse_mode="HTML",
                     disable_web_page_preview=True, reply_markup=kb())



# ══════════════════════════════════════════════════════
# ЗАПУСК
# ══════════════════════════════════════════════════════
if __name__ == "__main__":
    threading.Thread(target=monitor_loop, daemon=True).start()
    print("✈️ Smart Flight Bot запущен.")
    bot.infinity_polling()