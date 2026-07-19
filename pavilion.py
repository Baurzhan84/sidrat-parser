import os
import telebot
import requests
from bs4 import BeautifulSoup
import time
import threading
import re
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.environ["PAVILION_TELEGRAM_TOKEN"]
bot = telebot.TeleBot(TOKEN)

is_monitoring = False
CHAT_ID = None
seen_ads = set()
max_price_kzt = 1500000


def extract_info(text):
    area_match = re.search(r'(\d+[\.,]?\d*)\s*(м²|кв\.м|м2)', text.lower())
    area = area_match.group(0) if area_match else "Не указана (см. на сайте)"

    price_match = re.search(r'([\d\s]+)\s*(тг|₸|тенге)', text.lower())
    price = price_match.group(0) if price_match else "Договорная"

    return price, area


def check_realty():
    urls = [
        f"https://www.olx.kz/nedvizhimost/kommercheskie-pomeshcheniya/prodazha/astana/?search%5Bfilter_float_price%3Ato%5D={max_price_kzt}",
        f"https://krisha.kz/prodazha/kommercheskaya-nedvizhimost/astana/?das[price][to]={max_price_kzt}"
    ]
    results = []

    for url in urls:
        try:
            response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            soup = BeautifulSoup(response.text, 'html.parser')
            ads = soup.find_all('div', class_=['a-card__inc', 'css-1sw7q4x', 'a-card'])

            for ad in ads[:7]:
                text = ad.get_text()
                text_lower = text.lower()

                link_elem = ad.find('a')
                if not link_elem:
                    continue

                link = link_elem.get('href')
                if not link.startswith('http'):
                    link = ("https://krisha.kz" if "krisha" in url else "https://www.olx.kz") + link

                # ЖЕСТКИЙ ЧЕРНЫЙ СПИСОК (мусор отсекается на корню)
                bad_words = [
                    'контейнер', 'заказ', 'срок строительств', 'изготов', 'производ',
                    'тц', 'торговый центр', 'островок', 'договор', 'заводск', 'изготовим',
                    'кладовк', 'паркинг', 'кладовая', 'подсобк', 'склад'
                ]

                if any(bad in text_lower for bad in bad_words):
                    continue

                if link not in seen_ads:
                    seen_ads.add(link)

                    price, area = extract_info(text)

                    report = (
                        f"🏢 <b>ГОТОВЫЙ УЛИЧНЫЙ ПАВИЛЬОН</b>\n\n"
                        f"💰 Общая цена: <b>{price}</b>\n"
                        f"📏 Общая площадь: <b>{area}</b>\n\n"
                        f"🔗 <a href='{link}'>Открыть объявление</a>"
                    )
                    results.append(report)
        except Exception:
            continue
    return results


def monitor_loop():
    while True:
        if is_monitoring and CHAT_ID:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Ищу павильоны до {max_price_kzt} тг...")
            for ad in check_realty():
                try:
                    bot.send_message(CHAT_ID, ad, parse_mode='HTML', disable_web_page_preview=True)
                except Exception as e:
                    print(f"Ошибка отправки: {e}")
                time.sleep(1.5)
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Жду 10 минут.")
        time.sleep(600)


@bot.message_handler(commands=['start', 'search'])
def ask_price(message):
    global is_monitoring
    is_monitoring = False
    bot.send_message(
        message.chat.id,
        "🏢 <b>Настройка поиска павильонов</b>\n\nВведи максимальную цену (только цифры, например: 1500000):",
        parse_mode='HTML'
    )
    # Переводим на шаг ввода цены


@bot.message_handler(func=lambda message: True)
def set_price(m):
    global is_monitoring, CHAT_ID, max_price_kzt
    # Если бот ожидает ввода лимита цены (реализовано просто для удобства одним сообщением)
    if m.text.startswith('/') or not m.text.strip().isdigit():
        return

    try:
        max_price_kzt = int(m.text.strip())
        CHAT_ID = m.chat.id
        is_monitoring = True
        bot.send_message(CHAT_ID,
                         f"✅ Поиск активирован! Ищу готовые павильоны до {max_price_kzt:,} тг.".replace(',', ' '))
    except Exception as e:
        bot.send_message(m.chat.id, "❌ Пожалуйста, введи корректно только цифры максимальной цены:")


@bot.message_handler(commands=['status'])
def check_status(message):
    if is_monitoring:
        bot.send_message(message.chat.id, f"🟢 <b>РАБОТАЮ:</b> Лимит {max_price_kzt:,} тг.".replace(',', ' '),
                         parse_mode='HTML')
    else:
        bot.send_message(message.chat.id, "🔴 <b>СПЛЮ.</b> Введи цифру лимита цены.", parse_mode='HTML')


@bot.message_handler(commands=['stop'])
def stop_monitoring(message):
    global is_monitoring
    is_monitoring = False
    bot.send_message(message.chat.id,
                     "🛑 Поиск павильонов остановлен. Чтобы задать новые параметры, отправь лимит цены заново.")


if __name__ == '__main__':
    threading.Thread(target=monitor_loop, daemon=True).start()
    print("Бот недвижимости инициализирован. Запусти бота в Телеграм.")
    bot.infinity_polling()