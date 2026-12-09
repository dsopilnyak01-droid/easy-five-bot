import asyncio
import os
import urllib.parse
import requests
import re
import html
import sqlite3
import time

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart, Command
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramBadRequest,
    TelegramRetryAfter,
)


# =========================================================
# НАЛАШТУВАННЯ
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
MANAGER_USERNAME = os.getenv("MANAGER_USERNAME")
LEADS_WEBHOOK_URL = os.getenv("LEADS_WEBHOOK_URL")
MAKE_BOT_WEBHOOK_URL = os.getenv("MAKE_BOT_WEBHOOK_URL")

# ID групи менеджерів. Береться з Railway (змінна GROUP_CHAT_ID).
# Якщо змінної немає — працює стара група, як раніше.
GROUP_CHAT_ID = int(os.getenv("GROUP_CHAT_ID", "-5233088810"))

# Де бот зберігає «клієнт -> його гілка».
# На Railway підключіть Volume з шляхом /data.
DATA_DIR = os.getenv(
    "DATA_DIR",
    "/data" if os.path.isdir("/data") else ".",
)

# Режим гілок вмикається сам, якщо в групі увімкнені «Гілки».
FORUM = {"on": False}


def legacy_mode(_message=None) -> bool:
    return not FORUM["on"]


def forum_mode(_message=None) -> bool:
    return FORUM["on"]


if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing.")

if not MANAGER_USERNAME:
    raise ValueError("MANAGER_USERNAME is missing.")

if not LEADS_WEBHOOK_URL:
    raise ValueError("LEADS_WEBHOOK_URL is missing.")


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# =========================================================
# ТИМЧАСОВІ ДАНІ
# =========================================================

# telegram user -> lead_id
user_leads: dict[int, str] = {}

# Хто зараз створює розсилку
broadcast_waiting_for_text: set[int] = set()

# Текст майбутньої розсилки
pending_broadcasts: dict[int, str] = {}

# Захист від двох одночасних розсилок
broadcast_running = False


# =========================================================
# GOOGLE SHEETS
# =========================================================

def _post_lead(payload: dict) -> None:
    try:
        requests.post(
            LEADS_WEBHOOK_URL,
            json=payload,
            timeout=15,
        )
    except Exception as e:
        print("Lead webhook error:", e)


def _post_bot_event(payload: dict) -> None:
    if not MAKE_BOT_WEBHOOK_URL:
        return

    try:
        requests.post(
            MAKE_BOT_WEBHOOK_URL,
            json=payload,
            timeout=8,
        )
    except Exception as e:
        print("Bot event error:", e)


def _get_broadcast_users():
    try:
        response = requests.post(
            LEADS_WEBHOOK_URL,
            json={
                "action": "get_users"
            },
            timeout=30,
        )

        response.raise_for_status()

        data = response.json()

        if data.get("status") != "ok":
            return []

        return data.get("users", [])

    except Exception as e:
        print("Get users error:", e)
        return []


def _update_user_status(
    telegram_id,
    status,
):
    try:
        requests.post(
            LEADS_WEBHOOK_URL,
            json={
                "action": "update_status",
                "telegram_id": str(telegram_id),
                "bot_status": status,
            },
            timeout=15,
        )

    except Exception as e:
        print(
            "Update status error:",
            e
        )


async def get_broadcast_users():
    return await asyncio.to_thread(
        _get_broadcast_users
    )


async def update_user_status(
    telegram_id,
    status,
):
    await asyncio.to_thread(
        _update_user_status,
        telegram_id,
        status,
    )


# =========================================================
# ПОСИЛАННЯ НА МЕНЕДЖЕРА
# =========================================================

def manager_link(text: str) -> str:
    return (
        f"https://t.me/{MANAGER_USERNAME}"
        f"?text={urllib.parse.quote(text)}"
    )


# =========================================================
# ЗБЕРЕЖЕННЯ ЛІДА
# =========================================================

async def send_lead(
    user: types.User,
    source: str,
) -> None:

    payload = {
        "telegram_id": user.id,
        "username":
            f"@{user.username}"
            if user.username
            else "",
        "full_name": user.full_name,
        "source": source,
    }

    await asyncio.to_thread(
        _post_lead,
        payload,
    )


async def send_bot_start_event(
    payload: dict
) -> None:

    await asyncio.to_thread(
        _post_bot_event,
        payload,
    )


# =========================================================
# КНОПКИ
# =========================================================

def main_buttons(
    price_text: str = "Я хочу дізнатись вартість моєї роботи!",
) -> types.InlineKeyboardMarkup:

    return types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text="Дізнатися вартість моєї роботи 📚",
                    url=manager_link(
                        price_text
                    ),
                )
            ],
            [
                types.InlineKeyboardButton(
                    text="Я з Instagram 🙋🏽‍♀️",
                    url=manager_link(
                        "Я з Instagram"
                    ),
                )
            ],
        ]
    )


# Окрема коротка воронка для рекламних переходів Instagram.
# Дозволяємо декілька оголошень: instagram_ad1, instagram_ad2 тощо.
# Звичайний /start та site-* залишаються без змін.
def is_instagram_ad(lead_id: str) -> bool:
    return bool(re.fullmatch(r"instagram_ad[a-zA-Z0-9_]*", lead_id))


async def show_instagram_ad_cta(
    message: types.Message,
    lead_id: str,
) -> None:
    # URL-кнопка відкриває особистий чат менеджера одним натисканням.
    # Telegram Bot API не надсилає callback для URL-кнопок,
    # тому натискання не можна достовірно рахувати без редиректу.
    text = (
        "Вітаю!👋🏼\n\n"
        "Завжди раді допомогти тобі з будь-яким навчальним завданням!📚\n\n"
        "Що саме тебе цікавить?✨"
    )
    kb = types.InlineKeyboardMarkup(
        inline_keyboard=[[
            types.InlineKeyboardButton(
                text="💬 Написати менеджеру",
                url=manager_link("Привіт! Я з реклами Easy.Five в Instagram. Хочу проконсультуватися 🙂"),
            )
        ]]
    )
    await message.answer(text, reply_markup=kb)


async def show_chat_cta(
    message: types.Message
) -> None:

    await message.answer(
        "Щоб зв'язатись з нашим менеджером, "
        "натискай кнопку нижче 👇🏼",
        reply_markup=main_buttons(),
    )


# =========================================================
# ЛІДИ ІЗ САЙТУ
#
# Сайт відкриває бота посиланням:
#   t.me/Easy_Five_bot?start=site-<тип>-<дедлайн>
# наприклад: start=site-magisterska-tyzhden
# =========================================================

# Як лід із сайту підписується в таблиці та в групі
SITE_SOURCE = "Сайт Оля"

SITE_WORK_TYPES = {
    # код: (назва, "вартість чого?")
    "kursova":       ("Курсова",          "курсової роботи"),
    "dyplomna":      ("Дипломна",         "дипломної роботи"),
    "magisterska":   ("Магістерська",     "магістерської роботи"),
    "referat":       ("Реферат",          "реферату"),
    "prezentatsiia": ("Презентація",      "презентації"),
    "ese":           ("Есе",              "есе"),
    "tezy":          ("Тези",             "тез"),
    "indz":          ("ІНДЗ",             "ІНДЗ"),
    "praktychna":    ("Практична робота", "практичної роботи"),
    "zvit":          ("Звіт з практики",  "звіту з практики"),
    "insha":         ("Інша робота",      "моєї роботи"),
}

SITE_DEADLINES = {
    "terminovo": "Терміново (1–2 дні)",
    "tyzhden":   "Тиждень (3–7 днів)",
    "nehoryt":   "Не горить (7+ днів)",
}


def parse_site_lead(lead_id: str) -> dict | None:
    """Повертає дані ліда із сайту або None, якщо лід не із сайту."""

    parts = lead_id.split("-")

    if parts[0] != "site":
        return None

    work = SITE_WORK_TYPES.get(
        parts[1] if len(parts) > 1 else ""
    )
    deadline = SITE_DEADLINES.get(
        parts[2] if len(parts) > 2 else ""
    )

    return {
        "work_type": work[0] if work else "",
        "work_genitive": work[1] if work else "моєї роботи",
        "deadline": deadline or "",
    }


def site_source_label(site: dict) -> str:
    """Те, що піде в колонку «Джерело»: «Сайт · Магістерська · Тиждень (3–7 днів)»."""

    return " · ".join(
        p for p in (
            SITE_SOURCE,
            site["work_type"],
            site["deadline"],
        ) if p
    )


# =========================================================
# БЕЗКОШТОВНА ПЕРЕВІРКА (лід-магніт)
#
#   t.me/Easy_Five_bot?start=check            -> «Перевірка»
#   t.me/Easy_Five_bot?start=check-tiktok     -> «Перевірка · tiktok»
# Перевірку робить менеджер у гілці клієнта.
# =========================================================

CHECK_SOURCE = "Перевірка"


def parse_check_lead(lead_id: str) -> str | None:
    """Повертає підпис джерела для ліда-перевірки або None."""

    parts = lead_id.split("-", 1)
    if parts[0] != "check":
        return None
    tag = parts[1].strip() if len(parts) > 1 else ""
    return CHECK_SOURCE + (f" · {tag}" if tag else "")


async def show_check_cta(message: types.Message) -> None:

    text = (
        "Привіт! 👋 Це EasyFive 🧡\n\n"
        "🔍 <b>Безкоштовно перевіримо твою роботу перед здачею:</b>\n"
        "🤖 скільки тексту схоже на ШІ\n"
        "📊 унікальність (плагіат)\n"
        "📐 оформлення за ДСТУ / методичкою\n"
        "📋 чи відповідає робота вимогам\n\n"
        "Надішли сюди одним-двома повідомленнями:\n"
        "• файл роботи (Word або PDF)\n"
        "• методичку чи вимоги (якщо є)\n"
        "• свій вуз і дату здачі\n\n"
        "Менеджер надішле результат тут, у цьому чаті ⏳"
    )

    await message.answer(text, parse_mode="HTML")


async def show_site_cta(
    message: types.Message,
    site: dict,
) -> None:

    # Окремий сценарій для сайту:
    # без кнопки «Я з Instagram», з підсумком замовлення
    # і одною кнопкою до менеджера з готовим текстом.

    price_text = (
        f"Я з сайту 🙌 Хочу дізнатись вартість "
        f"{site['work_genitive']}!"
    )

    if site["deadline"]:
        price_text += f" Дедлайн: {site['deadline']}."

    summary = ""

    if site["work_type"]:
        summary += f"📚 Робота: <b>{html.escape(site['work_type'])}</b>\n"
    if site["deadline"]:
        summary += f"⏰ Дедлайн: <b>{html.escape(site['deadline'])}</b>\n"

    text = (
        "Привіт! 👋 Дякуємо, що завітав до нас із сайту EasyFive 🧡\n\n"
        + (f"Твоє замовлення:\n{summary}\n" if summary else "")
        + "Щоб ми швидко порахували вартість, надішли сюди:\n"
        "• тему роботи\n"
        "• кількість сторінок\n"
        "• методичку або вимоги викладача (якщо є)\n\n"
        "Або напиши менеджеру напряму — кнопка нижче 👇🏼\n\n"
        "🎁 −20% на перше замовлення"
    )

    kb = types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text="💬 Написати менеджеру",
                    url=manager_link(price_text),
                )
            ],
        ]
    )

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=kb,
    )


# =========================================================
# ВИЗНАЧЕННЯ ТИПУ ПОВІДОМЛЕННЯ
# =========================================================

def extract_message_content(
    message: types.Message
) -> str:

    if message.text:
        return message.text

    if message.document:
        file_name = (
            message.document.file_name
            or "без назви"
        )

        caption = (
            f"\nПідпис: {message.caption}"
            if message.caption
            else ""
        )

        return (
            f"[Документ: {file_name}]"
            f"{caption}"
        )

    if message.photo:

        caption = (
            f"\nПідпис: {message.caption}"
            if message.caption
            else ""
        )

        return f"[Фото]{caption}"

    if message.video:

        caption = (
            f"\nПідпис: {message.caption}"
            if message.caption
            else ""
        )

        return f"[Відео]{caption}"

    if message.voice:
        return "[Голосове повідомлення]"

    if message.audio:

        title = (
            message.audio.title
            or message.audio.file_name
            or "без назви"
        )

        caption = (
            f"\nПідпис: {message.caption}"
            if message.caption
            else ""
        )

        return (
            f"[Аудіо: {title}]"
            f"{caption}"
        )

    if message.sticker:

        emoji = (
            f" {message.sticker.emoji}"
            if message.sticker.emoji
            else ""
        )

        return f"[Стікер{emoji}]"

    if message.video_note:
        return "[Відеоповідомлення]"

    if message.animation:

        caption = (
            f"\nПідпис: {message.caption}"
            if message.caption
            else ""
        )

        return (
            f"[GIF / анімація]"
            f"{caption}"
        )

    return "[Невідомий тип повідомлення]"


# =========================================================
# /START
# =========================================================

@dp.message(CommandStart())
async def start(
    message: types.Message
) -> None:

    parts = (
        message.text or ""
    ).split(maxsplit=1)

    lead_id = (
        parts[1]
        if len(parts) > 1
        else "unknown"
    )

    user = message.from_user

    # Лід із сайту? -> окреме привітання і зрозуміле джерело
    site = parse_site_lead(lead_id)

    site_info = ""

    check = None if site else parse_check_lead(lead_id)

    if check:
        source = check
        site_info = "🔍 <b>Хоче безкоштовну перевірку роботи</b>\n"
        user_leads[user.id] = source
        await show_check_cta(message)
    elif site:
        # У таблицю — лише походження
        source = SITE_SOURCE
        # Менеджеру в групу — подробиці замовлення
        if site["work_type"]:
            site_info += f"📚 Робота: {html.escape(site['work_type'])}\n"
        if site["deadline"]:
            site_info += f"⏰ Дедлайн: {html.escape(site['deadline'])}\n"
        user_leads[user.id] = site_source_label(site)
        await show_site_cta(message, site)
    elif is_instagram_ad(lead_id):
        # У Google Sheets записуємо єдину назву джерела для реклами.
        source = "Бот трафік"
        # Технічний код оголошення зберігаємо для внутрішньої аналітики.
        site_info = f"📊 Кампанія: {html.escape(lead_id)}\n"
        user_leads[user.id] = source
        await show_instagram_ad_cta(message, lead_id)
    else:
        source = lead_id
        user_leads[user.id] = source
        await show_chat_cta(message)

    lead_id = source

    username = (
        f"@{user.username}"
        if user.username
        else "немає username"
    )

    text = (
        f"🆕 <b>Новий лід!</b>\n\n"
        f"👤 Ім'я: {html.escape(user.full_name)}\n"
        f"📱 Username: {html.escape(username)}\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"📣 Джерело: {html.escape(lead_id)}"
        + (f"\n{site_info.rstrip()}" if site_info else "")
    )

    if FORUM["on"]:
        topic_title = (
            "🔍 Перевірка"
            if check
            else site["work_type"]
            if site and site["work_type"]
            else lead_id
        )
        thread_id = await get_or_create_topic(
            user,
            source=lead_id,
            title_hint=topic_title,
            announce=False,
        )
        await send_to_topic(
            thread_id,
            user,
            text,
            parse_mode="HTML",
        )
        await post_to_leads(text, topic_of_user(user.id) or thread_id)
    else:
        await bot.send_message(
            GROUP_CHAT_ID,
            text,
            parse_mode="HTML",
        )

    asyncio.create_task(
        send_lead(
            user,
            lead_id,
        )
    )

    if MAKE_BOT_WEBHOOK_URL:

        asyncio.create_task(
            send_bot_start_event({
                "event": "bot_start",
                "lead_id": lead_id,
                "telegram_id": user.id,
                "username":
                    f"@{user.username}"
                    if user.username
                    else "",
                "full_name":
                    user.full_name,
                "timestamp":
                    int(
                        message.date.timestamp()
                    )
                    if message.date
                    else None,
            })
        )


# =========================================================
# /REPLY ID ТЕКСТ
#
# ВАЖЛИВО:
# ЦЕЙ HANDLER СТОЇТЬ ДО BROADCAST TEXT HANDLER
# =========================================================

@dp.message(
    Command("reply"),
    F.chat.id == GROUP_CHAT_ID,
)
async def reply_by_command(
    message: types.Message
) -> None:

    args = (
        message.text or ""
    ).split(maxsplit=2)

    if len(args) < 3:

        await message.reply(
            "❌ Невірний формат.\n\n"
            "Використовуй:\n"
            "/reply user_id текст"
        )

        return

    try:

        client_id = int(
            args[1]
        )

    except ValueError:

        await message.reply(
            "❌ Невірний user_id"
        )

        return

    text = args[2]

    try:

        await bot.send_message(
            chat_id=client_id,
            text=f"💬 Менеджер: {text}",
        )

        await message.reply(
            "✅ Відправлено клієнту"
        )

        # Якщо успішно відправили —
        # користувач активний
        asyncio.create_task(
            update_user_status(
                client_id,
                "✅ Активний",
            )
        )

    except TelegramForbiddenError:

        await message.reply(
            "🚫 Не відправлено: "
            "користувач заблокував бота."
        )

        asyncio.create_task(
            update_user_status(
                client_id,
                "🚫 Заблокував бота",
            )
        )

    except TelegramBadRequest as e:

        await message.reply(
            f"⚠️ Telegram не дозволив "
            f"відправити повідомлення:\n{e}"
        )

        asyncio.create_task(
            update_user_status(
                client_id,
                "⚠️ Недоступний",
            )
        )

    except Exception as e:

        print(
            "Reply command error:",
            e
        )

        await message.reply(
            f"❌ Помилка: {e}"
        )


# Фільтри перевіряють стан розсилки ПІД ЧАС кожного повідомлення.
# Це не дозволяє обробнику відповіді клієнту перехопити текст розсилки.
def is_broadcast_draft(message: types.Message) -> bool:
    return bool(
        message.from_user
        and message.from_user.id in broadcast_waiting_for_text
        and message.text
        and not message.text.startswith("/")
    )


def is_not_broadcast_draft(message: types.Message) -> bool:
    return not is_broadcast_draft(message)


# =========================================================
# REPLY НА ПОВІДОМЛЕННЯ КЛІЄНТА В ГРУПІ
# =========================================================

@dp.message(
    F.chat.id == GROUP_CHAT_ID,
    F.reply_to_message,
    is_not_broadcast_draft,
    legacy_mode,
)
async def reply_to_user(
    message: types.Message
) -> None:

    # Команди обробляються окремо
    if (
        message.text
        and message.text.startswith("/")
    ):
        return

    replied_text = (
        message.reply_to_message.html_text
        or message.reply_to_message.text
        or ""
    )

    match = re.search(
        r"<code>(\d+)</code>",
        replied_text,
    )

    if not match:

        match = re.search(
            r"ID:\s*(\d+)",
            replied_text,
        )

    if not match:

        await message.reply(
            "⚠️ Не знайшов ID клієнта "
            "в повідомленні, на яке ви відповідаєте."
        )

        return

    client_id = int(
        match.group(1)
    )

    try:

        if message.text:

            await bot.send_message(
                chat_id=client_id,
                text=(
                    f"💬 Менеджер: "
                    f"{message.text}"
                ),
            )

        elif (
            message.document
            or message.photo
            or message.video
            or message.voice
            or message.audio
            or message.animation
            or message.sticker
            or message.video_note
        ):

            await bot.copy_message(
                chat_id=client_id,
                from_chat_id=GROUP_CHAT_ID,
                message_id=message.message_id,
            )

        else:

            await message.reply(
                "⚠️ Цей тип повідомлення "
                "поки не підтримується."
            )

            return

        await message.reply(
            "✅ Відправлено клієнту"
        )

        asyncio.create_task(
            update_user_status(
                client_id,
                "✅ Активний",
            )
        )

    except TelegramForbiddenError:

        await message.reply(
            "🚫 Не відправлено: "
            "користувач заблокував бота."
        )

        asyncio.create_task(
            update_user_status(
                client_id,
                "🚫 Заблокував бота",
            )
        )

    except TelegramBadRequest as e:

        await message.reply(
            f"⚠️ Не вдалося відправити:\n{e}"
        )

        asyncio.create_task(
            update_user_status(
                client_id,
                "⚠️ Недоступний",
            )
        )

    except Exception as e:

        print(
            "Group reply error:",
            e
        )

        await message.reply(
            f"❌ Помилка: {e}"
        )


# =========================================================
# /BROADCAST
# =========================================================

@dp.message(
    Command("broadcast"),
    F.chat.id == GROUP_CHAT_ID,
    legacy_mode,
)
async def broadcast_command(
    message: types.Message
) -> None:

    global broadcast_running

    if broadcast_running:

        await message.reply(
            "⚠️ Розсилка вже виконується."
        )

        return

    user_id = message.from_user.id

    broadcast_waiting_for_text.add(
        user_id
    )

    # Старий незавершений текст видаляємо
    pending_broadcasts.pop(
        user_id,
        None
    )

    await message.reply(
        "📢 <b>Нова розсилка</b>\n\n"
        "Надішли ОДНИМ повідомленням текст, "
        "який потрібно відправити всім клієнтам.\n\n"
        "Для скасування:\n"
        "/cancelbroadcast",
        parse_mode="HTML",
    )


# =========================================================
# /CANCELBROADCAST
# =========================================================

@dp.message(
    Command("cancelbroadcast"),
    F.chat.id == GROUP_CHAT_ID,
)
async def cancel_broadcast(
    message: types.Message
) -> None:

    user_id = message.from_user.id

    broadcast_waiting_for_text.discard(
        user_id
    )

    pending_broadcasts.pop(
        user_id,
        None
    )

    await message.reply(
        "❌ Розсилку скасовано."
    )


# =========================================================
# ТЕКСТ ДЛЯ BROADCAST
#
# ЦЕЙ HANDLER СТОЇТЬ ПІСЛЯ /REPLY ТА /BROADCAST
# =========================================================

@dp.message(
    F.chat.id == GROUP_CHAT_ID,
    F.text,
    is_broadcast_draft,
    legacy_mode,
)
async def capture_broadcast_text(
    message: types.Message
) -> None:

    user_id = message.from_user.id

    # Якщо користувач не запускав /broadcast —
    # взагалі нічого не робимо
    if (
        user_id
        not in broadcast_waiting_for_text
    ):
        return

    # Команди ніколи не використовуємо
    # як текст розсилки
    if message.text.startswith("/"):
        return

    broadcast_waiting_for_text.discard(
        user_id
    )

    pending_broadcasts[
        user_id
    ] = message.text

    keyboard = types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text="✅ Розіслати",
                    callback_data=(
                        f"broadcast_confirm:"
                        f"{user_id}"
                    ),
                )
            ],
            [
                types.InlineKeyboardButton(
                    text="❌ Скасувати",
                    callback_data=(
                        f"broadcast_cancel:"
                        f"{user_id}"
                    ),
                )
            ],
        ]
    )

    await message.reply(
        "📢 <b>Попередній перегляд:</b>\n\n"
        f"{html.escape(message.text)}\n\n"
        "⚠️ Це повідомлення буде "
        "відправлено ВСІМ користувачам "
        "із таблиці.\n\n"
        "Почати розсилку?",
        parse_mode="HTML",
        reply_markup=keyboard,
    )


# =========================================================
# BROADCAST — СКАСУВАННЯ КНОПКОЮ
# =========================================================

@dp.callback_query(
    F.data.startswith(
        "broadcast_cancel:"
    )
)
async def broadcast_cancel_callback(
    callback: types.CallbackQuery
) -> None:

    owner_id = int(
        callback.data.split(":")[1]
    )

    if (
        callback.from_user.id
        != owner_id
    ):

        await callback.answer(
            "Це не ваша розсилка.",
            show_alert=True,
        )

        return

    pending_broadcasts.pop(
        owner_id,
        None,
    )

    broadcast_waiting_for_text.discard(
        owner_id
    )

    await callback.message.edit_text(
        "❌ Розсилку скасовано."
    )

    await callback.answer()


# =========================================================
# BROADCAST — ПІДТВЕРДЖЕННЯ
# =========================================================

@dp.callback_query(
    F.data.startswith(
        "broadcast_confirm:"
    )
)
async def broadcast_confirm_callback(
    callback: types.CallbackQuery
) -> None:

    global broadcast_running

    owner_id = int(
        callback.data.split(":")[1]
    )

    if (
        callback.from_user.id
        != owner_id
    ):

        await callback.answer(
            "Це не ваша розсилка.",
            show_alert=True,
        )

        return

    if broadcast_running:

        await callback.answer(
            "Розсилка вже виконується.",
            show_alert=True,
        )

        return

    broadcast_text = (
        pending_broadcasts.get(
            owner_id
        )
    )

    if not broadcast_text:

        await callback.answer(
            "Текст розсилки не знайдено.",
            show_alert=True,
        )

        return

    broadcast_running = True

    await callback.answer()

    await callback.message.edit_text(
        "⏳ Отримую список клієнтів "
        "із таблиці..."
    )

    try:

        users = (
            await get_broadcast_users()
        )

        if not users:

            await callback.message.edit_text(
                "❌ Не вдалося отримати "
                "користувачів із Google Sheets."
            )

            return

        total = len(users)

        await callback.message.edit_text(
            "🚀 <b>Розсилка почалась</b>\n\n"
            f"👥 Користувачів у базі: {total}",
            parse_mode="HTML",
        )

        sent = 0
        blocked = 0
        errors = 0

        for user in users:

            telegram_id = user.get(
                "telegram_id"
            )

            if not telegram_id:
                continue

            try:

                client_id = int(
                    telegram_id
                )

            except (
                ValueError,
                TypeError,
            ):

                errors += 1
                continue

            try:

                await bot.send_message(
                    chat_id=client_id,
                    text=broadcast_text,
                )

                sent += 1

                await update_user_status(
                    telegram_id,
                    "✅ Активний",
                )

            except TelegramForbiddenError:

                blocked += 1

                await update_user_status(
                    telegram_id,
                    "🚫 Заблокував бота",
                )

            except TelegramRetryAfter as e:

                # Telegram просить зачекати
                await asyncio.sleep(
                    e.retry_after + 1
                )

                try:

                    await bot.send_message(
                        chat_id=client_id,
                        text=broadcast_text,
                    )

                    sent += 1

                    await update_user_status(
                        telegram_id,
                        "✅ Активний",
                    )

                except TelegramForbiddenError:

                    blocked += 1

                    await update_user_status(
                        telegram_id,
                        "🚫 Заблокував бота",
                    )

                except TelegramBadRequest:

                    errors += 1

                    await update_user_status(
                        telegram_id,
                        "⚠️ Недоступний",
                    )

                except Exception as e2:

                    print(
                        "Broadcast retry error "
                        f"{telegram_id}:",
                        e2,
                    )

                    errors += 1

                    await update_user_status(
                        telegram_id,
                        "⚠️ Помилка",
                    )

            except TelegramBadRequest:

                errors += 1

                await update_user_status(
                    telegram_id,
                    "⚠️ Недоступний",
                )

            except Exception as e:

                print(
                    "Broadcast error "
                    f"{telegram_id}:",
                    e,
                )

                errors += 1

                await update_user_status(
                    telegram_id,
                    "⚠️ Помилка",
                )

            # Маленька пауза між повідомленнями
            await asyncio.sleep(0.08)

        pending_broadcasts.pop(
            owner_id,
            None,
        )

        await bot.send_message(
            GROUP_CHAT_ID,
            "✅ <b>Розсилку завершено!</b>\n\n"
            f"👥 Всього в базі: {total}\n"
            f"✅ Відправлено: {sent}\n"
            f"🚫 Заблокували бота: {blocked}\n"
            f"⚠️ Інші помилки: {errors}",
            parse_mode="HTML",
        )

    except Exception as e:

        print(
            "Broadcast fatal error:",
            e,
        )

        await bot.send_message(
            GROUP_CHAT_ID,
            f"❌ Помилка розсилки:\n{e}",
        )

    finally:

        broadcast_running = False


# =========================================================
# ПОВІДОМЛЕННЯ ВІД КЛІЄНТА -> ГРУПА
# =========================================================

@dp.message(
    F.chat.type == "private"
)
async def forward_to_group(
    message: types.Message
) -> None:

    # Команди сюди не перекидаємо
    if (
        message.text
        and message.text.startswith("/")
    ):
        return

    user = message.from_user

    if FORUM["on"]:
        await client_to_topic(message)
        return

    username = (
        f"@{user.username}"
        if user.username
        else "немає username"
    )

    content = extract_message_content(
        message
    )

    lead_id = user_leads.get(
        user.id,
        "unknown",
    )

    text = (
        f"💬 <b>Повідомлення від клієнта</b>\n"
        f"👤 {html.escape(user.full_name)} ({html.escape(username)})\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"📣 Lead ID: "
        f"<code>{html.escape(lead_id)}</code>\n\n"
        f"➡️ {html.escape(content)}"
    )

    await bot.send_message(
        GROUP_CHAT_ID,
        text,
        parse_mode="HTML",
    )

    if (
        message.document
        or message.photo
        or message.video
        or message.voice
        or message.audio
        or message.sticker
        or message.video_note
        or message.animation
    ):

        await bot.forward_message(
            chat_id=GROUP_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )



# =========================================================
# ГІЛКИ: КОЖЕН КЛІЄНТ — ОКРЕМА ГІЛКА В ГРУПІ
# =========================================================

_db = None


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        _db = sqlite3.connect(
            os.path.join(DATA_DIR, "easyfive_bot.db"),
            check_same_thread=False,
        )
        _db.execute(
            "CREATE TABLE IF NOT EXISTS topics ("
            "user_id INTEGER PRIMARY KEY, "
            "thread_id INTEGER NOT NULL, "
            "source TEXT, "
            "created INTEGER)"
        )
        _db.execute(
            "CREATE TABLE IF NOT EXISTS meta ("
            "k TEXT PRIMARY KEY, v TEXT)"
        )
        _db.commit()
    return _db


def meta_get(k: str) -> str | None:
    row = db().execute(
        "SELECT v FROM meta WHERE k=?", (k,)
    ).fetchone()
    return row[0] if row else None


def meta_set(k: str, v: str) -> None:
    db().execute(
        "INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)",
        (k, v),
    )
    db().commit()


def topic_of_user(user_id: int) -> int | None:
    row = db().execute(
        "SELECT thread_id FROM topics WHERE user_id=?",
        (user_id,),
    ).fetchone()
    return row[0] if row else None


def user_of_topic(thread_id: int) -> int | None:
    row = db().execute(
        "SELECT user_id FROM topics WHERE thread_id=?",
        (thread_id,),
    ).fetchone()
    return row[0] if row else None


def save_topic(user_id: int, thread_id: int, source: str) -> None:
    db().execute(
        "INSERT OR REPLACE INTO topics "
        "(user_id, thread_id, source, created) VALUES (?, ?, ?, ?)",
        (user_id, thread_id, source, int(time.time())),
    )
    db().commit()


# Кольори іконок гілок (дозволені Telegram)
TOPIC_COLORS = {
    "site": 0x6FB9F0,       # синій — сайт
    "insta": 0xFF93B2,      # рожевий — реклама Instagram
    "other": 0xFFD67E,      # жовтий — інше
}

_topic_locks: dict[int, asyncio.Lock] = {}


def topic_color(source: str) -> int:
    if source.startswith(SITE_SOURCE):
        return TOPIC_COLORS["site"]
    if source == "Бот трафік":
        return TOPIC_COLORS["insta"]
    return TOPIC_COLORS["other"]


async def get_or_create_topic(
    user: types.User,
    source: str | None = None,
    title_hint: str | None = None,
    force_new: bool = False,
    announce: bool = True,
) -> int:
    lock = _topic_locks.setdefault(user.id, asyncio.Lock())
    async with lock:
        if not force_new:
            existing = topic_of_user(user.id)
            if existing:
                return existing

        source = source or user_leads.get(user.id, "unknown")
        name = user.full_name or "Клієнт"
        if user.username:
            name += f" @{user.username}"
        hint = title_hint or source
        title = f"{name} · {hint}" if hint else name
        title = title[:120]

        topic = await bot.create_forum_topic(
            chat_id=GROUP_CHAT_ID,
            name=title,
            icon_color=topic_color(source),
        )
        thread_id = topic.message_thread_id
        save_topic(user.id, thread_id, source)

        if announce:
            username = (
                f"@{user.username}" if user.username else "немає username"
            )
            await bot.send_message(
                GROUP_CHAT_ID,
                f"👤 <b>{html.escape(user.full_name)}</b> "
                f"({html.escape(username)})\n"
                f"🆔 ID: <code>{user.id}</code>\n"
                f"📣 Джерело: {html.escape(source)}",
                parse_mode="HTML",
                message_thread_id=thread_id,
            )
        return thread_id


def _topic_gone(e: Exception) -> bool:
    t = str(e).lower()
    return "thread" in t or "topic" in t


async def send_to_topic(
    thread_id: int,
    user: types.User,
    text: str,
    **kw,
) -> None:
    try:
        await bot.send_message(
            GROUP_CHAT_ID, text, message_thread_id=thread_id, **kw
        )
    except TelegramBadRequest as e:
        if not _topic_gone(e):
            raise
        new_id = await get_or_create_topic(user, force_new=True)
        await bot.send_message(
            GROUP_CHAT_ID, text, message_thread_id=new_id, **kw
        )


async def client_to_topic(message: types.Message) -> None:
    user = message.from_user
    thread_id = await get_or_create_topic(user)
    # Пересилаємо (а не копіюємо), щоб у групі було видно
    # «Переслано від <ім'я клієнта>» — одразу зрозуміло, хто пише.
    try:
        await bot.forward_message(
            chat_id=GROUP_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
            message_thread_id=thread_id,
        )
    except TelegramBadRequest as e:
        if _topic_gone(e):
            thread_id = await get_or_create_topic(user, force_new=True)
            await bot.forward_message(
                chat_id=GROUP_CHAT_ID,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
                message_thread_id=thread_id,
            )
        else:
            # Те, що не копіюється (напр. опитування) — описом
            await bot.send_message(
                GROUP_CHAT_ID,
                f"➡️ {html.escape(extract_message_content(message))}",
                parse_mode="HTML",
                message_thread_id=thread_id,
            )


async def ensure_broadcast_topic() -> int:
    saved = meta_get("broadcast_thread")
    if saved:
        return int(saved)
    topic = await bot.create_forum_topic(
        chat_id=GROUP_CHAT_ID,
        name="📣 Розсилка",
        icon_color=0xFB6F5F,
    )
    meta_set("broadcast_thread", str(topic.message_thread_id))
    await bot.send_message(
        GROUP_CHAT_ID,
        "📣 <b>Тут робимо розсилки.</b>\n\n"
        "Надішліть сюди текст (або фото з підписом) — "
        "бот покаже кнопки «Розіслати» / «Скасувати».\n"
        "Отримають усі клієнти з таблиці.",
        parse_mode="HTML",
        message_thread_id=topic.message_thread_id,
    )
    return topic.message_thread_id


async def ensure_leads_topic() -> int:
    saved = meta_get("leads_thread")
    if saved:
        return int(saved)
    topic = await bot.create_forum_topic(
        chat_id=GROUP_CHAT_ID,
        name="🆕 Ліди",
        icon_color=0x8EEE98,
    )
    meta_set("leads_thread", str(topic.message_thread_id))
    await bot.send_message(
        GROUP_CHAT_ID,
        "🆕 <b>Тут збираються всі нові ліди.</b>\n"
        "Під кожним — кнопка, що відкриває чат із клієнтом.",
        parse_mode="HTML",
        message_thread_id=topic.message_thread_id,
    )
    return topic.message_thread_id


def topic_link(thread_id: int) -> str:
    cid = str(GROUP_CHAT_ID)
    cid = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
    return f"https://t.me/c/{cid}/{thread_id}"


async def post_to_leads(text: str, thread_id: int) -> None:
    try:
        leads = await ensure_leads_topic()
        kb = types.InlineKeyboardMarkup(
            inline_keyboard=[[
                types.InlineKeyboardButton(
                    text="💬 Відкрити чат з клієнтом",
                    url=topic_link(thread_id),
                )
            ]]
        )
        await bot.send_message(
            GROUP_CHAT_ID,
            text,
            parse_mode="HTML",
            message_thread_id=leads,
            reply_markup=kb,
        )
    except Exception as e:
        print("Leads topic error:", e)


def broadcast_thread_id() -> int | None:
    v = meta_get("broadcast_thread")
    return int(v) if v else None


def is_human_content(message: types.Message) -> bool:
    if not message.from_user or message.from_user.is_bot:
        return False
    if message.text and message.text.startswith("/"):
        return False
    return bool(
        message.text
        or message.photo
        or message.document
        or message.video
        or message.voice
        or message.audio
        or message.animation
        or message.sticker
        or message.video_note
    )


# ---------- /id: показати ID групи ----------

@dp.message(Command("id"))
async def chat_id_cmd(message: types.Message) -> None:
    await message.reply(
        f"ID цього чату: <code>{message.chat.id}</code>\n"
        f"Гілки: {'увімкнені ✅' if message.chat.is_forum else 'вимкнені'}",
        parse_mode="HTML",
    )


# ---------- Розсилка через гілку «📣 Розсилка» ----------

# message_id у гілці розсилки -> True (очікує підтвердження)
forum_pending: dict[int, bool] = {}


@dp.message(
    F.chat.id == GROUP_CHAT_ID,
    forum_mode,
    lambda m: bool(
        m.message_thread_id
        and m.message_thread_id == broadcast_thread_id()
    ),
)
async def forum_broadcast_draft(message: types.Message) -> None:
    if not is_human_content(message):
        return
    forum_pending[message.message_id] = True
    kb = types.InlineKeyboardMarkup(
        inline_keyboard=[[
            types.InlineKeyboardButton(
                text="✅ Розіслати всім",
                callback_data=f"fbc_ok:{message.message_id}",
            ),
            types.InlineKeyboardButton(
                text="❌ Скасувати",
                callback_data=f"fbc_no:{message.message_id}",
            ),
        ]]
    )
    await message.reply(
        "⚠️ Це повідомлення буде відправлено ВСІМ клієнтам із таблиці. "
        "Розіслати?",
        reply_markup=kb,
    )


@dp.callback_query(F.data.startswith("fbc_no:"))
async def forum_broadcast_cancel(callback: types.CallbackQuery) -> None:
    mid = int(callback.data.split(":")[1])
    forum_pending.pop(mid, None)
    await callback.message.edit_text("❌ Розсилку скасовано.")
    await callback.answer()


@dp.callback_query(F.data.startswith("fbc_ok:"))
async def forum_broadcast_confirm(callback: types.CallbackQuery) -> None:
    global broadcast_running
    mid = int(callback.data.split(":")[1])
    if not forum_pending.pop(mid, None):
        await callback.answer("Ця розсилка вже неактуальна.", show_alert=True)
        return
    if broadcast_running:
        forum_pending[mid] = True
        await callback.answer("Розсилка вже виконується.", show_alert=True)
        return
    broadcast_running = True
    await callback.answer()
    status = callback.message
    try:
        await status.edit_text("⏳ Отримую список клієнтів із таблиці...")
        users = await get_broadcast_users()
        if not users:
            await status.edit_text(
                "❌ Не вдалося отримати клієнтів із Google Sheets."
            )
            return
        await status.edit_text(f"🚀 Розсилка почалась. Клієнтів: {len(users)}")
        sent = blocked = errors = 0
        for u in users:
            tid = u.get("telegram_id")
            try:
                cid = int(tid)
            except (TypeError, ValueError):
                errors += 1
                continue
            for attempt in range(2):
                try:
                    await bot.copy_message(
                        chat_id=cid,
                        from_chat_id=GROUP_CHAT_ID,
                        message_id=mid,
                    )
                    sent += 1
                    await update_user_status(tid, "✅ Активний")
                    break
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                    continue
                except TelegramForbiddenError:
                    blocked += 1
                    await update_user_status(tid, "🚫 Заблокував бота")
                    break
                except TelegramBadRequest:
                    errors += 1
                    await update_user_status(tid, "⚠️ Недоступний")
                    break
                except Exception as e:
                    print("Broadcast error", tid, e)
                    errors += 1
                    break
            await asyncio.sleep(0.08)
        await status.edit_text(
            "✅ Розсилку завершено!\n\n"
            f"👥 Всього в базі: {len(users)}\n"
            f"✅ Відправлено: {sent}\n"
            f"🚫 Заблокували бота: {blocked}\n"
            f"⚠️ Інші помилки: {errors}"
        )
    except Exception as e:
        print("Forum broadcast fatal:", e)
        try:
            await status.edit_text(f"❌ Помилка розсилки:\n{e}")
        except Exception:
            pass
    finally:
        broadcast_running = False


# ---------- Відповідь менеджера в гілці -> клієнту ----------

@dp.message(
    F.chat.id == GROUP_CHAT_ID,
    forum_mode,
    F.message_thread_id,
)
async def topic_to_client(message: types.Message) -> None:
    if not is_human_content(message):
        return
    client_id = user_of_topic(message.message_thread_id)
    if not client_id:
        return
    try:
        await bot.copy_message(
            chat_id=client_id,
            from_chat_id=GROUP_CHAT_ID,
            message_id=message.message_id,
        )
        try:
            await bot.set_message_reaction(
                chat_id=GROUP_CHAT_ID,
                message_id=message.message_id,
                reaction=[types.ReactionTypeEmoji(emoji="👍")],
            )
        except Exception:
            pass
        asyncio.create_task(update_user_status(client_id, "✅ Активний"))
    except TelegramForbiddenError:
        await message.reply("🚫 Не відправлено: клієнт заблокував бота.")
        asyncio.create_task(update_user_status(client_id, "🚫 Заблокував бота"))
    except TelegramBadRequest as e:
        await message.reply(f"⚠️ Не вдалося відправити:\n{e}")
    except Exception as e:
        print("Topic reply error:", e)
        await message.reply(f"❌ Помилка: {e}")


# =========================================================
# /RESTART
# =========================================================

@dp.message(Command("restart"))
async def restart_cmd(
    message: types.Message
) -> None:

    await show_chat_cta(
        message
    )


# =========================================================
# /CONTACTS
# =========================================================

@dp.message(Command("contacts"))
async def contacts_cmd(
    message: types.Message
) -> None:

    kb = types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text="✉️ Написати менеджеру",
                    url=(
                        f"https://t.me/"
                        f"{MANAGER_USERNAME}"
                    ),
                )
            ]
        ]
    )

    await message.answer(
        "📞 <b>Контакти Easy.Five</b>\n\n"
        "Менеджер відповість "
        "найближчим часом 👇",
        parse_mode="HTML",
        reply_markup=kb,
    )


# =========================================================
# ЗАПУСК
# =========================================================

async def main() -> None:

    print("🤖 Bot started")

    try:
        chat = await bot.get_chat(GROUP_CHAT_ID)
        FORUM["on"] = bool(getattr(chat, "is_forum", False))
    except Exception as e:
        print("Cannot read group:", e)

    if FORUM["on"]:
        db()
        try:
            await ensure_leads_topic()
        except Exception as e:
            print("Leads topic error:", e)
        try:
            await ensure_broadcast_topic()
        except Exception as e:
            print("Broadcast topic error:", e)
        print(f"🧵 Режим гілок увімкнено. Дані: {DATA_DIR}")
    else:
        print("💬 Звичайний режим групи (без гілок)")

    await dp.start_polling(
        bot
    )


if __name__ == "__main__":
    asyncio.run(main())
