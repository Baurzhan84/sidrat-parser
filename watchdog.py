"""
watchdog.py — автоматический перезапуск ЕУТВУК.py
с проверкой блокировки goszakup.gov.kz
Запуск: python watchdog.py
"""
import subprocess
import sys
import time
import os
import requests
from datetime import datetime

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT      = os.path.join(PROJECT_DIR, "ЕУТВУК.py")
PYTHON      = sys.executable
LOG         = os.path.join(PROJECT_DIR, "watchdog.log")
SITE_URL    = "https://goszakup.gov.kz/ru"

# Пауза между перезапусками (сек)
RESTART_PAUSE   = 30
# Пауза если сайт заблокирован (сек)
BLOCKED_PAUSE   = 300  # 5 минут
# Пауза если сайт на техработах (сек)
MAINTENANCE_PAUSE = 600  # 10 минут

def log(msg):
    t = datetime.now().strftime("%H:%M:%S")
    line = f"[{t}] {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def check_site():
    """
    Проверяет доступность сайта.
    Возвращает: 'ok', 'blocked', 'maintenance', 'down'
    """
    try:
        resp = requests.get(
            "https://goszakup.gov.kz/ru/search/lots?filter%5Byear%5D=2025&count_record=1&page=1",
            timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        
        if resp.status_code == 200:
            if "технические работы" in resp.text.lower():
                return "maintenance"
            if "captcha" in resp.text.lower() or "заблокирован" in resp.text.lower():
                return "blocked"
            return "ok"
        elif resp.status_code == 403:
            return "blocked"
        elif resp.status_code == 500:
            return "maintenance"
        else:
            return "down"
            
    except requests.exceptions.Timeout:
        return "down"
    except Exception as e:
        log(f"Ошибка проверки сайта: {e}")
        return "down"

def wait_for_site():
    """Ждёт пока сайт станет доступен."""
    check_count = 0
    while True:
        check_count += 1
        status = check_site()
        
        if status == "ok":
            log(f"✅ Сайт доступен (проверка #{check_count})")
            return True
        elif status == "blocked":
            log(f"🚫 Сайт заблокировал нас! Жду {BLOCKED_PAUSE//60} мин...")
            time.sleep(BLOCKED_PAUSE)
        elif status == "maintenance":
            log(f"🔧 Технические работы. Жду {MAINTENANCE_PAUSE//60} мин...")
            time.sleep(MAINTENANCE_PAUSE)
        else:
            log(f"⚠️ Сайт недоступен. Жду {RESTART_PAUSE} сек...")
            time.sleep(RESTART_PAUSE)
        
        # Каждые 10 проверок пишем сводку
        if check_count % 10 == 0:
            log(f"Уже {check_count} проверок, сайт всё ещё недоступен ({status})")

def run():
    attempt = 0
    
    while True:
        attempt += 1
        
        # Сначала проверяем сайт
        log(f"\n{'='*50}")
        log(f"Попытка #{attempt} — проверяю сайт...")
        status = check_site()
        
        if status != "ok":
            log(f"Сайт недоступен ({status}). Жду...")
            wait_for_site()
        
        log(f"Запускаю ЕУТВУК.py...")
        
        try:
            proc = subprocess.Popen(
                [PYTHON, SCRIPT],
                cwd=PROJECT_DIR
            )
            
            log(f"Парсер запущен (PID: {proc.pid})")
            
            # Ждём завершения с периодической проверкой сайта
            while proc.poll() is None:
                time.sleep(60)  # проверяем каждую минуту
                
                # Проверяем не заблокировали ли нас
                status = check_site()
                if status == "blocked":
                    log("🚫 Обнаружена блокировка во время работы!")
                    log("Останавливаю парсер...")
                    proc.terminate()
                    time.sleep(5)
                    try:
                        proc.kill()
                    except:
                        pass
                    log(f"Жду {BLOCKED_PAUSE//60} мин перед перезапуском...")
                    time.sleep(BLOCKED_PAUSE)
                    break
                elif status == "maintenance":
                    log("🔧 Сайт ушёл на техработы!")
                    proc.terminate()
                    time.sleep(5)
                    wait_for_site()
                    break
            
            exit_code = proc.returncode
            
            if exit_code == 0:
                log("✅ Парсер завершился успешно! Все данные собраны.")
                break
            elif exit_code is None:
                log("Парсер остановлен — перезапуск...")
            else:
                log(f"Парсер упал (код {exit_code}). Перезапуск через {RESTART_PAUSE} сек...")
                time.sleep(RESTART_PAUSE)
                
        except Exception as e:
            log(f"❌ Ошибка: {e}. Перезапуск через {RESTART_PAUSE} сек...")
            time.sleep(RESTART_PAUSE)

if __name__ == "__main__":
    log("=== Watchdog запущен ===")
    log(f"Скрипт: {SCRIPT}")
    log(f"Сайт: {SITE_URL}")
    run()
    log("=== Watchdog завершён ===")
