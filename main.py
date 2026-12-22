
"""
NormPlavbot — Telegram-бот для расчёта плавательных разрядов.

Требования:
    pip install -U aiogram aiohttp

Рядом с этим файлом должен находиться norms.json.

Переменные окружения:
    BOT_TOKEN          — токен Telegram-бота (обязательно)
    CHANNEL_ID         — канал для проверки подписки, по умолчанию @vodaisport
    NORMS_FILE         — путь к norms.json (необязательно)
    Запуск всегда выполняется через polling. Перед запуском polling
    установленный webhook удаляется без сброса ожидающих обновлений.

Запуск:
    python bot.py
"""

import asyncio
import html
import json
import logging
import os
import random
import re
import time
import urllib.parse
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from aiohttp import web
from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage


# ---------------------------------------------------------------------------
# НАСТРОЙКИ
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent

TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@vodaisport").strip()

WEBHOOK_BASE_URL = os.getenv("WEBHOOK_BASE_URL", "").strip().rstrip("/")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/telegram/webhook").strip()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
WEB_SERVER_HOST = os.getenv("WEB_SERVER_HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8080"))

CHANNEL_URL = f"https://t.me/{CHANNEL_ID.lstrip('@')}"
MAX_SHARE_TEXT_LENGTH = 2000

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
        "Не задан BOT_TOKEN. Укажите токен бота в переменной окружения BOT_TOKEN."
    )

if not CHANNEL_ID:
    raise RuntimeError("Переменная CHANNEL_ID не должна быть пустой.")


# ---------------------------------------------------------------------------
# ЗАГРУЗКА НОРМАТИВОВ
# ---------------------------------------------------------------------------

norms_file_setting = os.getenv("NORMS_FILE", "norms.json")
norms_path = Path(norms_file_setting)

if not norms_path.is_absolute():
    norms_path = BASE_DIR / norms_path

if not norms_path.is_file():
    raise FileNotFoundError(
        f"Не найден файл нормативов: {norms_path}. "
        "Положите norms.json рядом с bot.py или задайте NORMS_FILE."
    )

try:
    with norms_path.open("r", encoding="utf-8") as file:
        norms: dict[str, Any] = json.load(file)
except json.JSONDecodeError as exc:
    raise RuntimeError(
        f"Файл {norms_path} содержит некорректный JSON: {exc}"
    ) from exc

if not isinstance(norms, dict) or not norms:
    raise RuntimeError("Файл norms.json пуст или имеет неверную структуру.")


# ---------------------------------------------------------------------------
# ДАННЫЕ В ПАМЯТИ
# ---------------------------------------------------------------------------

bot = Bot(
    token=TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher(storage=MemoryStorage())

# ВНИМАНИЕ: эти хранилища находятся в оперативной памяти.
# После перезапуска процесса они очищаются.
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
    """Единый экран пошагового расчёта."""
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
    """
    Поддерживаем форматы:
        1:45.32
        1:45
        50.23
        50
    """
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
    """Преобразует норматив из JSON в секунды."""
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


def get_rank_result(
    user_time: float,
    ranks: dict[str, Any],
) -> tuple[str | None, str | None, float | None]:
    """
    Возвращает:
        достигнутый разряд,
        следующий разряд,
        сколько секунд нужно улучшить.
    """
    rank_order = ["МСМК", "МС", "КМС", "I", "II", "III"]

    rank_times: dict[str, float] = {}
    for rank, norm_time in ranks.items():
        rank_times[rank] = norm_to_seconds(norm_time)

    best_rank = None
    next_rank = None
    time_to_next = None

    for index, rank in enumerate(rank_order):
        if rank not in rank_times:
            continue

        if user_time <= rank_times[rank]:
            best_rank = rank

            if index > 0:
                for candidate in rank_order[:index]:
                    if candidate in rank_times:
                        next_rank = candidate
                        time_to_next = max(
                            0.0,
                            user_time - rank_times[candidate],
                        )
                        break
            break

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
        f"https://vk.com/share.php?"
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

    whatsapp_url = (
        f"https://api.whatsapp.com/send?text={encoded_text}"
    )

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
) -> None:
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

    screen = await message.answer(
        screen_text,
        parse_mode=ParseMode.HTML,
    )
    data["screen_message_id"] = screen.message_id


async def check_subscription(user_id: int) -> bool:
    """Проверка подписки с кэшированием на пять минут."""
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

        # Ограниченный пользователь считается подписанным,
        # если Telegram сообщает, что он состоит в канале.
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
        # Ошибку API не кэшируем: следующая попытка сможет повториться.
        return False


def clear_old_calculations(user_id: int, now: float) -> None:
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
                if isinstance(event.message, types.Message):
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
                    "⏳ Слишком много попыток расчёта. "
                    "Подождите минуту."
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
async def log_update_error(event: types.ErrorEvent) -> None:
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
# /START
# ---------------------------------------------------------------------------

@dp.message(Command("start"))
async def start(message: Message):
    if message.from_user is None:
        return

    user_id = message.from_user.id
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
        await callback.answer("Не удалось определить пользователя или сообщение.", show_alert=True)
        return

    user_id = callback.from_user.id

    # Принудительно обновляем кэш при нажатии кнопки проверки.
    subscription_cache.pop(user_id, None)
    subscribed = await check_subscription(user_id)

    await callback.answer()

    if subscribed:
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
        await callback.message.answer("❌ Сессия завершилась. Отправьте /start.")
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
        await callback.message.answer("❌ Сессия завершилась. Отправьте /start.")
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
        await callback.message.answer("❌ Сессия завершилась. Отправьте /start.")
        return

    data.update({
        "distance": distance,
        "state": "waiting_for_time",
        "timestamp": time.monotonic(),
        "screen_message_id": callback.message.message_id,
        "messages_to_delete": [],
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

            if next_rank and time_to_next is not None and time_to_next > 0:
                result += (
                    "\n🎯 <b>СЛЕДУЮЩАЯ ЦЕЛЬ</b>\n"
                    f"До разряда <b>{html.escape(next_rank)}</b> "
                    f"нужно улучшить время на "
                    f"<b>{time_to_next:.2f} сек.</b>\n"
                )
        else:
            result += "\n😔 <b>Пока без разряда</b>\n"

            if next_rank is not None and time_to_next is not None:
                result += (
                    "\n🎯 <b>БЛИЖАЙШАЯ ЦЕЛЬ</b>\n"
                    f"До разряда <b>{html.escape(next_rank)}</b> "
                    f"нужно улучшить время на "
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
            logger.debug("Не удалось удалить сообщение %s: %s", message_id, exc)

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
# НЕОЖИДАННЫЕ ТЕКСТОВЫЕ СООБЩЕНИЯ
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
# ФОНОВАЯ ОЧИСТКА КЭША И ДАННЫХ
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
        await asyncio.gather(*background_tasks, return_exceptions=True)

    await bot.session.close()


dp.startup.register(on_startup)
dp.shutdown.register(on_shutdown)


# ---------------------------------------------------------------------------
# ЗАПУСК: POLLING С ПРЕДВАРИТЕЛЬНЫМ УДАЛЕНИЕМ WEBHOOK
# ---------------------------------------------------------------------------

async def run_polling():
    logger.info("Режим запуска: polling.")

    # Telegram не позволяет одновременно получать обновления через webhook
    # и polling. Проверяем наличие webhook и удаляем его, если он установлен.
    webhook_info = await bot.get_webhook_info()
    if webhook_info.url:
        logger.warning(
            "Обнаружен установленный webhook (%s). Удаляем перед запуском polling.",
            webhook_info.url,
        )
        # False сохраняет ожидающие обновления и не удаляет очередь updates.
        await bot.delete_webhook(drop_pending_updates=False)
        logger.info("Webhook успешно удалён.")
    else:
        logger.info("Установленный webhook не обнаружен.")

    logger.info("Запускаем polling...")
    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types(),
    )


async def run_webhook():
    webhook_url = f"{WEBHOOK_BASE_URL}{WEBHOOK_PATH}"

    logger.info("Режим запуска: webhook.")
    logger.info("Webhook URL: %s", webhook_url)

    await bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET or None,
        allowed_updates=dp.resolve_used_update_types(),
    )

    app = web.Application()

    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=WEBHOOK_SECRET or None,
    ).register(app, path=WEBHOOK_PATH)

    setup_application(app, dp, bot=bot)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(
        runner,
        host=WEB_SERVER_HOST,
        port=PORT,
    )
    await site.start()

    logger.info(
        "Webhook-сервер запущен: %s:%s%s",
        WEB_SERVER_HOST,
        PORT,
        WEBHOOK_PATH,
    )

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


async def main():
    logger.info("Запуск NormPlavbot...")
    logger.info("Режим: polling (webhook перед запуском будет удалён при наличии).")
    await run_polling()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен вручную.")
