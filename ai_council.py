"""
Совет ИИ — Telegram-бот, в котором Claude, ChatGPT и Gemini вместе работают над задачей.

Как это работает:
  1. Вы пишете задачу обычным сообщением.
  2. Каждая модель по очереди предлагает свой вариант (раунд 1), учитывая свою роль.
  3. Затем модели критикуют и исправляют друг друга (раунды 2..N).
  4. Модель-«финализатор» собирает итоговый вариант.
  5. Вы пишете правку обычным сообщением — совет обсуждает её и выдаёт новую версию.

Переменные окружения (.env):
  COUNCIL_TELEGRAM_TOKEN   — токен бота от @BotFather (обязательно)
  COUNCIL_ALLOWED_USERS    — ваши Telegram user id через запятую (обязательно, иначе
                             любой, кто найдёт бота, будет тратить ваши деньги на API)
  ANTHROPIC_API_KEY        — ключ Claude
  OPENAI_API_KEY           — ключ ChatGPT
  GEMINI_API_KEY           — ключ Gemini
  CLAUDE_MODEL / OPENAI_MODEL / GEMINI_MODEL — необязательно, id моделей
"""

import json
import os
import threading
import time
import traceback

import requests
import telebot
from dotenv import load_dotenv
from telebot import types

load_dotenv()

TOKEN = os.environ["COUNCIL_TELEGRAM_TOKEN"]
ALLOWED_USERS = {
    int(x) for x in os.environ.get("COUNCIL_ALLOWED_USERS", "").replace(" ", "").split(",") if x
}
STATE_FILE = os.environ.get(
    "COUNCIL_STATE_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_council_state.json")
)
HTTP_TIMEOUT = 300
MAX_TOKENS = 4000

bot = telebot.TeleBot(TOKEN)

# ---------------------------------------------------------------------------
# Модели
# ---------------------------------------------------------------------------

AGENTS = {
    "claude": {"title": "Claude", "icon": "🟠", "default_model": os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")},
    "gpt":    {"title": "ChatGPT", "icon": "🟢", "default_model": os.environ.get("OPENAI_MODEL", "gpt-5")},
    "gemini": {"title": "Gemini", "icon": "🔵", "default_model": os.environ.get("GEMINI_MODEL", "gemini-2.5-pro")},
}
ALIASES = {
    "claude": "claude", "клод": "claude", "anthropic": "claude",
    "gpt": "gpt", "chatgpt": "gpt", "openai": "gpt", "чатгпт": "gpt", "гпт": "gpt",
    "gemini": "gemini", "джемини": "gemini", "google": "gemini",
}

DEFAULT_ROLES = {
    "claude": "Автор и редактор: пишет основу решения, следит за ясностью и структурой.",
    "gpt": "Критик: ищет ошибки, слабые места, риски и пропущенное; предлагает конкретные исправления.",
    "gemini": "Эксперт-аналитик: проверяет факты, цифры и логику, добавляет недостающие данные и альтернативы.",
}


def call_claude(model, system, prompt):
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": MAX_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")


def call_gpt(model, system, prompt):
    r = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"] or ""


def call_gemini(model, system, prompt):
    r = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        },
        timeout=HTTP_TIMEOUT,
    )
    r.raise_for_status()
    data = r.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts)


CALLERS = {"claude": call_claude, "gpt": call_gpt, "gemini": call_gemini}


def ask_agent(agent, model, system, prompt, retries=2):
    last = None
    for attempt in range(retries + 1):
        try:
            text = CALLERS[agent](model, system, prompt).strip()
            return text or "(пустой ответ)"
        except requests.HTTPError as e:
            last = f"HTTP {e.response.status_code}: {e.response.text[:300]}"
            if e.response.status_code not in (429, 500, 502, 503, 529):
                break
        except KeyError as e:
            return f"⚠️ Не задан ключ {e} в .env"
        except Exception as e:  # сеть, таймаут и т.п.
            last = str(e)
        time.sleep(5 * (attempt + 1))
    return f"⚠️ Ошибка: {last}"


# ---------------------------------------------------------------------------
# Состояние чатов (сохраняется в JSON, переживает перезапуск)
# ---------------------------------------------------------------------------

state_lock = threading.Lock()


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


STATE = load_state()
RUNNING = {}  # chat_id -> threading.Event (флаг остановки)


def save_state():
    with state_lock:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(STATE, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)


def chat_state(chat_id):
    key = str(chat_id)
    if key not in STATE:
        STATE[key] = {
            "roles": dict(DEFAULT_ROLES),
            "models": {a: AGENTS[a]["default_model"] for a in AGENTS},
            "active": list(AGENTS),
            "rounds": 2,
            "finalizer": "claude",
            "task": None,
            "transcript": [],  # [{"who": agent|"user", "text": ...}]
            "final": None,
        }
    return STATE[key]


# ---------------------------------------------------------------------------
# Логика обсуждения
# ---------------------------------------------------------------------------

def label(agent, st):
    return f"{AGENTS[agent]['icon']} {AGENTS[agent]['title']}"


def system_prompt(agent, st):
    others = "\n".join(
        f"- {AGENTS[a]['title']}: {st['roles'][a]}" for a in st["active"] if a != agent
    )
    return (
        f"Ты — {AGENTS[agent]['title']}, участник рабочего совета из нескольких ИИ-моделей, "
        f"которые вместе готовят лучший ответ для пользователя.\n\n"
        f"ТВОЯ РОЛЬ: {st['roles'][agent]}\n\n"
        f"ДРУГИЕ УЧАСТНИКИ:\n{others or '- (нет)'}\n\n"
        "Правила: строго держись своей роли; обращайся к коллегам по имени; не повторяй уже сказанное — "
        "добавляй, исправляй, спорь по существу; если согласен — скажи коротко и двигайся дальше. "
        "Пиши на языке пользователя (по умолчанию — русский), кратко и конкретно."
    )


def render_transcript(st):
    lines = [f"ЗАДАЧА ПОЛЬЗОВАТЕЛЯ:\n{st['task']}\n"]
    for m in st["transcript"]:
        if m["who"] == "user":
            lines.append(f"\n>>> ПРАВКА ОТ ПОЛЬЗОВАТЕЛЯ (обязательна к учёту):\n{m['text']}\n")
        elif m["who"] == "final":
            lines.append(f"\n=== ИТОГОВАЯ ВЕРСИЯ (предыдущая) ===\n{m['text']}\n")
        else:
            lines.append(f"\n[{AGENTS[m['who']]['title']}]:\n{m['text']}\n")
    return "\n".join(lines)


def send_long(chat_id, text, **kw):
    chunk = 4000
    for i in range(0, len(text), chunk):
        part = text[i:i + chunk]
        markup = kw if i + chunk >= len(text) else {}
        for _ in range(3):
            try:
                bot.send_message(chat_id, part, disable_web_page_preview=True, **markup)
                break
            except Exception:
                time.sleep(2)


def final_keyboard():
    kb = types.InlineKeyboardMarkup()
    kb.row(
        types.InlineKeyboardButton("✅ Принять", callback_data="accept"),
        types.InlineKeyboardButton("🔁 Ещё раунд", callback_data="more"),
    )
    kb.row(types.InlineKeyboardButton("✏️ Внести правку", callback_data="edit"))
    return kb


def run_council(chat_id, rounds, mode):
    """mode: 'new' — новая задача, 'edit' — после правки пользователя, 'more' — доп. раунд."""
    st = chat_state(chat_id)
    stop = threading.Event()
    RUNNING[chat_id] = stop
    try:
        active = [a for a in st["active"] if a in AGENTS]
        for r in range(1, rounds + 1):
            if mode == "new" and r == 1:
                instr = (
                    "Раунд 1. Предложи свой вариант решения задачи с позиции своей роли. "
                    "Если коллеги уже высказались выше — учти их, не дублируй."
                )
            elif mode == "edit" and r == 1:
                instr = (
                    f"Раунд {r} из {rounds}. Пользователь внёс правку (см. последнюю ПРАВКУ). "
                    "Обсуди, как её учесть, и предложи конкретные изменения к итоговой версии."
                )
            else:
                instr = (
                    f"Раунд {r} из {rounds}. Разбери предложения коллег: что верно, что ошибочно, "
                    "что упущено. Дай конкретные исправления. Стремитесь к общему решению."
                )
            bot.send_message(chat_id, f"— Раунд {r}/{rounds} —")
            for agent in active:
                if stop.is_set():
                    bot.send_message(chat_id, "⏹ Остановлено.")
                    return
                bot.send_chat_action(chat_id, "typing")
                prompt = f"{render_transcript(st)}\n\n---\nТВОЙ ХОД. {instr}"
                text = ask_agent(agent, st["models"][agent], system_prompt(agent, st), prompt)
                st["transcript"].append({"who": agent, "text": text})
                save_state()
                send_long(chat_id, f"{label(agent, st)} · {st['roles'][agent][:60]}\n\n{text}")

        if stop.is_set():
            bot.send_message(chat_id, "⏹ Остановлено.")
            return
        fin = st["finalizer"] if st["finalizer"] in active else active[0]
        bot.send_chat_action(chat_id, "typing")
        prompt = (
            f"{render_transcript(st)}\n\n---\n"
            "ФИНАЛ. Ты собираешь ИТОГОВЫЙ вариант для пользователя на основе всего обсуждения. "
            "Учти все обоснованные замечания коллег и ВСЕ правки пользователя. "
            "Выдай только готовый результат, без пересказа дискуссии. "
            "В самом конце добавь блок «Разногласия:» только если остались спорные моменты (1–3 пункта)."
        )
        final = ask_agent(fin, st["models"][fin], system_prompt(fin, st), prompt)
        st["transcript"].append({"who": "final", "text": final})
        st["final"] = final
        save_state()
        send_long(
            chat_id,
            f"🏁 ИТОГОВЫЙ ВАРИАНТ (собрал {AGENTS[fin]['title']})\n\n{final}\n\n"
            "Чтобы внести правку — просто напишите её сообщением.",
            reply_markup=final_keyboard(),
        )
    except Exception:
        traceback.print_exc()
        bot.send_message(chat_id, "⚠️ Внутренняя ошибка, смотрите лог сервера.")
    finally:
        RUNNING.pop(chat_id, None)


def start_council(chat_id, rounds, mode):
    if chat_id in RUNNING:
        bot.send_message(chat_id, "⏳ Совет ещё обсуждает. Дождитесь или нажмите /stop.")
        return
    threading.Thread(target=run_council, args=(chat_id, rounds, mode), daemon=True).start()


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

def allowed(user_id):
    return user_id in ALLOWED_USERS


def guard(handler):
    def wrapper(message):
        if not allowed(message.from_user.id):
            bot.reply_to(
                message,
                f"Нет доступа. Ваш id: {message.from_user.id}\n"
                "Добавьте его в COUNCIL_ALLOWED_USERS в .env и перезапустите бота.",
            )
            return
        handler(message)
    return wrapper


HELP = """🤝 Совет ИИ: Claude + ChatGPT + Gemini

Просто напишите задачу — модели обсудят её между собой и выдадут итоговый вариант.
После итога пишите правки обычными сообщениями.

Команды:
/roles — показать роли
/role gpt <текст> — задать роль (claude / gpt / gemini)
/resetroles — вернуть роли по умолчанию
/rounds 3 — число раундов обсуждения (1–5)
/final gemini — кто собирает итог
/only claude gpt — кто участвует (/only all — все)
/models — модели; /model gpt gpt-5 — сменить модель
/new <задача> — начать новую задачу (старая забывается)
/more — ещё один раунд обсуждения
/show — показать текущий итог
/stop — остановить обсуждение
/status — настройки"""


def parse_agent(word):
    return ALIASES.get(word.lower().strip())


@bot.message_handler(commands=["start", "help"])
@guard
def cmd_help(m):
    chat_state(m.chat.id)
    save_state()
    bot.send_message(m.chat.id, HELP)


@bot.message_handler(commands=["status", "roles"])
@guard
def cmd_status(m):
    st = chat_state(m.chat.id)
    lines = []
    for a in AGENTS:
        mark = "✅" if a in st["active"] else "⛔"
        lines.append(f"{mark} {label(a, st)} ({st['models'][a]})\nРоль: {st['roles'][a]}")
    lines.append(f"\nРаундов: {st['rounds']} · Итог собирает: {AGENTS[st['finalizer']]['title']}")
    lines.append(f"Текущая задача: {(st['task'] or '—')[:200]}")
    bot.send_message(m.chat.id, "\n\n".join(lines))


@bot.message_handler(commands=["role"])
@guard
def cmd_role(m):
    st = chat_state(m.chat.id)
    parts = m.text.split(maxsplit=2)
    if len(parts) < 3 or not parse_agent(parts[1]):
        bot.send_message(m.chat.id, "Пример: /role gemini Юрист, проверяет договор на риски для SIDRAT")
        return
    a = parse_agent(parts[1])
    st["roles"][a] = parts[2].strip()
    save_state()
    bot.send_message(m.chat.id, f"{label(a, st)} теперь: {st['roles'][a]}")


@bot.message_handler(commands=["resetroles"])
@guard
def cmd_resetroles(m):
    st = chat_state(m.chat.id)
    st["roles"] = dict(DEFAULT_ROLES)
    save_state()
    bot.send_message(m.chat.id, "Роли сброшены.")


@bot.message_handler(commands=["rounds"])
@guard
def cmd_rounds(m):
    st = chat_state(m.chat.id)
    try:
        n = max(1, min(5, int(m.text.split()[1])))
    except (IndexError, ValueError):
        bot.send_message(m.chat.id, "Пример: /rounds 3")
        return
    st["rounds"] = n
    save_state()
    bot.send_message(m.chat.id, f"Раундов обсуждения: {n}")


@bot.message_handler(commands=["final"])
@guard
def cmd_final(m):
    st = chat_state(m.chat.id)
    parts = m.text.split()
    a = parse_agent(parts[1]) if len(parts) > 1 else None
    if not a:
        bot.send_message(m.chat.id, "Пример: /final claude")
        return
    st["finalizer"] = a
    save_state()
    bot.send_message(m.chat.id, f"Итог собирает {AGENTS[a]['title']}")


@bot.message_handler(commands=["only"])
@guard
def cmd_only(m):
    st = chat_state(m.chat.id)
    words = m.text.split()[1:]
    if words and words[0].lower() in ("all", "все"):
        chosen = list(AGENTS)
    else:
        chosen = [a for a in AGENTS if a in {parse_agent(w) for w in words}]
    if not chosen:
        bot.send_message(m.chat.id, "Пример: /only claude gemini  или  /only all")
        return
    st["active"] = chosen
    save_state()
    bot.send_message(m.chat.id, "Участвуют: " + ", ".join(AGENTS[a]["title"] for a in chosen))


@bot.message_handler(commands=["models"])
@guard
def cmd_models(m):
    st = chat_state(m.chat.id)
    bot.send_message(
        m.chat.id,
        "\n".join(f"{label(a, st)}: {st['models'][a]}" for a in AGENTS)
        + "\n\nСменить: /model claude claude-opus-5-5",
    )


@bot.message_handler(commands=["model"])
@guard
def cmd_model(m):
    st = chat_state(m.chat.id)
    parts = m.text.split()
    if len(parts) < 3 or not parse_agent(parts[1]):
        bot.send_message(m.chat.id, "Пример: /model gemini gemini-2.5-flash")
        return
    a = parse_agent(parts[1])
    st["models"][a] = parts[2]
    save_state()
    bot.send_message(m.chat.id, f"{label(a, st)} → {parts[2]}")


def begin_task(chat_id, text):
    st = chat_state(chat_id)
    st["task"] = text
    st["transcript"] = []
    st["final"] = None
    save_state()
    start_council(chat_id, st["rounds"], "new")


@bot.message_handler(commands=["new"])
@guard
def cmd_new(m):
    if m.chat.id in RUNNING:
        bot.send_message(m.chat.id, "⏳ Совет ещё обсуждает. Сначала /stop.")
        return
    parts = m.text.split(maxsplit=1)
    st = chat_state(m.chat.id)
    if len(parts) < 2:
        st["task"], st["transcript"], st["final"] = None, [], None
        save_state()
        bot.send_message(m.chat.id, "Старая задача закрыта. Напишите новую.")
        return
    begin_task(m.chat.id, parts[1])


@bot.message_handler(commands=["more"])
@guard
def cmd_more(m):
    st = chat_state(m.chat.id)
    if not st["task"]:
        bot.send_message(m.chat.id, "Нет активной задачи.")
        return
    start_council(m.chat.id, 1, "more")


@bot.message_handler(commands=["show"])
@guard
def cmd_show(m):
    st = chat_state(m.chat.id)
    send_long(m.chat.id, st["final"] or "Итога пока нет.")


@bot.message_handler(commands=["stop"])
@guard
def cmd_stop(m):
    ev = RUNNING.get(m.chat.id)
    if ev:
        ev.set()
        bot.send_message(m.chat.id, "Останавливаю после текущего ответа…")
    else:
        bot.send_message(m.chat.id, "Сейчас ничего не идёт.")


@bot.callback_query_handler(func=lambda c: True)
def on_button(c):
    if not allowed(c.from_user.id):
        bot.answer_callback_query(c.id, "Нет доступа")
        return
    chat_id = c.message.chat.id
    st = chat_state(chat_id)
    bot.answer_callback_query(c.id)
    if c.data == "accept":
        st["task"], st["transcript"] = None, []
        save_state()
        bot.send_message(chat_id, "✅ Принято. Итог сохранён (/show). Пишите новую задачу.")
    elif c.data == "more":
        if st["task"]:
            start_council(chat_id, 1, "more")
    elif c.data == "edit":
        bot.send_message(chat_id, "✏️ Напишите, что поправить — совет обсудит и пришлёт новую версию.")


@bot.message_handler(content_types=["text"])
@guard
def on_text(m):
    text = m.text.strip()
    if not text or text.startswith("/"):
        bot.send_message(m.chat.id, "Неизвестная команда. /help")
        return
    st = chat_state(m.chat.id)
    if m.chat.id in RUNNING:
        bot.send_message(m.chat.id, "⏳ Совет ещё обсуждает. Дождитесь итога или /stop, потом пишите правку.")
        return
    if st["task"]:
        # Правка к текущей задаче: 1 раунд обсуждения правки + финал
        st["transcript"].append({"who": "user", "text": text})
        save_state()
        bot.send_message(m.chat.id, "✏️ Правка принята, совет обсуждает…")
        start_council(m.chat.id, 1, "edit")
    else:
        bot.send_message(m.chat.id, "🤝 Совет собрался, начинаем обсуждение…")
        begin_task(m.chat.id, text)


if __name__ == "__main__":
    if not ALLOWED_USERS:
        print("ВНИМАНИЕ: COUNCIL_ALLOWED_USERS пуст — бот никого не пустит, но подскажет user id.")
    print("Совет ИИ запущен")
    bot.infinity_polling(timeout=30, long_polling_timeout=30)
