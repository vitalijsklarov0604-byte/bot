
"""
NormPlavbot — Telegram-бот для расчёта плавательных разрядов.

Установка:
    pip install -U aiogram aiohttp

Рядом с bot.py должны находиться:
    norms.json

Переменные окружения:
    BOT_TOKEN  — токен Telegram-бота (обязательно)
    CHANNEL_ID — канал для проверки подписки, по умолчанию @vodaisport
    NORMS_FILE — путь к norms.json (необязательно)

Запуск:
    python bot.py

Статистика:
    /stats — доступна только ADMIN_IDS.
    Данные хранятся в normplavbot.db и не теряются после перезапуска.
"""

import asyncio
import html
import json
import logging
import os
import random
import re
import sqlite3
import time
import urllib.parse

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage


# ---------------------------------------------------------------------------
# НАСТРОЙКИ
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent

TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@vodaisport").strip()

ADMIN_IDS = {1359760468}

NORMS_FILE = os.getenv("NORMS_FILE", "norms.json")
DATABASE_FILE = BASE_DIR / "normplavbot.db"

CHANNEL_URL = f"https://t.me/{CHANNEL_ID.lstrip('@')}"
MAX_SHARE_TEXT_LENGTH = 256

CACHE_TTL = 300
USER_DATA_TTL = 600

MAX_CALC_PER_MINUTE = 5
MAX_CALC_PER_DAY = 20

MINUTE_INTERVAL = 60
DAY_INTERVAL = 86400

STYLE_EMOJIS = {
    "Вольный стиль": "🐇",
    "На спине": "🐪",
    "Брасс": "🐸",
    "Баттерфляй": "🦋",
    "Комплексное плавание": "🦦",
}

CHANNEL_MAX_URL = (
    "https://max.ru/join/"
    "QyycjO9whu5tjBVawCdfjoiW988UKPF7swudmSOPq-I"
)

BOT_PUBLIC_URL = "https://t.me/NormPlavbot"


# ---------------------------------------------------------------------------
# ЛОГИРОВАНИЕ И ПРОВЕРКА НАСТРОЕК
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

logger = logging.getLogger(__name__)

if not TOKEN:
    raise RuntimeError(
        "Не задан BOT_TOKEN. Укажите токен в переменной окружения BOT_TOKEN."
    )

if not CHANNEL_ID:
    raise RuntimeError("Переменная CHANNEL_ID не должна быть пустой.")


# ---------------------------------------------------------------------------
# ЗАГРУЗКА НОРМАТИВОВ
# ---------------------------------------------------------------------------

norms_path = Path(NORMS_FILE)

if not norms_path.is_absolute():
    norms_path = BASE_DIR / norms_path

if not norms_path.is_file():
    raise FileNotFoundError(
        f"Не найден файл нормативов: {norms_path}"
    )

try:
    with norms_path.open("r", encoding="utf-8") as file:
        norms: dict[str, Any] = json.load(file)

except json.JSONDecodeError as exc:
    raise RuntimeError(
        f"Некорректный JSON в файле нормативов: {exc}"
    ) from exc

if not isinstance(norms, dict) or not norms:
    raise RuntimeError("Файл norms.json пуст или имеет неверную структуру.")


# ---------------------------------------------------------------------------
# БАЗА ДАННЫХ SQLITE
# ---------------------------------------------------------------------------

def get_db_connection():
    """Создаёт соединение с базой данных."""
    connection = sqlite3.connect(DATABASE_FILE)
    connection.row_factory = sqlite3.Row
    return connection


def current_datetime():
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


def current_timestamp():
    return current_datetime().isoformat(timespec="seconds")


def init_database():
    """Создаёт таблицы при первом запуске."""

    with get_db_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS user_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                activity_date TEXT NOT NULL,
                UNIQUE(user_id, activity_date)
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS calculations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                pool TEXT NOT NULL,
                gender TEXT NOT NULL,
                style TEXT NOT NULL,
                distance TEXT NOT NULL,
                result_time REAL NOT NULL,
                rank TEXT
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS calculation_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_calculations_user
            ON calculations(user_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_calculations_date
            ON calculations(created_at)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_activity_user
            ON user_activity(user_id)
        """)

    logger.info("База статистики готова: %s", DATABASE_FILE)


def record_user_activity(user_id: int):
    """Записывает пользователя и день его активности."""

    now = current_timestamp()
    today = current_datetime().date().isoformat()

    with get_db_connection() as connection:
        connection.execute("""
            INSERT INTO users (user_id, first_seen, last_seen)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET last_seen = excluded.last_seen
        """, (user_id, now, now))

        connection.execute("""
            INSERT OR IGNORE INTO user_activity
            (user_id, activity_date)
            VALUES (?, ?)
        """, (user_id, today))


def start_calculation_session(user_id: int) -> int:
    """Создаёт запись о начале расчёта."""

    with get_db_connection() as connection:
        cursor = connection.execute("""
            INSERT INTO calculation_sessions
            (user_id, started_at, completed_at)
            VALUES (?, ?, NULL)
        """, (user_id, current_timestamp()))

        return cursor.lastrowid


def complete_calculation_session(session_id: int | None):
    """Отмечает сессию как завершённую."""

    if session_id is None:
        return

    with get_db_connection() as connection:
        connection.execute("""
            UPDATE calculation_sessions
            SET completed_at = ?
            WHERE id = ? AND completed_at IS NULL
        """, (current_timestamp(), session_id))


def save_calculation(
    user_id: int,
    pool: str,
    gender: str,
    style: str,
    distance: str,
    result_time: float,
    rank: str | None,
):
    """Сохраняет успешно выполненный расчёт."""

    now = current_timestamp()

    with get_db_connection() as connection:
        connection.execute("""
            INSERT INTO calculations (
                user_id,
                created_at,
                pool,
                gender,
                style,
                distance,
                result_time,
                rank
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id,
            now,
            pool,
            gender,
            style,
            distance,
            result_time,
            rank,
        ))

        today = current_datetime().date().isoformat()

        connection.execute("""
            INSERT OR IGNORE INTO user_activity
            (user_id, activity_date)
            VALUES (?, ?)
        """, (user_id, today))

        connection.execute("""
            UPDATE users
            SET last_seen = ?
            WHERE user_id = ?
        """, (now, user_id))


def get_admin_statistics() -> dict[str, Any]:
    """Собирает статистику для административной панели."""

    now = current_datetime()
    week_ago = (now - timedelta(days=7)).isoformat(timespec="seconds")
    today = now.date().isoformat()
    abandoned_before = (
        now - timedelta(hours=1)
    ).isoformat(timespec="seconds")

    with get_db_connection() as connection:

        total_users = connection.execute("""
            SELECT COUNT(*) FROM users
        """).fetchone()[0]

        new_users_week = connection.execute("""
            SELECT COUNT(*) FROM users
            WHERE first_seen >= ?
        """, (week_ago,)).fetchone()[0]

        total_calculations = connection.execute("""
            SELECT COUNT(*) FROM calculations
        """).fetchone()[0]

        calculations_week = connection.execute("""
            SELECT COUNT(*) FROM calculations
            WHERE created_at >= ?
        """, (week_ago,)).fetchone()[0]

        active_users_week = connection.execute("""
            SELECT COUNT(DISTINCT user_id)
            FROM user_activity
            WHERE activity_date >= ?
        """, ((now - timedelta(days=7)).date().isoformat(),)).fetchone()[0]

        returning_users = connection.execute("""
            SELECT COUNT(*)
            FROM (
                SELECT user_id
                FROM user_activity
                GROUP BY user_id
                HAVING COUNT(DISTINCT activity_date) >= 2
            )
        """).fetchone()[0]

        popular_distances = connection.execute("""
            SELECT distance, COUNT(*) AS total
            FROM calculations
            GROUP BY distance
            ORDER BY total DESC
            LIMIT 5
        """).fetchall()

        popular_styles = connection.execute("""
            SELECT style, COUNT(*) AS total
            FROM calculations
            GROUP BY style
            ORDER BY total DESC
            LIMIT 5
        """).fetchall()

        popular_pools = connection.execute("""
            SELECT pool, COUNT(*) AS total
            FROM calculations
            GROUP BY pool
            ORDER BY total DESC
        """).fetchall()

        unfinished_sessions = connection.execute("""
            SELECT COUNT(*)
            FROM calculation_sessions
            WHERE completed_at IS NULL
            AND started_at < ?
        """, (abandoned_before,)).fetchone()[0]

        completed_sessions = connection.execute("""
            SELECT COUNT(*)
            FROM calculation_sessions
            WHERE completed_at IS NOT NULL
        """).fetchone()[0]

    returning_percent = (
        returning_users / total_users * 100
        if total_users else 0
    )

    average_calculations = (
        total_calculations / total_users
        if total_users else 0
    )

    return {
        "total_users": total_users,
        "new_users_week": new_users_week,
        "total_calculations": total_calculations,
        "calculations_week": calculations_week,
        "active_users_week": active_users_week,
        "returning_users": returning_users,
        "returning_percent": returning_percent,
        "average_calculations": average_calculations,
        "popular_distances": popular_distances,
        "popular_styles": popular_styles,
        "popular_pools": popular_pools,
        "unfinished_sessions": unfinished_sessions,
        "completed_sessions": completed_sessions,
        "today": today,
    }


def format_admin_statistics(stats: dict[str, Any]) -> str:
    """Формирует текст административного отчёта."""

    lines = [
        "📊 <b>СТАТИСТИКА NORMPLAVBOT</b>",
        "",
        "👥 <b>Пользователи</b>",
        f"Всего пользователей: <b>{stats['total_users']}</b>",
        f"Новых за 7 дней: <b>{stats['new_users_week']}</b>",
        f"Активных за 7 дней: <b>{stats['active_users_week']}</b>",
        f"Вернулись в другие дни: <b>{stats['returning_users']}</b>",
        f"Возвращаемость: <b>{stats['returning_percent']:.1f}%</b>",
        "",
        "🏊 <b>Расчёты</b>",
        f"Всего расчётов: <b>{stats['total_calculations']}</b>",
        f"Расчётов за 7 дней: <b>{stats['calculations_week']}</b>",
        f"В среднем на пользователя: <b>{stats['average_calculations']:.2f}</b>",
        "",
        "📏 <b>Популярные дистанции</b>",
    ]

    if stats["popular_distances"]:
        for item in stats["popular_distances"]:
            lines.append(
                f"• {html.escape(str(item['distance']))}: "
                f"<b>{item['total']}</b>"
            )
    else:
        lines.append("Пока нет данных.")

    lines.extend(["", "🦋 <b>Популярные стили</b>"])

    if stats["popular_styles"]:
        for item in stats["popular_styles"]:
            lines.append(
                f"• {html.escape(str(item['style']))}: "
                f"<b>{item['total']}</b>"
            )
    else:
        lines.append("Пока нет данных.")

    lines.extend(["", "🏊 <b>Бассейны</b>"])

    if stats["popular_pools"]:
        for item in stats["popular_pools"]:
            lines.append(
                f"• {html.escape(str(item['pool']))}: "
                f"<b>{item['total']}</b>"
            )
    else:
        lines.append("Пока нет данных.")

    lines.extend([
        "",
        "⚙️ <b>Сессии</b>",
        f"Завершённых: <b>{stats['completed_sessions']}</b>",
        f"Незавершённых более часа: <b>{stats['unfinished_sessions']}</b>",
        "",
        f"<i>Дата отчёта: {stats['today']}</i>",
    ])

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# БОТ И ДАННЫЕ В ПАМЯТИ
# ---------------------------------------------------------------------------

bot = Bot(
    token=TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)

dp = Dispatcher(storage=MemoryStorage())

user_data: dict[int, dict[str, Any]] = {}
subscription_cache: dict[int, tuple[float, bool]] = {}
user_calc_requests: defaultdict[int, deque[float]] = defaultdict(deque)


# ---------------------------------------------------------------------------
# ЮМОРИСТИЧЕСКИЕ ФРАЗЫ
# ---------------------------------------------------------------------------

FUNNY_PHRASES = {
    "no_rank": [
        "Не тонешь — уже чемпион!",
        "Твой заплыв ещё впереди. Главное — не забыть очки. 🥽",
        "Фелпс тоже когда-то начинал. Но без спешки. 🐠",
        "Каждый рекорд начинается с первого гребка. 🌊",
        "Пока без разряда. Зато с характером!",
        "Вода тебя уже знает. Теперь осталось познакомиться с секундомером.",
    ],
    "low_rank": [
        "Быстрее туристов? Ты уже легенда бассейна. 🏊",
        "Утка на соседней дорожке начинает нервничать. 🦆",
        "Добавь «пловец» в профиль. Заслужил!",
        "Ты уже не просто пришёл поплавать. Есть результат!",
        "Водная стихия приняла тебя в свои ряды. 🌊",
    ],
    "high_rank": [
        "Легенда? Секундомер уже просит автограф.",
        "Вода вскипает. Пора открывать чемпионат! 🔥",
        "Рыбы обсуждают твой результат. 🐟",
        "Кажется, дорожек в бассейне скоро станет мало.",
        "С таким результатом даже секундомер нервничает.",
    ],
    "improvement": [
        "До цели осталось совсем немного. Секундомер уже предупреждён!",
        "Каждая сотая имеет значение. Даже самая вредная.",
        "Это не провал. Это точная координата следующей цели.",
        "Ещё немного — и нормативу придётся подвинуться.",
        "Секундомер не сдаётся. Но и ты не сдавайся!",
    ],
}


# ---------------------------------------------------------------------------
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ---------------------------------------------------------------------------

def wizard_screen(step: int, title: str, *details: str) -> str:
    progress = "●" * step + "○" * (5 - step)
    body = "\n".join(html.escape(str(item)) for item in details)

    return (
        "<b>🏊 РАСЧЁТ РАЗРЯДА</b>\n"
        f"<code>{progress}</code>  <b>{step}/5 · {html.escape(title)}</b>\n\n"
        f"{body}"
    )


def time_entry_screen(data: dict[str, Any], error: str | None = None) -> str:
    details = [
        f"Бассейн: {data.get('pool', '')}",
        f"Пол: {data.get('gender', '')}",
        f"Стиль: {data.get('style', '')}",
        f"Дистанция: {data.get('distance', '')}",
    ]

    if error:
        details.append(f"⚠️ {error}")

    details.append(
        "Введите время в формате мин:сек.сот или секунд.\n"
        "Например: 1:45.32 или 50.23."
    )

    return wizard_screen(5, "Ваше время", *details)


def make_pool_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="Бассейн 📏 25 м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏 50 м", callback_data="pool_50 м"),
    )
    return builder.as_markup()


def make_gender_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="👨 Мужчины", callback_data="gender_Мужчины"),
        InlineKeyboardButton(text="👩 Женщины", callback_data="gender_Женщины"),
    )
    builder.row(
        InlineKeyboardButton(text="🏠 Главное меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_pool"),
    )
    return builder.as_markup()


def make_subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подписаться", url=CHANNEL_URL)],
            [
                InlineKeyboardButton(
                    text="🔄 Проверить подписку",
                    callback_data="check_sub",
                )
            ],
        ]
    )


def make_style_keyboard(styles: list[str]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    for style in styles:
        emoji = STYLE_EMOJIS.get(style, "🏊")
        builder.add(
            InlineKeyboardButton(
                text=f"{emoji} {style}",
                callback_data=f"style_{style}",
            )
        )

    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(text="🏠 В меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_pool"),
    )
    return builder.as_markup()


def make_distance_keyboard(distances: list[str]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    for distance in distances:
        builder.add(
            InlineKeyboardButton(
                text=str(distance),
                callback_data=f"distance_{distance}",
            )
        )

    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(text="🏠 В меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_gender"),
    )
    return builder.as_markup()


def parse_user_time(value: str) -> float:
    value = value.strip().replace(",", ".")

    if not value or len(value) > 10:
        raise ValueError("Введите время длиной не более 10 символов.")

    if ":" in value:
        if value.count(":") != 1:
            raise ValueError("Используйте формат мин:сек.сот.")

        minutes_text, seconds_text = value.split(":", 1)

        if not minutes_text.isdigit():
            raise ValueError("Некорректно указаны минуты.")

        if not re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?", seconds_text):
            raise ValueError("Некорректно указаны секунды.")

        minutes = int(minutes_text)
        seconds = float(seconds_text)

        if seconds >= 60:
            raise ValueError("Секунды должны быть меньше 60.")

        result = minutes * 60 + seconds

    else:
        if not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", value):
            raise ValueError("Используйте формат секунд, например 50.23.")

        result = float(value)

    if result <= 0:
        raise ValueError("Время должно быть больше нуля.")

    if result > 1800:
        raise ValueError("Максимальное время — 30 минут.")

    return result


def norm_to_seconds(value: Any) -> float:
    text = str(value).strip().replace(",", ".")

    if ":" in text:
        parts = text.split(":")
        if len(parts) != 2:
            raise ValueError(f"Некорректный норматив: {value}")

        minutes = float(parts[0])
        seconds = float(parts[1])

        if seconds >= 60:
            raise ValueError(f"Некорректный норматив: {value}")

        return minutes * 60 + seconds

    return float(text)


# ---------------------------------------------------------------------------
# ОПРЕДЕЛЕНИЕ РАЗРЯДА И СЛЕДУЮЩЕЙ ЦЕЛИ
# ---------------------------------------------------------------------------

def get_rank_result(
    user_time: float,
    ranks: dict[str, Any],
) -> tuple[str | None, str | None, float | None]:

    # Порядок от высшего разряда к низшему.
    rank_order = ["МСМК", "МС", "КМС", "I", "II", "III"]

    rank_times = {
        rank: norm_to_seconds(norm_time)
        for rank, norm_time in ranks.items()
        if rank in rank_order
    }

    best_rank = None
    next_rank = None
    time_to_next = None

    # Определяем самый высокий выполненный разряд.
    for index, rank in enumerate(rank_order):

        if rank not in rank_times:
            continue

        if user_time <= rank_times[rank]:

            best_rank = rank

            # Берём только ближайший следующий разряд.
            # Например:
            # III -> II
            # II -> I
            # I -> КМС
            # КМС -> МС
            # МС -> МСМК
            for candidate in reversed(rank_order[:index]):

                if candidate in rank_times:
                    next_rank = candidate

                    time_to_next = max(
                        0.0,
                        user_time - rank_times[candidate],
                    )

                    break

            break

    # Если пользователь пока не выполнил ни одного разряда,
    # ближайшая цель — III разряд.
    if best_rank is None:

        for candidate in reversed(rank_order):

            if candidate in rank_times:
                next_rank = candidate

                time_to_next = max(
                    0.0,
                    user_time - rank_times[candidate],
                )

                break

    return best_rank, next_rank, time_to_next


def choose_funny_phrase(
    best_rank: str | None,
    time_to_next: float | None,
) -> str:

    if best_rank in ("МСМК", "МС", "КМС"):
        category = "high_rank"
    elif best_rank in ("I", "II", "III"):
        category = "low_rank"
    elif time_to_next is not None:
        category = "improvement"
    else:
        category = "no_rank"

    return random.choice(FUNNY_PHRASES[category])


def make_result_keyboard(share_text: str) -> InlineKeyboardMarkup:
    encoded_text = urllib.parse.quote(share_text, safe="")
    encoded_title = urllib.parse.quote("Мой результат в бассейне", safe="")

    vk_url = (
        "https://vk.com/share.php?"
        f"url={urllib.parse.quote(BOT_PUBLIC_URL, safe='')}"
        f"&title={encoded_title}"
        f"&comment={encoded_text}"
    )

    ok_url = (
        "https://connect.ok.ru/offer?"
        f"url={urllib.parse.quote(BOT_PUBLIC_URL, safe='')}"
        f"&title={encoded_title}"
        f"&description={encoded_text}"
    )

    whatsapp_url = f"https://api.whatsapp.com/send?text={encoded_text}"

    builder = InlineKeyboardBuilder()

    builder.row(
        InlineKeyboardButton(text="🔄 Ещё раз", callback_data="start_over"),
        InlineKeyboardButton(
            text="💬 Telegram",
            switch_inline_query=share_text[:MAX_SHARE_TEXT_LENGTH],
        ),
    )

    builder.row(
        InlineKeyboardButton(text="📘 ВК", url=vk_url),
        InlineKeyboardButton(text="🟧 OK", url=ok_url),
    )

    builder.row(
        InlineKeyboardButton(text="💬 WhatsApp", url=whatsapp_url),
    )

    return builder.as_markup()


async def show_time_input_error(
    message: Message,
    user_id: int,
    error: str,
):
    data = user_data.get(user_id)

    if data is None:
        await message.answer("Сессия завершилась. Отправьте /start.")
        return

    data["timestamp"] = time.monotonic()
    screen_message_id = data.get("screen_message_id")
    screen_text = time_entry_screen(data, error)

    if screen_message_id is not None:
        try:
            await bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=screen_message_id,
                text=screen_text,
                parse_mode=ParseMode.HTML,
            )
            return
        except Exception as exc:
            logger.warning("Не удалось обновить экран ввода: %s", exc)

    screen = await message.answer(screen_text, parse_mode=ParseMode.HTML)
    data["screen_message_id"] = screen.message_id


async def check_subscription(user_id: int) -> bool:
    now = time.monotonic()
    cached = subscription_cache.get(user_id)

    if cached and now - cached[0] < CACHE_TTL:
        return cached[1]

    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)

        subscribed = member.status in {
            "member",
            "administrator",
            "creator",
        }

        if member.status == "restricted":
            subscribed = bool(getattr(member, "is_member", False))

        subscription_cache[user_id] = (now, subscribed)
        return subscribed

    except Exception:
        logger.exception(
            "Ошибка проверки подписки: user_id=%s, channel=%s",
            user_id,
            CHANNEL_ID,
        )
        return False


def clear_old_calculations(user_id: int, now: float):
    requests = user_calc_requests[user_id]

    while requests and now - requests[0] >= DAY_INTERVAL:
        requests.popleft()


# ---------------------------------------------------------------------------
# MIDDLEWARE: ПОДПИСКА
# ---------------------------------------------------------------------------

class SubscriptionCheckMiddleware(BaseMiddleware):

    async def __call__(self, handler, event, data):

        user_id = None

        if isinstance(event, types.Message) and event.from_user:
            user_id = event.from_user.id

            # Администратор может открыть статистику,
            # даже если не подписан на канал.
            command_text = (event.text or "").split(maxsplit=1)[0]
            command_text = command_text.split("@", 1)[0].lower()

            if user_id in ADMIN_IDS and command_text == "/stats":
                return await handler(event, data)

        elif isinstance(event, types.CallbackQuery) and event.from_user:

            if event.data == "check_sub":
                return await handler(event, data)

            user_id = event.from_user.id

        if user_id is None:
            return await handler(event, data)

        if not await check_subscription(user_id):

            keyboard = make_subscription_keyboard()

            if isinstance(event, types.Message):
                await event.answer(
                    "❌ <b>Вы не подписаны на канал!</b>\n\n"
                    "Чтобы пользоваться ботом, подпишитесь на канал "
                    "«Плавание 24/7», затем нажмите «Проверить подписку».",
                    reply_markup=keyboard,
                )

            elif isinstance(event, types.CallbackQuery):

                await event.answer(
                    "❌ Подписка не найдена.",
                    show_alert=True,
                )

                if isinstance(event.message, Message):
                    await event.message.answer(
                        "Чтобы пользоваться ботом, подпишитесь на канал "
                        "«Плавание 24/7», затем нажмите «Проверить подписку».",
                        reply_markup=keyboard,
                    )

            return

        return await handler(event, data)


# ---------------------------------------------------------------------------
# MIDDLEWARE: ЛИМИТЫ РАСЧЁТОВ
# ---------------------------------------------------------------------------

class CalculationRateLimitMiddleware(BaseMiddleware):

    async def __call__(self, handler, event, data):

        if (
            isinstance(event, types.Message)
            and event.from_user
            and user_data.get(event.from_user.id, {}).get("state")
            == "waiting_for_time"
        ):

            user_id = event.from_user.id
            now = time.monotonic()

            clear_old_calculations(user_id, now)
            requests = user_calc_requests[user_id]

            minute_count = sum(
                1 for request_time in requests
                if now - request_time < MINUTE_INTERVAL
            )

            if minute_count >= MAX_CALC_PER_MINUTE:
                await event.answer(
                    "⏳ Слишком много попыток расчёта. Подождите минуту."
                )
                return

            if len(requests) >= MAX_CALC_PER_DAY:
                await event.answer(
                    "❌ Дневной лимит исчерпан: 20 расчётов в день. "
                    "Попробуйте завтра."
                )
                return

            requests.append(now)

        return await handler(event, data)


dp.message.middleware(SubscriptionCheckMiddleware())
dp.callback_query.middleware(SubscriptionCheckMiddleware())
dp.message.middleware(CalculationRateLimitMiddleware())


# ---------------------------------------------------------------------------
# ОБРАБОТЧИК ОШИБОК
# ---------------------------------------------------------------------------

@dp.errors()
async def log_update_error(event: types.ErrorEvent):

    error = event.exception

    logger.error(
        "Ошибка обработки update %s: %s",
        event.update.update_id,
        error,
        exc_info=(type(error), error, error.__traceback__),
    )

    message = event.update.message

    if message and message.from_user:
        try:
            await message.answer(
                "Не удалось обработать сообщение. "
                "Попробуйте ещё раз или отправьте /start."
            )
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке")


# ---------------------------------------------------------------------------
# АДМИНИСТРАТИВНАЯ СТАТИСТИКА
# ---------------------------------------------------------------------------

@dp.message(Command("stats"))
async def admin_stats(message: Message):

    if not message.from_user or message.from_user.id not in ADMIN_IDS:
        await message.answer("⛔ У вас нет доступа к этой команде.")
        return

    try:
        stats = get_admin_statistics()
        report = format_admin_statistics(stats)

        await message.answer(report)

        logger.info(
            "Администратор %s запросил статистику",
            message.from_user.id,
        )

    except Exception:
        logger.exception("Ошибка формирования статистики")

        await message.answer(
            "❌ Не удалось получить статистику. "
            "Подробности записаны в журнал."
        )


# ---------------------------------------------------------------------------
# /START
# ---------------------------------------------------------------------------

@dp.message(Command("start"))
async def start(message: Message):

    if message.from_user is None:
        return

    user_id = message.from_user.id

    try:
        record_user_activity(user_id)
    except Exception:
        logger.exception("Не удалось записать пользователя в базу")

    user_data[user_id] = {
        "timestamp": time.monotonic(),
        "messages_to_delete": [],
    }

    screen = await message.answer(
        wizard_screen(
            1,
            "Бассейн",
            "Выберите размер бассейна.",
        ),
        reply_markup=make_pool_keyboard(),
    )

    user_data[user_id]["screen_message_id"] = screen.message_id

    logger.info("Пользователь %s запустил бота", user_id)


# ---------------------------------------------------------------------------
# ПРОВЕРКА ПОДПИСКИ
# ---------------------------------------------------------------------------

@dp.callback_query(F.data == "check_sub")
async def check_sub(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer(
            "Не удалось определить пользователя или сообщение.",
            show_alert=True,
        )
        return

    user_id = callback.from_user.id

    subscription_cache.pop(user_id, None)
    subscribed = await check_subscription(user_id)

    await callback.answer()

    if subscribed:

        try:
            record_user_activity(user_id)
        except Exception:
            logger.exception("Не удалось записать активность пользователя")

        user_data[user_id] = {
            "timestamp": time.monotonic(),
            "screen_message_id": callback.message.message_id,
            "messages_to_delete": [],
        }

        await callback.message.edit_text(
            wizard_screen(
                1,
                "Бассейн",
                "✅ Подписка подтверждена.",
                "Выберите размер бассейна.",
            ),
            reply_markup=make_pool_keyboard(),
        )

    else:
        await callback.message.edit_text(
            "<b>❌ Подписка пока не найдена</b>\n\n"
            "Подпишитесь на канал и нажмите «Проверить подписку».",
            reply_markup=make_subscription_keyboard(),
        )


# ---------------------------------------------------------------------------
# ВЫБОР БАССЕЙНА
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("pool_"))
async def select_pool(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    pool = callback.data.split("_", 1)[1]

    user_data.setdefault(user_id, {})

    user_data[user_id].update({
        "pool": pool,
        "timestamp": time.monotonic(),
    })

    await callback.message.edit_text(
        wizard_screen(
            2,
            "Пол",
            f"Бассейн: {pool}",
            "Выберите пол.",
        ),
        reply_markup=make_gender_keyboard(),
    )


# ---------------------------------------------------------------------------
# ГЛАВНОЕ МЕНЮ И ВОЗВРАТЫ
# ---------------------------------------------------------------------------

async def show_main_menu(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id

    user_data[user_id] = {
        "timestamp": time.monotonic(),
        "screen_message_id": callback.message.message_id,
        "messages_to_delete": [],
    }

    await callback.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=make_pool_keyboard(),
    )


@dp.callback_query(F.data == "main_menu")
async def main_menu(callback: types.CallbackQuery):
    await show_main_menu(callback)


@dp.callback_query(F.data == "back_to_start")
async def back_to_start(callback: types.CallbackQuery):
    await show_main_menu(callback)


@dp.callback_query(F.data == "back_to_pool")
async def back_to_pool(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    data = user_data.setdefault(user_id, {})

    data.pop("gender", None)
    data.pop("style", None)
    data.pop("distance", None)
    data.pop("state", None)

    data["timestamp"] = time.monotonic()

    await callback.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=make_pool_keyboard(),
    )


@dp.callback_query(F.data == "back_to_gender")
async def back_to_gender(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    data = user_data.setdefault(user_id, {})

    data.pop("style", None)
    data.pop("distance", None)
    data.pop("state", None)

    data["timestamp"] = time.monotonic()

    pool = data.get("pool", "")

    if not pool:
        await show_main_menu(callback)
        return

    await callback.message.edit_text(
        wizard_screen(
            2,
            "Пол",
            f"Бассейн: {pool}",
            "Выберите пол.",
        ),
        reply_markup=make_gender_keyboard(),
    )


# ---------------------------------------------------------------------------
# ВЫБОР ПОЛА
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("gender_"))
async def select_gender(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    gender = callback.data.split("_", 1)[1]

    data = user_data.get(user_id)

    if not data or not data.get("pool"):
        await callback.message.answer(
            "❌ Сессия завершилась. Отправьте /start."
        )
        return

    pool = data["pool"]

    styles = list(norms.get(pool, {}).get(gender, {}).keys())

    if not styles:
        await callback.message.answer(
            "Для выбранного бассейна и пола нет нормативов. "
            "Проверьте norms.json."
        )
        return

    data.update({
        "gender": gender,
        "timestamp": time.monotonic(),
    })

    await callback.message.edit_text(
        wizard_screen(
            3,
            "Стиль",
            f"Бассейн: {pool}",
            f"Пол: {gender}",
            "Выберите стиль плавания.",
        ),
        reply_markup=make_style_keyboard(styles),
    )


# ---------------------------------------------------------------------------
# ВЫБОР СТИЛЯ
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("style_"))
async def select_style(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    style = callback.data.split("_", 1)[1]

    data = user_data.get(user_id)

    if not data or not data.get("pool") or not data.get("gender"):
        await callback.message.answer(
            "❌ Сессия завершилась. Отправьте /start."
        )
        return

    pool = data["pool"]
    gender = data["gender"]

    distances = list(
        norms.get(pool, {}).get(gender, {}).get(style, {}).keys()
    )

    if not distances:
        await callback.message.answer(
            "Для выбранного стиля нет доступных дистанций. "
            "Проверьте norms.json."
        )
        return

    data.update({
        "style": style,
        "timestamp": time.monotonic(),
    })

    await callback.message.edit_text(
        wizard_screen(
            4,
            "Дистанция",
            f"Бассейн: {pool}",
            f"Пол: {gender}",
            f"Стиль: {style}",
            "Выберите дистанцию.",
        ),
        reply_markup=make_distance_keyboard(distances),
    )


# ---------------------------------------------------------------------------
# ВЫБОР ДИСТАНЦИИ
# ---------------------------------------------------------------------------

@dp.callback_query(F.data.startswith("distance_"))
async def select_distance(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    distance = callback.data.split("_", 1)[1]

    data = user_data.get(user_id)

    if not data or not all(
        data.get(key) for key in ("pool", "gender", "style")
    ):
        await callback.message.answer(
            "❌ Сессия завершилась. Отправьте /start."
        )
        return

    try:
        session_id = start_calculation_session(user_id)
    except Exception:
        logger.exception("Не удалось создать сессию расчёта")
        session_id = None

    data.update({
        "distance": distance,
        "state": "waiting_for_time",
        "timestamp": time.monotonic(),
        "screen_message_id": callback.message.message_id,
        "messages_to_delete": [],
        "session_id": session_id,
    })

    await callback.message.edit_text(time_entry_screen(data))


# ---------------------------------------------------------------------------
# ВВОД ВРЕМЕНИ И РАСЧЁТ
# ---------------------------------------------------------------------------

@dp.message(
    lambda message: (
        message.from_user is not None
        and user_data.get(message.from_user.id, {}).get("state")
        == "waiting_for_time"
    )
)
async def handle_time_input(message: Message):

    if message.from_user is None:
        return

    user_id = message.from_user.id
    data = user_data.get(user_id)

    if not data:
        await message.answer("Сессия завершилась. Отправьте /start.")
        return

    if not message.text:
        await show_time_input_error(
            message,
            user_id,
            "Отправьте время обычным текстовым сообщением.",
        )
        return

    data.setdefault("messages_to_delete", []).append(message.message_id)

    try:
        time_str = message.text.strip()
        user_time = parse_user_time(time_str)

        pool = data["pool"]
        gender = data["gender"]
        style = data["style"]
        distance = data["distance"]

        ranks = (
            norms.get(pool, {})
            .get(gender, {})
            .get(style, {})
            .get(distance)
        )

        if not isinstance(ranks, dict) or not ranks:
            raise ValueError(
                "Не найдены нормативы для выбранных параметров. "
                "Проверьте файл norms.json."
            )

        best_rank, next_rank, time_to_next = get_rank_result(
            user_time,
            ranks,
        )

        divider = "━" * 20

        result = (
            "<b>🏁 ВАШ РЕЗУЛЬТАТ</b>\n"
            f"{divider}\n\n"
            f"🏊 Бассейн: {html.escape(pool)}\n"
            f"👤 Пол: {html.escape(gender)}\n"
            f"{STYLE_EMOJIS.get(style, '🏊')} "
            f"Стиль: {html.escape(style)}\n"
            f"📏 Дистанция: {html.escape(distance)}\n"
            f"⏱ Время: <b>{html.escape(time_str)}</b>\n"
        )

        if best_rank:

            rank_ordinals = {
                "I": " (первый)",
                "II": " (второй)",
                "III": " (третий)",
            }

            result += (
                f"\n{divider}\n"
                "🌟 ДОСТИГНУТЫЙ РАЗРЯД\n"
                f"<b>{html.escape(best_rank)}</b>"
                f"{rank_ordinals.get(best_rank, '')}\n"
                f"{divider}\n"
            )

            if (
                next_rank
                and time_to_next is not None
                and time_to_next > 0
            ):
                result += (
                    "\n🎯 <b>СЛЕДУЮЩАЯ ЦЕЛЬ</b>\n"
                    f"До разряда <b>{html.escape(next_rank)}</b> "
                    "нужно улучшить время на "
                    f"<b>{time_to_next:.2f} сек.</b>\n"
                )

        else:

            result += "\n😔 <b>Пока без разряда</b>\n"

            if next_rank is not None and time_to_next is not None:
                result += (
                    "\n🎯 <b>БЛИЖАЙШАЯ ЦЕЛЬ</b>\n"
                    f"До разряда <b>{html.escape(next_rank)}</b> "
                    "нужно улучшить время на "
                    f"<b>{time_to_next:.2f} сек.</b>\n"
                )

        phrase = choose_funny_phrase(best_rank, time_to_next)
        result += f"\n<i>{html.escape(phrase)}</i>\n\n"

        result += (
            f'<a href="{CHANNEL_MAX_URL}">📰 Новости «Без воды» в МАХ</a>\n'
            f'<a href="{CHANNEL_URL}">📣 Канал «Плавание 24/7»</a>'
        )

        share_text = (
            f"Мой результат в бассейне {pool}: "
            f"{distance}, {style}, время {time_str}. "
            f"Разряд: {best_rank or 'нет'}. "
            "Проверь свой результат в @NormPlavbot! 🏊"
        )

        keyboard = make_result_keyboard(share_text)
        screen_message_id = data.get("screen_message_id")

        result_message = None

        if screen_message_id:
            try:
                result_message = await bot.edit_message_text(
                    chat_id=message.chat.id,
                    message_id=screen_message_id,
                    text=result,
                    reply_markup=keyboard,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except Exception as exc:
                logger.warning(
                    "Не удалось обновить экран результата: %s",
                    exc,
                )

        if result_message is None:
            result_message = await message.answer(
                result,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )

        # Сохраняем успешный расчёт в SQLite.
        # Ошибка записи статистики не должна мешать выдаче результата.
        try:
            save_calculation(
                user_id=user_id,
                pool=pool,
                gender=gender,
                style=style,
                distance=distance,
                result_time=user_time,
                rank=best_rank,
            )

            complete_calculation_session(data.get("session_id"))

        except Exception:
            logger.exception(
                "Не удалось сохранить статистику расчёта пользователя %s",
                user_id,
            )

        data.setdefault("messages_to_delete", []).append(
            result_message.message_id
        )

        data["timestamp"] = time.monotonic()
        data.pop("state", None)

        logger.info(
            "Расчёт выполнен: user=%s, pool=%s, gender=%s, "
            "style=%s, distance=%s, time=%s, rank=%s",
            user_id,
            pool,
            gender,
            style,
            distance,
            time_str,
            best_rank,
        )

    except (ValueError, KeyError) as exc:
        await show_time_input_error(message, user_id, str(exc))

    except Exception:
        logger.exception("Ошибка расчёта для пользователя %s", user_id)

        await message.answer(
            "❌ Не удалось выполнить расчёт. "
            "Проверьте norms.json или попробуйте ещё раз."
        )


# ---------------------------------------------------------------------------
# ПОВТОРНЫЙ РАСЧЁТ
# ---------------------------------------------------------------------------

@dp.callback_query(F.data == "start_over")
async def start_over(callback: types.CallbackQuery):

    if not callback.from_user or not isinstance(callback.message, Message):
        await callback.answer("Сообщение недоступно.", show_alert=True)
        return

    await callback.answer()

    user_id = callback.from_user.id
    chat_id = callback.message.chat.id
    screen_message_id = callback.message.message_id

    old_data = user_data.get(user_id, {})

    for message_id in old_data.get("messages_to_delete", []):

        if message_id == screen_message_id:
            continue

        try:
            await bot.delete_message(
                chat_id=chat_id,
                message_id=message_id,
            )
        except Exception as exc:
            logger.debug(
                "Не удалось удалить сообщение %s: %s",
                message_id,
                exc,
            )

    user_data[user_id] = {
        "timestamp": time.monotonic(),
        "screen_message_id": screen_message_id,
        "messages_to_delete": [],
    }

    await callback.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=make_pool_keyboard(),
    )


# ---------------------------------------------------------------------------
# НЕОЖИДАННЫЕ СООБЩЕНИЯ
# ---------------------------------------------------------------------------

@dp.message(F.text)
async def handle_unexpected_text(message: Message):
    await message.answer(
        "Чтобы начать расчёт или перезапустить его, отправьте /start."
    )


@dp.message()
async def handle_unexpected_message(message: Message):
    await message.answer(
        "Я понимаю текстовые сообщения. "
        "Чтобы начать расчёт, отправьте /start."
    )


# ---------------------------------------------------------------------------
# ФОНОВАЯ ОЧИСТКА
# ---------------------------------------------------------------------------

async def cleanup_subscription_cache():

    while True:
        await asyncio.sleep(60)
        now = time.monotonic()

        expired = [
            user_id
            for user_id, (cached_at, _) in subscription_cache.items()
            if now - cached_at >= CACHE_TTL
        ]

        for user_id in expired:
            subscription_cache.pop(user_id, None)


async def cleanup_user_data():

    while True:
        await asyncio.sleep(60)
        now = time.monotonic()

        expired = [
            user_id
            for user_id, data in list(user_data.items())
            if now - data.get("timestamp", now) > USER_DATA_TTL
        ]

        for user_id in expired:
            user_data.pop(user_id, None)


async def cleanup_rate_limits():

    while True:
        await asyncio.sleep(300)
        now = time.monotonic()

        for user_id in list(user_calc_requests.keys()):
            clear_old_calculations(user_id, now)

            if not user_calc_requests[user_id]:
                user_calc_requests.pop(user_id, None)


background_tasks: list[asyncio.Task] = []


async def on_startup():

    logger.info("NormPlavbot запускается.")

    # Создаём базу до начала обработки сообщений.
    init_database()

    background_tasks.extend([
        asyncio.create_task(cleanup_subscription_cache()),
        asyncio.create_task(cleanup_user_data()),
        asyncio.create_task(cleanup_rate_limits()),
    ])


async def on_shutdown():

    logger.info("Остановка фоновых задач.")

    for task in background_tasks:
        task.cancel()

    if background_tasks:
        await asyncio.gather(
            *background_tasks,
            return_exceptions=True,
        )


dp.startup.register(on_startup)
dp.shutdown.register(on_shutdown)


# ---------------------------------------------------------------------------
# ЗАПУСК POLLING С УДАЛЕНИЕМ WEBHOOK
# ---------------------------------------------------------------------------

async def run_polling():

    logger.info("Режим запуска: polling.")

    webhook_info = await bot.get_webhook_info()

    if webhook_info.url:

        logger.warning(
            "Обнаружен установленный webhook (%s). "
            "Удаляем перед запуском polling.",
            webhook_info.url,
        )

        await bot.delete_webhook(drop_pending_updates=False)

        logger.info("Webhook успешно удалён.")

    else:
        logger.info("Установленный webhook не обнаружен.")

    logger.info("Запускаем polling...")

    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types(),
    )


async def main():

    logger.info("Запуск NormPlavbot...")
    logger.info(
        "Режим: polling (webhook перед запуском будет удалён при наличии)."
    )

    await run_polling()


if __name__ == "__main__":

    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        logger.info("Бот остановлен вручную.")
