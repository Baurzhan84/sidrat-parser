"""
Проверка подключения к Supabase.
Запусти этого скрипта ДО парсера — убедись что БД работает.
"""
import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()

DB_HOST     = os.environ["DB_HOST"]
DB_PORT     = int(os.environ["DB_PORT"])
DB_NAME     = os.environ["DB_NAME"]
DB_USER     = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]

print("Проверка подключения к Supabase...")
try:
    conn = psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD, sslmode="require"
    )
    cur = conn.cursor()
    cur.execute("SELECT version();")
    version = cur.fetchone()[0]
    print(f"✅ Подключение успешно!")
    print(f"   PostgreSQL: {version[:50]}")

    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public'
        ORDER BY table_name;
    """)
    tables = cur.fetchall()
    if tables:
        print(f"   Таблицы в БД: {[t[0] for t in tables]}")
    else:
        print("   Таблиц пока нет — создадутся при первом запуске парсера")

    cur.close()
    conn.close()

except Exception as e:
    print(f"❌ Ошибка подключения: {e}")
    print("\nПроверь:")
    print("  1. Интернет соединение")
    print("  2. Правильность пароля")
    print("  3. Статус проекта на supabase.com")