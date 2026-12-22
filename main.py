from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram import BaseMiddleware
from typing import Any, Awaitable, Callable, Dict
from aiohttp import web
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
import json
import logging
import asyncio
import random
import os
import html
import re
import urllib.parse
import time
from collections import defaultdict


# --- Константы ---
TOKEN: str = os.getenv("BOT_TOKEN", "")
CHANNEL_ID: str = "@vodaisport"
STYLE_EMOJIS = {
    "Вольный стиль": "🐇",
    "На спине": "🐪",
    "Брасс": "🐸",
    "Баттерфляй": "🦋",
    "Комплексное плавание": "🦦",
}

# --- Кэш для проверки подписки ---
subscription_cache = {}
CACHE_TTL = 300  # 5 минут

# --- Глобальные переменные для ограничения запросов ТОЛЬКО на расчет ---
user_calc_requests = defaultdict(list)  # Будем хранить метки времени расчетов
MAX_CALC_PER_MINUTE = 5  # 5 расчетов в минуту
MAX_CALC_PER_DAY = 20    # 20 расчетов в день
MINUTE_INTERVAL = 60
DAY_INTERVAL = 86400

# --- Middleware для проверки лимитов ТОЛЬКО на расчет результата ---
class CalculationRateLimitMiddleware(BaseMiddleware):
    def cleanup_old_requests(self, user_id: int, current_time: float):
        """Удаляет старые метки времени расчетов."""
        if user_id in user_calc_requests:
            user_calc_requests[user_id] = [
                req_time for req_time in user_calc_requests[user_id]
                if current_time - req_time < DAY_INTERVAL  # Держим все за день для подсчета
            ]

    def get_requests_in_interval(self, user_id: int, interval: int) -> int:
        """Возвращает количество расчетов за указанный интервал (в секундах)."""
        current_time = time.time()
        if user_id in user_calc_requests:
            return len([
                req_time for req_time in user_calc_requests[user_id]
                if current_time - req_time < interval
            ])
        return 0

    async def __call__(
        self,
        handler: Callable[[types.TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: types.TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        # Применяем лимит ТОЛЬКО к сообщениям в состоянии ожидания времени
        if isinstance(event, types.Message) and event.from_user:
            user_id = event.from_user.id
            # Проверяем, находится ли пользователь в состоянии ввода времени
            user_state = user_data.get(user_id, {}).get("state")
            if user_state == "waiting_for_time":
                current_time = time.time()
                self.cleanup_old_requests(user_id, current_time)
                # Проверяем минутный лимит
                if self.get_requests_in_interval(user_id, MINUTE_INTERVAL) >= MAX_CALC_PER_MINUTE:
                    await event.answer("⏳ Слишком много расчетов! Подождите минуту.")
                    return
                # Проверяем дневной лимит
                if self.get_requests_in_interval(user_id, DAY_INTERVAL) >= MAX_CALC_PER_DAY:
                    await event.answer("❌ Дневной лимит расчетов исчерпан (20/день). Попробуйте завтра!")
                    return
                # Если лимиты не превышены, фиксируем время расчета
                user_calc_requests[user_id].append(current_time)
        # Продолжаем обработку события
        return await handler(event, data)

# --- Инициализация ---
bot: Bot = Bot(token=TOKEN)
storage: MemoryStorage = MemoryStorage()
dp: Dispatcher = Dispatcher(storage=storage)

# --- Настройка логирования ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

# --- Нормативы (загрузка из файла) ---
with open('norms.json', 'r', encoding='utf-8') as f:
    norms: dict = json.load(f)
# --- Юмористические фразы ---
funny_phrases: dict = {
    "no_rank": [
        "Не тонешь — уже чемпион!",
        "Твой дядя — легенда. Ты — следующий уровень. 🍹",
        "Фелпс тоже сперва плескался. Ты — его наследник. 🐠",
        "Душ — твой первый бассейн. 200₽ за спасение от паники. 🚿",
        "Селфи — потом. Плавание — сейчас. Или утонешь в телеграмм 😎",
        "Дельфины были новичками. Ты — их гениальный преемник. 🐬",
        "Вдохни. Не глотай. Пока не научишься — ты водный фильтр. 🤿",
        "Через неделю ныряешь за монеткой. А не за телефоном. 💰",
        "Боишься воды? Надень жилет. Или просто поверь: ты — не утюг. 🦸‍♂️",
        "Каждый говорил «помогите». Ты — только начал. Слава ждёт. 🙋‍♂️",
    ],
    "low_rank": [
        "Быстрее туристов? Ты уже легенда бассейна. Отпуск — твой. 🏊‍♂️",
        "Аквалангист выходного дня? Нет — ты АКВА-БОСС. 🌊",
        "Угроза для Rubber Ducky? Да. Он больше не спит спокойно. 🤽‍♂️",
        "Ты не плаваешь — ты плывёшь. Утка завидует. 😎",
        "Попал в клуб воды и веселья? Поздравляю. Ты теперь не человек — ты элемент. 🎉",
        "Твои друзья теперь зовут тебя 'Гуру Воды'. Смирись. 🙌",
        "Водная дисциплина — это когда ты не тонешь. Книги — на полку. 🏊‍♀️",
        "Добавь 'пловец' в профиль. И пусть все думают, что ты из спецназа. 🏆",
        "До круга — было. До приключений — теперь твоя цель. Вперёд! 🌀",
        "Дельфин в действии? Нет — ты в действии.🏊‍♂️",
    ],
    "high_rank": [
        "Легенда? Нет. НЛО уже снимает тикток про тебя. 👽",
        "Быстрее лодок? Обложка ждёт. 🛥️",
        "Пора тренировать чемпионов? Они будут плакать. 🏅",
        "Вода вскипает? Пожарные уже вызваны. 🔥🌊",
        "Давай, оформляй подкаст: 'Как я обогнал гравитацию'. 🎤",
        "Обгоняешь тень? Ты — не человек. Выходи на ринг. 🕶️",
        "Правила?  Ты сам — новый ГОСТ по плаванию.📜",
        "Плыть сквозь туман? Молекулы трясутся от уважения. 🌫️",
        "Рыбы мечтают? Они уже создали статую из водорослей. 🐟🙏",
        "Ты теперь религия плавания. Принеси жертву… и купальник. 🏆",
    ],
    "improvement": [
        "Фелпс — только начал. Ты — уже легенда в стадии зарождения. 🚿",
        "Это не ошибка — это трек-лист для славы. 🏋️‍♂️",
        "Каждая секунда важна! Может, пора поменять стиль? 🤔",
        "Чуть-чуть не хватило! Это просто  мотивация для рекордов! 🚀",
        "Ты уже дышишь водой. Она — боится тебя. 🌬️😎",
        "Еще немного  — и вы плавате как рыба, а не как картошка! 🐟",
        "Каждая тренировка приближает к победе! Даже если это всего лишь секунда! 🏅",
        "Не переживайте! Даже великие пловцы начинали с маленьких шагов! 🏊‍♀️",
        "Разница в несколько секунд? Это то, что нужно для завоевания мира! 🎯",
        "До результата совсем чуть-чуть! 🏁",
    ]
}

# --- Хранилище данных пользователей ---
user_data: dict = {}

# --- Функция для экранирования MarkdownV2 ---
def escape_markdown(text: str) -> str:
    """
    Экранирует специальные символы MarkdownV2 для безопасного отображения.
    """
    if not isinstance(text, str):
        return str(text)
    return re.sub(r'([_*\[\]()~`>#+\-=|{}.!\\])', r'\\\1', text)


def wizard_screen(step: int, title: str, *details: str) -> str:
    """Единый визуальный шаблон пошагового выбора."""
    progress = "●" * step + "○" * (5 - step)
    body = "\n".join(html.escape(str(detail)) for detail in details)
    return (
        "<b>🏊 РАСЧЁТ РАЗРЯДА</b>\n"
        f"<code>{progress}</code>  <b>{step}/5 · {html.escape(title)}</b>\n\n"
        f"{body}"
    )


def time_entry_screen(data: dict, error: str | None = None) -> str:
    """Собирает экран ввода времени и повторного ввода после ошибки."""
    details = [
        f"Бассейн: {data.get('pool', '')}",
        f"Пол: {data.get('gender', '')}",
        f"Стиль: {data.get('style', '')}",
        f"Дистанция: {data.get('distance', '')}",
    ]
    if error:
        details.append(f"⚠️ {error}")
    details.append("Введите время в формате мин:сек или секунд, например 1:45.32 или 50.23.")
    return wizard_screen(5, "Ваше время", *details)


async def show_time_input_error(message: Message, user_id: int, error: str) -> None:
    """Показывает ошибку на текущем шаге, не сбрасывая ввод расчёта."""
    data = user_data[user_id]
    data["timestamp"] = asyncio.get_event_loop().time()
    screen_message_id = data.get("screen_message_id")
    screen_text = time_entry_screen(data, error)

    if screen_message_id is not None:
        try:
            await bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=screen_message_id,
                text=screen_text,
                parse_mode="HTML",
            )
            return
        except Exception as exc:
            logging.warning("Не удалось показать ошибку на текущем экране: %s", exc)

    screen = await message.answer(screen_text, parse_mode="HTML")
    data["screen_message_id"] = screen.message_id


# --- Middleware для проверки подписки ---
class SubscriptionCheckMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[types.TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: types.TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user_id: int | None = None

        if isinstance(event, types.Message) and event.from_user:
            user_id = event.from_user.id
        elif isinstance(event, types.CallbackQuery) and event.from_user:
            # Разрешаем кнопку "Проверить подписку" без проверки
            if event.data == "check_sub":
                return await handler(event, data)
            user_id = event.from_user.id

        if user_id and not await check_subscription(user_id):
            keyboard: InlineKeyboardMarkup = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="✅ Подписаться", url=f"https://t.me/{CHANNEL_ID.lstrip('@')}")],
                    [InlineKeyboardButton(text="🔄 Проверить подписку", callback_data="check_sub")]
                ]
            )
            if isinstance(event, types.Message):
                await event.answer(
                    "❌ *Вы не подписаны на канал!*\n"
                    "Чтобы пользоваться ботом, подпишитесь на наш канал.",
                    reply_markup=keyboard,
                    parse_mode="Markdown"
                )
            elif isinstance(event, types.CallbackQuery):
                await event.answer("❌ Вы не подписаны на канал!", show_alert=True)
                if event.message:
                    await event.message.answer(
                        "❌ *Вы не подписаны на канал!*\n"
                        "Чтобы пользоваться ботом, подпишитесь на наш канал.",
                        reply_markup=keyboard,
                        parse_mode="Markdown"
                    )
            return  # Прерываем обработку

        # Продолжаем обработку события
        return await handler(event, data)

# Регистрация middleware для подписки
dp.message.middleware(SubscriptionCheckMiddleware())
dp.callback_query.middleware(SubscriptionCheckMiddleware())
# Регистрация middleware для ограничения ТОЛЬКО расчетов
dp.message.middleware(CalculationRateLimitMiddleware())


@dp.errors()
async def log_update_error(event: types.ErrorEvent) -> None:
    """Логирует traceback ошибки и сообщает пользователю, что обработка не удалась."""
    error = event.exception
    logging.error(
        "Ошибка обработки Telegram update %s: %s",
        event.update.update_id,
        error,
        exc_info=(type(error), error, error.__traceback__),
    )
    message = event.update.message
    if message is not None and message.from_user is not None:
        try:
            await message.answer(
                "Не удалось обработать сообщение. Попробуйте ещё раз или отправьте /start."
            )
        except Exception:
            logging.exception("Не удалось отправить пользователю сообщение об ошибке")

# --- Функция для проверки подписки с кэшированием ---
async def check_subscription(user_id: int) -> bool:
    """
    Проверяет подписку пользователя на канал с кэшированием результата.

    Args:
        user_id (int): Идентификатор пользователя Telegram.

    Returns:
        bool: True, если пользователь подписан, иначе False.
    """
    # Проверка кэша
    if user_id in subscription_cache:
        cached_time, result = subscription_cache[user_id]
        if time.time() - cached_time < CACHE_TTL:
            # logging.info(f"Кэш подписки для пользователя {user_id} использован.") # Опционально для отладки
            return result

    # Если кэша нет или он устарел, делаем запрос к API
    try:
        chat_member = await bot.get_chat_member(CHANNEL_ID, user_id)
        result = chat_member.status in ["member", "administrator", "creator"]
        # Сохраняем результат в кэш
        subscription_cache[user_id] = (time.time(), result)
        # logging.info(f"Проверка подписки для пользователя {user_id} выполнена и закэширована. Результат: {result}") # Опционально для отладки
        return result
    except Exception as e:
        logging.error(f"Ошибка при проверке подписки для пользователя {user_id}: {e}")
        # В случае ошибки API возвращаем False, но не кэшируем ошибку
        return False

# --- Фоновая задача для очистки кэша подписки ---
async def cleanup_subscription_cache():
    """
    Фоновая задача, которая каждые 60 секунд удаляет устаревшие записи из кэша подписки.
    """
    while True:
        await asyncio.sleep(60)  # Проверять каждую минуту
        try:
            now = time.time()
            to_delete = []
            for user_id, (cached_time, _) in subscription_cache.items():
                if now - cached_time >= CACHE_TTL:
                    to_delete.append(user_id)
            for uid in to_delete:
                try:
                    del subscription_cache[uid]
                    logging.info(f"Очищены данные кэша подписки для пользователя {uid} из-за истечения TTL ({CACHE_TTL} сек)")
                except Exception as e:
                    logging.error(f"Не удалось очистить кэш подписки для пользователя {uid}: {e}")
        except Exception as e:
            logging.error(f"Неожиданная ошибка в цикле cleanup_subscription_cache: {e}")

# --- Обработчик команды /start ---
@dp.message(Command("start"))
async def start(message: types.Message):
    if message.from_user is None:
        logging.warning("Message from_user is None in start")
        return
    user_id: int = message.from_user.id
    subscribed: bool = await check_subscription(user_id)
    if not subscribed:
        keyboard: InlineKeyboardMarkup = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подписаться", url=f"https://t.me/{CHANNEL_ID.lstrip('@')}")],
                [InlineKeyboardButton(text="🔄 Проверить подписку", callback_data="check_sub")]
            ]
        )
        await message.answer(
            "❌ *Вы не подписаны на канал!*\n"
            "Чтобы пользоваться ботом, подпишитесь на наш канал.",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        return
    # Инициализируем пользователя
    if user_id not in user_data:
        user_data[user_id] = {}
        logging.info(f"Новый пользователь зарегистрирован: {user_id}")
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    screen = await message.answer(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )
    user_data[user_id]["screen_message_id"] = screen.message_id

# --- Обработчик проверки подписки ---
@dp.callback_query(F.data == "check_sub")
async def check_sub(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in check_sub")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in check_sub")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    subscribed: bool = await check_subscription(user_id)
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    if subscribed:
        user_data[user_id] = {
            "screen_message_id": callback_query.message.message_id,
            "timestamp": asyncio.get_event_loop().time(),
        }
        await callback_query.message.edit_text(
            wizard_screen(1, "Бассейн", "✅ Подписка подтверждена.", "Выберите размер бассейна."),
            reply_markup=keyboard_builder.as_markup(),
            parse_mode="HTML"
        )
    else:
        keyboard: InlineKeyboardMarkup = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подписаться", url=f"https://t.me/{CHANNEL_ID.lstrip('@')}")],
                [InlineKeyboardButton(text="🔄 Проверить подписку", callback_data="check_sub")]
            ]
        )
        await callback_query.message.edit_text(
            "<b>❌ Подписка пока не найдена</b>\n\n"
            "Подпишитесь на канал и нажмите «Проверить подписку».",
            reply_markup=keyboard,
            parse_mode="HTML"
        )

# --- Обработчик выбора размера бассейна ---
@dp.callback_query(F.data.startswith("pool_"))
async def select_pool(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in select_pool")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in select_pool")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    if callback_query.data is None:
        logging.warning("Callback query data is None in select_pool")
        await callback_query.answer("Ошибка: данные не найдены.", show_alert=True)
        return
    await callback_query.answer()
    pool: str = callback_query.data.split("_", 1)[1]
    user_id: int = callback_query.from_user.id
    if user_id not in user_data:
        user_data[user_id] = {}
    user_data[user_id]["pool"] = pool
    user_data[user_id]["timestamp"] = asyncio.get_event_loop().time()  # Установим метку времени
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="👨 Мужчины", callback_data="gender_Мужчины"),
        InlineKeyboardButton(text="👩 Женщины", callback_data="gender_Женщины")
    )
    keyboard_builder.row(
        InlineKeyboardButton(text="🏠 Главное меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_start")
    )
    await callback_query.message.edit_text(
        wizard_screen(2, "Пол", f"Бассейн: {pool}", "Выберите пол."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик кнопки "Главное меню" ---
@dp.callback_query(F.data == "main_menu")
async def back_to_main_menu(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in back_to_main_menu")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in back_to_main_menu")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    user_data[user_id] = {
        "screen_message_id": callback_query.message.message_id,
        "timestamp": asyncio.get_event_loop().time(),
    }
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    await callback_query.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик кнопки "Назад" к началу ---
@dp.callback_query(F.data == "back_to_start")
async def back_to_start(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in back_to_start")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in back_to_start")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    user_data[user_id] = {
        "screen_message_id": callback_query.message.message_id,
        "timestamp": asyncio.get_event_loop().time(),
    }
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    await callback_query.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик кнопки "Назад" к выбору бассейна ---
@dp.callback_query(F.data == "back_to_pool")
async def back_to_pool(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in back_to_pool")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in back_to_pool")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    # Удаляем только выбранный пол, чтобы вернуться к выбору пула
    if user_id in user_data and "gender" in user_data[user_id]:
        del user_data[user_id]["gender"]
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    await callback_query.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик кнопки "Назад" к выбору пола ---
@dp.callback_query(F.data == "back_to_gender")
async def back_to_gender(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in back_to_gender")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in back_to_gender")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    # Удаляем только выбранный стиль, чтобы вернуться к выбору пола
    if user_id in user_data and "style" in user_data[user_id]:
        del user_data[user_id]["style"]
    pool = user_data[user_id].get("pool", "?")
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="👨 Мужчины", callback_data="gender_Мужчины"),
        InlineKeyboardButton(text="👩 Женщины", callback_data="gender_Женщины")
    )
    keyboard_builder.row(
        InlineKeyboardButton(text="🏠 Главное меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_pool")
    )
    await callback_query.message.edit_text(
        wizard_screen(2, "Пол", f"Бассейн: {pool}", "Выберите пол."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик кнопки "Ещё раз" ---
@dp.callback_query(F.data == "start_over")
async def start_over(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in start_over")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in start_over")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    if callback_query.message.chat is None:
        logging.warning("Callback query message chat is None in start_over")
        await callback_query.answer("Ошибка: чат не определен.", show_alert=True)
        return
    await callback_query.answer()
    user_id: int = callback_query.from_user.id
    screen_message_id = callback_query.message.message_id
    logging.info(f"Пользователь {user_id} нажал кнопку 'Ещё раз'")
    # Удаляем пользовательские вводы, но сохраняем текущий экран результата.
    if user_id in user_data and "messages_to_delete" in user_data[user_id]:
        for msg_id in user_data[user_id]["messages_to_delete"]:
            if msg_id == screen_message_id:
                continue
            try:
                await bot.delete_message(chat_id=callback_query.message.chat.id, message_id=msg_id)
            except Exception as e:
                logging.error(f"Не удалось удалить сообщение {msg_id}: {e}")
        user_data[user_id]["messages_to_delete"] = []
    user_data[user_id] = {
        "screen_message_id": screen_message_id,
        "timestamp": asyncio.get_event_loop().time(),
    }
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    keyboard_builder.row(
        InlineKeyboardButton(text="Бассейн 📏25м", callback_data="pool_25 м"),
        InlineKeyboardButton(text="Бассейн 📏50м", callback_data="pool_50 м")
    )
    await callback_query.message.edit_text(
        wizard_screen(1, "Бассейн", "Выберите размер бассейна."),
        reply_markup=keyboard_builder.as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик выбора пола ---
@dp.callback_query(F.data.startswith("gender_"))
async def select_gender(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in select_gender")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in select_gender")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    if callback_query.data is None:
        logging.warning("Callback query data is None in select_gender")
        await callback_query.answer("Ошибка: данные не найдены.", show_alert=True)
        return
    await callback_query.answer()
    gender: str = callback_query.data.split("_", 1)[1]
    user_id: int = callback_query.from_user.id
    if user_id not in user_data:
        await callback_query.message.answer("❌ Произошла ошибка. Пожалуйста, начните заново.")
        return
    user_data[user_id]["gender"] = gender
    user_data[user_id]["timestamp"] = asyncio.get_event_loop().time()
    pool: str = user_data[user_id].get("pool", "")
    if not pool:
        await callback_query.message.answer("❌ Произошла ошибка. Пожалуйста, начните заново.")
        return
    styles: list = list(norms.get(pool, {}).get(gender, {}).keys())
    if not styles:
        await callback_query.message.answer("❌ Для выбранного пола и размера бассейна нет доступных стилей плавания. Пожалуйста, начните заново.")
        return
    keyboard_builder = InlineKeyboardBuilder()
    for style in styles:
        emoji = STYLE_EMOJIS.get(style, "")
        keyboard_builder.add(InlineKeyboardButton(text=f"{emoji} {escape_markdown(style)}", callback_data=f"style_{style}"))
    keyboard_builder.row(
        InlineKeyboardButton(text="🏠 В меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_pool")
    )
    await callback_query.message.edit_text(
        wizard_screen(
            3,
            "Стиль",
            f"Бассейн: {pool}",
            f"Пол: {gender}",
            "Выберите стиль плавания.",
        ),
        reply_markup=keyboard_builder.adjust(2).as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик выбора стиля плавания ---
@dp.callback_query(F.data.startswith("style_"))
async def select_style(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in select_style")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in select_style")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    if callback_query.data is None:
        logging.warning("Callback query data is None in select_style")
        await callback_query.answer("Ошибка: данные не найдены.", show_alert=True)
        return
    await callback_query.answer()
    style: str = callback_query.data.split("_", 1)[1]
    user_id: int = callback_query.from_user.id
    if user_id not in user_data:
        await callback_query.message.answer("❌ Произошла ошибка. Пожалуйста, начните заново.")
        return
    user_data[user_id]["style"] = style
    user_data[user_id]["timestamp"] = asyncio.get_event_loop().time()
    pool: str = user_data[user_id].get("pool", "")
    gender: str = user_data[user_id].get("gender", "")
    if not all([pool, gender]):
        await callback_query.message.answer("❌ Произошла ошибка. Пожалуйста, начните заново.")
        return
    distances: list = list(norms.get(pool, {}).get(gender, {}).get(style, {}).keys())
    if not distances:
        await callback_query.message.answer("❌ Для выбранного стиль плавания нет доступных дистанций. Пожалуйста, начните заново.")
        return
    keyboard_builder: InlineKeyboardBuilder = InlineKeyboardBuilder()
    for distance in distances:
        keyboard_builder.add(InlineKeyboardButton(text=escape_markdown(distance), callback_data=f"distance_{distance}"))
    keyboard_builder.row(
        InlineKeyboardButton(text="🏠 В меню", callback_data="main_menu"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="back_to_gender")
    )
    await callback_query.message.edit_text(
        wizard_screen(
            4,
            "Дистанция",
            f"Бассейн: {pool}",
            f"Пол: {gender}",
            f"Стиль: {style}",
            "Выберите дистанцию.",
        ),
        reply_markup=keyboard_builder.adjust(2).as_markup(),
        parse_mode="HTML"
    )

# --- Обработчик выбора дистанции ---
@dp.callback_query(F.data.startswith("distance_"))
async def select_distance(callback_query: types.CallbackQuery):
    # Явная проверка на None и тип сообщения
    if callback_query.message is None or not isinstance(callback_query.message, types.Message):
        logging.warning("Callback query message is None or inaccessible in select_distance")
        await callback_query.answer("Ошибка: сообщение не найдено.", show_alert=True)
        return
    if callback_query.from_user is None:
        logging.warning("Callback query from_user is None in select_distance")
        await callback_query.answer("Ошибка: пользователь не определен.", show_alert=True)
        return
    if callback_query.data is None:
        logging.warning("Callback query data is None in select_distance")
        await callback_query.answer("Ошибка: данные не найдены.", show_alert=True)
        return
    await callback_query.answer()
    distance: str = callback_query.data.split("_", 1)[1]
    user_id: int = callback_query.from_user.id
    if user_id not in user_data:
        await callback_query.message.answer("❌ Произошла ошибка. Пожалуйста, начните заново.")
        return
    user_data[user_id]["distance"] = distance
    user_data[user_id]["timestamp"] = asyncio.get_event_loop().time()
    user_data[user_id]["screen_message_id"] = callback_query.message.message_id
    await callback_query.message.edit_text(
        time_entry_screen(user_data[user_id]),
        parse_mode="HTML",
    )
    if "messages_to_delete" not in user_data[user_id]:
        user_data[user_id]["messages_to_delete"] = []
    # Убедимся, что state установлен
    user_data[user_id]["state"] = "waiting_for_time"

# --- Обработчик ввода времени (с проверкой длины и регулярным выражением) ---
@dp.message(lambda message: user_data.get(message.from_user.id if message.from_user else None, {}).get("state") == "waiting_for_time")
async def handle_time_input(message: Message):
    # Явная проверка на None
    if message.from_user is None:
        logging.warning("Message from_user is None in handle_time_input")
        await message.answer("❌ Ошибка: пользователь не определен.")
        return
    if message.text is None:
        logging.warning("Message text is None in handle_time_input")
        user_id = message.from_user.id
        if user_id in user_data:
            await show_time_input_error(message, user_id, "Отправьте время текстом.")
        return
    user_id: int = message.from_user.id
    # Проверяем, существует ли пользователь в user_data
    if user_id not in user_data:
        await message.answer("❌ Произошла ошибка. Пожалуйста, начните заново с /start")
        return

    # --- Инициализация переменных в самом начале функции ---
    pool = ""
    gender = ""
    style = ""
    distance = ""
    time_str = ""
    user_time = 0.0
    ranks = {}
    rank_times = {}
    rank_order = []
    best_rank = None
    next_rank = None
    time_to_next = None
    result_card = ""
    phrase = ""
    channel_url = ""
    share_text_raw = ""
    share_text_encoded = ""
    vk_share_url = ""
    ok_share_url = ""
    wa_share_url = ""
    keyboard_builder = None
    result_msg = None
    # --- Конец инициализации ---

    try:
        # Сохраняем ID сообщения с временем
        if "messages_to_delete" not in user_data[user_id]:
            user_data[user_id]["messages_to_delete"] = []
        user_data[user_id]["messages_to_delete"].append(message.message_id)
        time_str = message.text.strip()
        # --- Проверка длины вводимых данных (максимум 10 символов) ---
        if len(time_str) > 10:
            await show_time_input_error(
                message,
                user_id,
                "Слишком длинный ввод. Максимум 10 символов.",
            )
            return
        # --- СТРОГАЯ ВАЛИДАЦИЯ С ПОМОЩЬЮ РЕГУЛЯРНОГО ВЫРАЖЕНИЯ ---
        # Регулярное выражение для проверки форматов:
        # ^ - начало строки
        # (\d{1,2}:)? - необязательная группа минут (1 или 2 цифры и двоеточие)
        # \d{1,3} - обязательные секунды (от 1 до 3 цифр)
        # (?:\.\d{1,2})? - необязательная группа сотых (точка и 1-2 цифры)
        # $ - конец строки
        # Также допускает просто секунды с сотыми (например, 50.23)
        time_pattern = re.compile(r'^(\d{1,2}:)?\d{1,3}(?:\.\d{1,2})?$')
        if not time_pattern.match(time_str):
            await show_time_input_error(
                message,
                user_id,
                "Неверный формат времени.",
            )
            return
        # --- Проверка на пустую строку ---
        if not time_str:  # Эта проверка теперь избыточна из-за регулярного выражения, но оставим для безопасности
            raise ValueError("Пустой ввод")
        # --- Проверка на отрицательное значение ---
        # Регулярное выражение не пропускает знак минуса, поэтому эта проверка также избыточна,
        # но оставим для дополнительной безопасности.
        if time_str.startswith('-'):
            await show_time_input_error(
                message,
                user_id,
                "Время не может быть отрицательным.",
            )
            return
        # --- Преобразование времени в секунды ---
        try:
            if ":" in time_str:
                parts = time_str.split(":", 1)
                # Проверяем, что обе части существуют и не пустые
                if not parts[0] or not parts[1]:
                    raise ValueError("Некорректный формат")
                minutes = int(parts[0])
                # Проверяем, что секунды могут быть преобразованы
                seconds_float = float(parts[1])
                # Проверяем, что секунды не >= 60
                if seconds_float >= 60:
                    raise ValueError("Секунды должны быть меньше 60")
                user_time = minutes * 60 + seconds_float
            else:
                user_time = float(time_str)
        except ValueError as exc:
            await show_time_input_error(message, user_id, str(exc))
            return
        # --- Проверка на слишком большое время (более 30 минут = 1800 сек) ---
        if user_time > 1800:
            await show_time_input_error(
                message,
                user_id,
                "Слишком большое время. Максимум — 30 минут.",
            )
            return

        # --- (Остальная логика обработки и отправки результата) ---
        # Получаем параметры
        pool = user_data[user_id]["pool"]
        gender = user_data[user_id]["gender"]
        style = user_data[user_id]["style"]
        distance = user_data[user_id]["distance"]
        # Конвертируем нормативы в секунды
        ranks = norms[pool][gender][style][distance]
        rank_times = {}
        for rank, norm_time in ranks.items():
            if ":" in norm_time:
                mins, secs = map(float, norm_time.split(":"))
                rank_times[rank] = mins * 60 + secs
            else:
                rank_times[rank] = float(norm_time)
        # Логика определения разряда (корректная!)
        rank_order = ["МСМК", "МС", "КМС", "I", "II", "III"]
        best_rank = None
        next_rank = None
        time_to_next = None
        for idx, rank in enumerate(rank_order):
            if rank not in rank_times:
                continue
            if user_time <= rank_times[rank]:
                best_rank = rank
                if idx > 0:
                    next_rank = rank_order[idx - 1]
                    time_to_next = max(0.0, user_time - rank_times[next_rank])
                break
        if best_rank is None:
            # Ищем ЛЮБОЙ следующий доступный разряд, начиная с самого низкого
            for potential_next_rank in reversed(rank_order):  # Идем от III к МСМК
                if potential_next_rank in rank_times:
                    next_rank = potential_next_rank
                    time_to_next = max(0.0, user_time - rank_times[potential_next_rank])
                    break
        # Формируем результат
        result_divider = "━" * 20
        result_card = (
            "<b>🏁 ВАШ РЕЗУЛЬТАТ</b>\n"
            f"{result_divider}\n\n"
            f"🏊 Бассейн: {html.escape(pool)}\n"
            f"👤 Пол: {html.escape(gender)}\n"
            f"{STYLE_EMOJIS.get(style, '')} Стиль: {html.escape(style)}\n"
            f"📏 Дистанция: {html.escape(distance)}\n"
            f"⏱ Время: <b>{html.escape(time_str)}</b>\n"
        )
        if best_rank:
            centered_rank = "\u2003" * 5 + best_rank
            rank_line = f"<b>{html.escape(centered_rank)}</b>"
            rank_ordinals = {"I": "первый", "II": "второй", "III": "третий"}
            if best_rank in rank_ordinals:
                rank_line += f" ({rank_ordinals[best_rank]})"
            result_card += (
                f"\n{result_divider}\n"
                "🌟 ДОСТИГНУТЫЙ РАЗРЯД\n"
                f"{rank_line}\n"
                f"{result_divider}\n"
            )
            if time_to_next is not None and next_rank:
                # time_to_next может быть отрицательной, если пользователь лучше следующего ранга — исправим
                try:
                    time_to_next_float = float(time_to_next)
                except Exception:
                    time_to_next_float = 0.0
                if time_to_next_float > 0:
                    result_card += (
                        "\n🎯 <b>СЛЕДУЮЩАЯ ЦЕЛЬ</b>\n"
                        f"До разряда <b>{html.escape(next_rank)}</b> "
                        f"нужно улучшить время на <b>{time_to_next_float:.2f} сек.</b>\n"
                    )
        else:
            result_card += "\n😔 <b>Пока без разряда</b>\n"
            if time_to_next is not None and next_rank:
                result_card += (
                    "\n🎯 <b>БЛИЖАЙШАЯ ЦЕЛЬ</b>\n"
                    f"До разряда <b>{html.escape(next_rank)}</b> "
                    f"нужно улучшить время на <b>{time_to_next:.2f} сек.</b>\n"
                )
        # Юмористическая фраза
        if best_rank in ("МСМК", "МС", "КМС"):
            phrase = random.choice(funny_phrases['high_rank'])
        elif best_rank in ("I", "II", "III"):
            phrase = random.choice(funny_phrases['low_rank'])
        elif time_to_next is not None:
            phrase = random.choice(funny_phrases['improvement'])
        else:
            phrase = random.choice(funny_phrases['no_rank'])
        result_card += f"\n<i>{html.escape(phrase)}</i>\n\n"
        # Ссылки
        channel_url = "https://t.me/vodaisport"
        max_url = "https://max.ru/join/QyycjO9whu5tjBVawCdfjoiW988UKPF7swudmSOPq-I"
        result_card += (
            f'📰 <a href="{max_url}">Новости &quot;Без воды&quot; в МАХ</a>\n'
            f'📣 <a href="{channel_url}">Подпишись на канал «Плавание 24/7»</a>'
        )
        # --- КНОПКИ ДЛЯ СОЦСЕТЕЙ С ЭМОДЗИ ---
        # Подготовим текст для шаринга
        share_text_raw = f"Мой результат в бассейне {pool}: {distance} {style}, время {time_str}. Разряд: {best_rank or 'нет'} 🏊‍♂️ Проверь свой результат в @NormPlavbot!"
        share_text_encoded = urllib.parse.quote(share_text_raw)
        # Клавиатура
        keyboard_builder = InlineKeyboardBuilder()
        keyboard_builder.add(InlineKeyboardButton(text="🔄 Ещё раз", callback_data="start_over"))
        # Кнопка "Поделиться в Telegram"
        keyboard_builder.add(
            InlineKeyboardButton(
                text="💬 ТГ",
                switch_inline_query=share_text_raw
            )
        )
        # Кнопка "Поделиться в ВКонтакте" - ИСПРАВЛЕНА для мобильных
        vk_share_url = f"https://vk.com/share.php?url=https://t.me/NormPlavbot&title={share_text_encoded}"
        keyboard_builder.add(InlineKeyboardButton(text="📘 ВК", url=vk_share_url))
        # Кнопка "Поделиться в Одноклассниках" - ИСПРАВЛЕНА
        # Используем стандартный виджет публикации с текстом и ссылкой
        ok_share_url = f"https://connect.ok.ru/offer?url=https://t.me/NormPlavbot&title=Мой результат в бассейне&description={share_text_encoded}"
        keyboard_builder.add(InlineKeyboardButton(text="🟧 OK", url=ok_share_url))
        # Кнопка "Поделиться в WhatsApp"
        wa_share_url = f"https://api.whatsapp.com/send?text={share_text_encoded}"
        keyboard_builder.add(InlineKeyboardButton(text="💬 WhatsApp", url=wa_share_url))
        # --- КОНЕЦ КНОПОК СОЦСЕТЕЙ ---
        # Отправляем результат с обновлённой клавиатурой
        reply_markup = keyboard_builder.adjust(2, 2, 1).as_markup()
        screen_message_id = user_data[user_id].get("screen_message_id")
        if screen_message_id is not None:
            try:
                result_msg = await bot.edit_message_text(
                    chat_id=message.chat.id,
                    message_id=screen_message_id,
                    text=result_card,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
            except Exception as error:
                logging.warning("Не удалось обновить экран результата, отправляю новое сообщение: %s", error)
                result_msg = await message.answer(
                    result_card,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                )
        else:
            result_msg = await message.answer(
                result_card,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        # Сохраняем ID результата для возможного удаления
        user_data[user_id]["messages_to_delete"].append(result_msg.message_id)
        # Обновляем timestamp для TTL
        user_data[user_id]["timestamp"] = asyncio.get_event_loop().time()

    # --- Обработка исключений ---
    except ValueError as ve:  # Обработка специфичных ошибок валидации
        await message.answer(f"❌ Неверный формат времени: {ve}. Используйте формат `мин:сек.сот` или `сек.сот` (например, 1:23.45 или 45.67)")
        # Сбрасываем состояние после ошибки
        if "state" in user_data[user_id]:
            del user_data[user_id]["state"]
    except KeyError as e:
        logging.error(f"KeyError в handle_time_input: {e}")
        await message.answer("❌ Произошла ошибка (KeyError). Пожалуйста, начните заново с /start")
        # Сбрасываем состояние после ошибки
        if "state" in user_data[user_id]:
            del user_data[user_id]["state"]
    except Exception as e:
        logging.error(f"Ошибка при обработке времени: {e}")
        await message.answer("❌ Произошла ошибка. Попробуйте снова.")
        # Сбрасываем состояние после ошибки
        if "state" in user_data[user_id]:
            del user_data[user_id]["state"]

# Ответ для обычных текстовых сообщений, не подходящих под текущий шаг.
@dp.message(F.text)
async def handle_unexpected_text(message: Message) -> None:
    await message.answer("Чтобы начать или перезапустить расчёт, отправьте /start.")

# --- Фоновая задача для очистки user_data по TTL (10 минут) ---
async def cleanup_user_data():
    """
    Фоновая задача, которая каждые 60 секунд удаляет записи user_data старше 10 минут.
    """
    while True:
        await asyncio.sleep(60)  # Проверять каждую минуту
        try:
            now = asyncio.get_event_loop().time()
            to_delete = []
            for user_id, data in list(user_data.items()):
                # Проверяем, есть ли timestamp и если он старше 10 минут (600 сек)
                if "timestamp" in data and (now - data["timestamp"]) > 600:
                    to_delete.append(user_id)
            for uid in to_delete:
                try:
                    del user_data[uid]
                    logging.info(f"Очищены данные пользователя {uid} из-за истечения TTL (10 мин)")
                except Exception as e:
                    logging.error(f"Не удалось очистить данные пользователя {uid}: {e}")
                    # Продолжаем работу с другими пользователями
        except Exception as e:
            logging.error(f"Неожиданная ошибка в цикле cleanup_user_data: {e}")

# --- Запуск ---
WEBHOOK_PATH = "/webhook"

def get_production_domain() -> str:
    """Возвращает домен продакшна или пустую строку если dev."""
    # При деплое Replit продакшна есть REPLIT_APP_DOMAIN
    domain = os.getenv("REPLIT_APP_DOMAIN", "").strip()
    if domain:
        return domain
    # Старый fallback на REPLIT_DOMAINS
    domains = os.getenv("REPLIT_DOMAINS", "")
    for d in domains.split(","):
        d = d.strip()
        if d.endswith(".replit.app"):
            return d
    return ""

async def run_webhook_server() -> None:
    """Запуск бота в режиме webhook (production)."""
    logging.info("Запуск в режиме webhook...")
    domain = get_production_domain()
    if not domain:
        raise RuntimeError("Не найден production-домен для webhook")
    webhook_url = f"https://{domain}/webhook"

    # Сначала поднимаем HTTP endpoint, затем регистрируем его в Telegram.
    # Иначе Telegram может отправить update до того, как порт начнёт слушать,
    # и получить 404 на старте приложения.
    app = web.Application()
    app.router.add_get("/", lambda req: web.Response(text="Bot OK"))
    SimpleRequestHandler(dispatcher=dp, bot=bot).register(app, path="/webhook")
    setup_application(app, dp, bot=bot)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=5000, reuse_port=True)
    await site.start()
    logging.info("Webhook-сервер слушает порт 5000")

    asyncio.create_task(cleanup_user_data())
    asyncio.create_task(cleanup_subscription_cache())
    try:
        await bot.set_webhook(
            webhook_url,
            allowed_updates=dp.resolve_used_update_types(),
        )
        logging.info("Webhook установлен: %s", webhook_url)
    except Exception:
        logging.exception("Не удалось установить Telegram webhook")
        await runner.cleanup()
        raise

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()

async def run_dev_polling() -> None:
    """Dev-режим: получаем обновления Telegram напрямую через polling."""
    webhook_info = await bot.get_webhook_info()
        if webhook_info.url:
        logging.info(
            "Обнаружен чужой вебхук (%s) — удаляю и включаю polling.",
            webhook_info.url,
        )
        await bot.delete_webhook(drop_pending_updates=False)

        while True:
            await asyncio.sleep(3600)

    logging.info("Режим DEV: запускаем polling...")
    asyncio.create_task(cleanup_user_data())
    asyncio.create_task(cleanup_subscription_cache())
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.info("Запуск бота...")
    prod_domain = get_production_domain()
    if prod_domain:
        # Продакшн — webhook режим
        logging.info("Режим: PRODUCTION (webhook)")
        asyncio.run(run_webhook_server())
    else:
        # Dev — Telegram доставляет обновления напрямую через polling
        logging.info("Режим: DEV (polling)")
        asyncio.run(run_dev_polling()) 
