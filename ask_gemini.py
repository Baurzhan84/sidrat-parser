import os
from google import genai
import psycopg2
from dotenv import load_dotenv

load_dotenv()

# Настройки
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

DB_HOST     = os.environ["DB_HOST"]
DB_PORT     = int(os.environ["DB_PORT"])
DB_NAME     = os.environ["DB_NAME"]
DB_USER     = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]

client = genai.Client(api_key=GEMINI_API_KEY)

def get_db_summary():
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD, sslmode="require"
    )
    cur = conn.cursor()
    cur.execute("""
        SELECT keyword, COUNT(*) as лотов,
          COUNT(CASE WHEN winner != '' THEN 1 END) as с_победителем,
          ROUND(SUM(win_price)) as сумма_тг,
          ROUND(AVG(unit_price_win) FILTER (WHERE unit_price_win BETWEEN 50 AND 50000)) as средняя_цена,
          MAX(parsed_at) as последняя_запись
        FROM tenders
        GROUP BY keyword
        ORDER BY сумма_тг DESC NULLS LAST;
    """)
    rows = cur.fetchall()
    cur.execute("SELECT COUNT(*), MAX(parsed_at) FROM tenders;")
    total = cur.fetchone()
    cur.close()
    conn.close()

    summary = f"База госзакупок РК 2025. Записей: {total[0]}, обновлено: {total[1]}\n\n"
    for r in rows:
        summary += f"- {r[0]}: {r[1]} лотов, победителей {r[2]}, сумма {r[3]} тг, цена {r[4]} тг/ед\n"
    return summary

def ask(question, db_summary):
    prompt = f"""Ты аналитик госзакупок Казахстана. 

ДАННЫЕ ИЗ БАЗЫ:
{db_summary}

Компания SIDRAT LLP производит жидкое мыло, дезинфектанты, антисептики, моющие средства.
Себестоимость: ~120 тг/литр. Мощность: 40,000 л/месяц. База: Астана.

ВОПРОС: {question}

Отвечай на русском, конкретно с цифрами."""

    response = client.models.generate_content(
        model='gemini-1.5-flash',
        contents=prompt,
    )
    return response.text

print("=" * 50)
print("Аналитик базы госзакупок — Gemini")
print("Введите 'выход' для завершения")
print("=" * 50)

print("\nЗагружаю данные из базы...")
try:
    db_summary = get_db_summary()
    print("✅ База загружена\n")
except Exception as e:
    print(f"❌ Ошибка базы: {e}")
    exit()

while True:
    question = input("\nВаш вопрос: ").strip()
    if question.lower() in ['выход', 'exit', 'quit']:
        break
    if not question:
        continue
    print("\nGemini думает...")
    try:
        print(f"\n{ask(question, db_summary)}")
    except Exception as e:
        print(f"Ошибка: {e}")
