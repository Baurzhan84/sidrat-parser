"""
Пинг Supabase (проект alpjuoyketnhtsjaqccw), чтобы счётчик неактивности
бесплатного тарифа не срабатывал и проект не ушёл в автопаузу.

ВАЖНО: раньше пинг ходил напрямую в Postgres через pooler (psycopg2 /
get_conn()). Выяснилось, что Supabase не засчитывает такие подключения
как "активность" — таймер бездействия считается по обращениям через
API-шлюз (REST/Auth/Storage/Realtime, тот же путь, что использует
дашборд и клиентские библиотеки), а не по сырым соединениям к БД.
Проект приостанавливался, несмотря на регулярные успешные SELECT 1.

Теперь пинг делает обычный HTTP GET на {SUPABASE_URL}/rest/v1/tenders
с заголовком apikey (anon-ключ) — запрос идёт через тот же PostgREST-
шлюз, что и обычные клиенты. На tenders включён RLS без явных policy,
поэтому anon получает пустой результат ([]), но HTTP 200 — этого
достаточно, запрос всё равно засчитывается как обращение к API.
(Корень /rest/v1/ не подошёл: он требует service_role ключ, которого
у нас нет и не должно быть в cron-скрипте на сервере.)
Запускается через cron раз в сутки (см. crontab -l).
"""
import sys, os, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_ANON_KEY = os.environ["SUPABASE_ANON_KEY"]

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keepalive_ping.log")


def main():
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        resp = requests.get(
            f"{SUPABASE_URL}/rest/v1/tenders",
            params={"select": "id", "limit": 1},
            headers={
                "apikey": SUPABASE_ANON_KEY,
                "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
            },
            timeout=15,
        )
        status = "OK" if resp.ok else "FAIL"
        line = f"{ts} {status} HTTP {resp.status_code}\n"
    except Exception as e:
        line = f"{ts} FAIL {type(e).__name__}: {e}\n"

    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line)
    print(line, end="")


if __name__ == "__main__":
    main()
