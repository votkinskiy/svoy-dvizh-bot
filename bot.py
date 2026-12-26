import asyncio
import html
import logging
import os
import random
import sys
import time
from typing import Any, Awaitable, Callable, Dict, Optional
from urllib.parse import quote

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    MenuButtonWebApp,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
    TelegramObject,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db
import webapp_server

# ================== НАСТРОЙКИ ИЗ ПЕРЕМЕННЫХ ОКРУЖЕНИЯ (BOTHOST.RU) ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
_admin_env = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = {int(x.strip()) for x in _admin_env.split(",") if x.strip().isdigit()}

# Монетизация: Telegram Stars (XTR) и рубли (СБП)
VIP_PRICE_STARS = int(os.getenv("VIP_PRICE_STARS", "100"))
VIP_PRICE_RUB = int(os.getenv("VIP_PRICE_RUB", "199"))

DAYPASS_PRICE_STARS = int(os.getenv("DAYPASS_PRICE_STARS", "25"))
DAYPASS_PRICE_RUB = int(os.getenv("DAYPASS_PRICE_RUB", "49"))

BOOST_PRICE_STARS = int(os.getenv("BOOST_PRICE_STARS", "35"))
BOOST_PRICE_RUB = int(os.getenv("BOOST_PRICE_RUB", "69"))

MEGA_PRICE_STARS = int(os.getenv("MEGA_PRICE_STARS", "50"))
MEGA_PRICE_RUB = int(os.getenv("MEGA_PRICE_RUB", "99"))

SUPER_PRICE_STARS = int(os.getenv("SUPER_PRICE_STARS", "20"))
SUPER_PRICE_RUB = int(os.getenv("SUPER_PRICE_RUB", "39"))

PAY_DETAILS = os.getenv(
    "PAY_DETAILS",
    "СБП: +7 (999) 000-00-00 (укажите реквизиты в ENV PAY_DETAILS)",
)

# Лимиты и таймеры
FREE_DAILY_RESPONSES = 7
FREE_MAX_EVENTS = 2
VIP_MAX_EVENTS = 5
REFS_PER_BOOST = 2
AUTO_DELETE_TTL = 86400      # 24 часа для автоудаления переписок и уведомлений
AUTO_REFRESH_INTERVAL = 60   # Автообновление главных меню раз в 60 секунд

# Антиспам (в секундах)
MSG_COOLDOWN = 1.0
CALLBACK_COOLDOWN = 0.55

# Кнопки нижнего меню
BTN_MENU = "🏠 Главное меню"
BTN_FEED = "🔥 Лента"
BTN_CREATE = "➕ Создать движ"
BTN_ROULETTE = "🎲 Случайный движ"
BOTTOM_BUTTONS = {BTN_MENU, BTN_FEED, BTN_CREATE, BTN_ROULETTE}

CATEGORIES = [
    ("💘 Знакомства (поиск пары)", "dating"),
    ("🍺 Попить пивка", "beer"),
    ("🎬 Кино (последний ряд 👀)", "cinema"),
    ("🚗 Покататься под музон", "car"),
    ("💨 Подымить кальян", "hookah"),
    ("☕ Кофе и посплетничать", "coffee"),
    ("🍕 Ночной дожор", "food"),
    ("🎮 Потащить катку", "game"),
    ("🚶 Просто пошататься", "walk"),
]
CATEGORY_MAP = {code: label for label, code in CATEGORIES}

TIME_SLOTS = [
    ("⚡ Прямо сейчас (6 ч)", "now", 6),
    ("🌙 Сегодня вечером (12 ч)", "evening", 12),
    ("📅 Завтра (24 ч)", "tomorrow", 24),
]
TIME_MAP = {code: (label, hours) for label, code, hours in TIME_SLOTS}

FORMATS = [
    ("👤 1 на 1", "1on1"),
    ("👥 Компания (2–4 чел.)", "group"),
]
FORMAT_MAP = {code: label for label, code in FORMATS}

ICEBREAKERS = [
    "Какой самый спонтанный поступок был за последний год?",
    "Если бы сегодня был идеальный вечер без бюджета — куда бы поехали?",
    "Топ-1 место в городе, которое ты советуешь всем знакомым?",
    "Кофе, чай или что покрепче — что спасает после долгого дня?",
    "Какой трек сейчас стоит на повторе?",
    "Во сколько обычно просыпается желание куда-то выбраться?",
]

# Служебные кэши (чисто в памяти, без переполнения callback_data)
BOT_USERNAME = ""
USER_UI_MSG: Dict[int, int] = {}
USER_INVOICE_MSG: Dict[int, int] = {}
USER_FEED_CTX: Dict[int, Dict[str, str]] = {}     # {"city": str, "cat": str}
USER_CITY_CHOICES: Dict[int, list[str]] = {}      # кэш списка городов для кнопок
PENDING_REFS: Dict[int, int] = {}
PENDING_DEEP_EVENT: Dict[int, int] = {}
PENDING_SUPER_TEXT: Dict[int, tuple[int, str]] = {}  # user_id -> (event_id, text)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
router = Router()


# ================== АНТИСПАМ И БАН MIDDLEWARE ==================
class GuardMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._last_msg: Dict[int, float] = {}
        self._last_cb: Dict[int, float] = {}
        self._last_warn: Dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        now = time.monotonic()
        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)

        uid = user.id
        if uid not in ADMIN_IDS:
            if await db.is_user_banned(uid):
                if isinstance(event, CallbackQuery):
                    await event.answer("⛔ Ваш аккаунт заблокирован.", show_alert=True)
                elif isinstance(event, Message):
                    await safe_delete(event)
                return

            if isinstance(event, Message) and not event.successful_payment:
                last = self._last_msg.get(uid, 0.0)
                if now - last < MSG_COOLDOWN:
                    await safe_delete(event)
                    if now - self._last_warn.get(uid, 0.0) > 6.0:
                        self._last_warn[uid] = now
                        warn = await event.answer("⏳ Не спешите! Подождите секунду.")
                        asyncio.create_task(delete_later(warn, 3))
                    return
                self._last_msg[uid] = now

            elif isinstance(event, CallbackQuery):
                last = self._last_cb.get(uid, 0.0)
                if now - last < CALLBACK_COOLDOWN:
                    await event.answer("⏳ Не нажимайте так часто!", show_alert=False)
                    return
                self._last_cb[uid] = now

        return await handler(event, data)


# ================== СОСТОЯНИЯ (FSM) ==================
class RegState(StatesGroup):
    name = State()
    age = State()
    city = State()
    bio = State()
    photo = State()


class EventState(StatesGroup):
    category = State()
    time_slot = State()
    format_type = State()
    city = State()
    description = State()


class EditEventState(StatesGroup):
    waiting_description = State()


class SuperRespState(StatesGroup):
    waiting_text = State()


class SearchState(StatesGroup):
    waiting_city = State()


class AdminState(StatesGroup):
    broadcast_city = State()
    broadcast_text = State()
    ad_city = State()
    ad_category = State()
    ad_text = State()


# ================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ==================
async def safe_delete(message: Optional[Message]) -> None:
    if not message:
        return
    try:
        await message.delete()
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def delete_later(message: Message, delay: int = 3) -> None:
    await asyncio.sleep(delay)
    await safe_delete(message)


async def send_expiring_message(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    photo_id: Optional[str] = None,
    ttl: int = AUTO_DELETE_TTL,
) -> Optional[Message]:
    """Отправляет уведомление и ставит его в очередь на автоудаление через 24 часа."""
    try:
        if photo_id:
            msg = await bot.send_photo(chat_id, photo_id, caption=text, reply_markup=reply_markup)
        else:
            msg = await bot.send_message(chat_id, text, reply_markup=reply_markup)
        await db.schedule_delete(chat_id, msg.message_id, delay_seconds=ttl)
        return msg
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 0.5)
        try:
            if photo_id:
                msg = await bot.send_photo(chat_id, photo_id, caption=text, reply_markup=reply_markup)
            else:
                msg = await bot.send_message(chat_id, text, reply_markup=reply_markup)
            await db.schedule_delete(chat_id, msg.message_id, delay_seconds=ttl)
            return msg
        except (TelegramForbiddenError, TelegramBadRequest):
            return None
    except (TelegramForbiddenError, TelegramBadRequest):
        return None


async def track_ui(chat_id: int, msg_id: int, on_main_menu: bool = False) -> None:
    USER_UI_MSG[chat_id] = msg_id
    await db.set_user_ui(chat_id, msg_id, 1 if on_main_menu else 0)


async def clear_old_ui(bot: Bot, chat_id: int) -> None:
    ids_to_del = set()
    mem_id = USER_UI_MSG.pop(chat_id, None)
    if mem_id:
        ids_to_del.add(mem_id)
    inv_id = USER_INVOICE_MSG.pop(chat_id, None)
    if inv_id:
        ids_to_del.add(inv_id)

    user = await db.get_user(chat_id)
    if user and user.get("ui_msg_id"):
        ids_to_del.add(user["ui_msg_id"])
    await db.set_user_ui(chat_id, 0, 0)

    for mid in ids_to_del:
        try:
            await bot.delete_message(chat_id, mid)
        except (TelegramBadRequest, TelegramForbiddenError):
            pass


async def clear_prompt(bot: Bot, chat_id: int, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("prompt_msg_id"):
        try:
            await bot.delete_message(chat_id, data["prompt_msg_id"])
        except TelegramBadRequest:
            pass


def format_time_left(expires_at: int) -> str:
    left = max(0, expires_at - int(time.time()))
    hours = left // 3600
    minutes = (left % 3600) // 60
    return f"{hours} ч {minutes} мин" if hours > 0 else f"{minutes} мин"


def bottom_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_MENU), KeyboardButton(text=BTN_FEED)],
            [KeyboardButton(text=BTN_CREATE), KeyboardButton(text=BTN_ROULETTE)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел в меню ниже 👇",
    )


def verify_username_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 Я указал @username — проверить", callback_data="check_username")
    return kb.as_markup()


async def ensure_verified_username(target: Message | CallbackQuery) -> Optional[str]:
    user = target.from_user
    if user.username:
        await db.sync_username(user.id, user.username)
        return user.username

    text = (
        "🔐 <b>Подтверждение аккаунта обязательно</b>\n"
        "━━━━━━━━━━━━━━\n"
        "Чтобы после совпадения люди могли написать вам в личку, "
        "в вашем Telegram должен быть установлен <b>@username</b>.\n\n"
        "<b>Как включить за 10 секунд:</b>\n"
        "1️⃣ Откройте <i>Настройки Telegram</i> → <i>Мой профиль</i>\n"
        "2️⃣ Нажмите <i>Имя пользователя</i> и придумайте ник\n"
        "3️⃣ Сохраните и нажмите кнопку ниже"
    )
    if isinstance(target, CallbackQuery):
        await target.answer("Сначала установите @username в настройках Telegram!", show_alert=True)
        await clear_old_ui(target.bot, target.message.chat.id)
        await safe_delete(target.message)
        msg = await target.message.answer(text, reply_markup=verify_username_kb())
        await track_ui(target.message.chat.id, msg.message_id, on_main_menu=False)
    else:
        await clear_old_ui(target.bot, target.chat.id)
        msg = await target.answer(text, reply_markup=verify_username_kb())
        await track_ui(target.chat.id, msg.message_id, on_main_menu=False)
    return None


def main_menu_kb(city: str, city_events: int, radar_enabled: int, is_vip: bool, is_admin: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if WEBAPP_URL:
        kb.button(text="📱 Открыть приложение «Свой Движ»", web_app=WebAppInfo(url=WEBAPP_URL))
    kb.button(text=f"🔥 Лента: {city} ({city_events})", callback_data="feed_my_city")
    kb.button(text="🔍 Поиск по городам", callback_data="search_city")
    kb.button(text="🎲 Случайный движ", callback_data="roulette_event")
    kb.button(text="➕ Создать движ", callback_data="create_event")
    kb.button(text="📋 Мои движи", callback_data="my_events")
    radar_text = "🔔 Радар: ВКЛ" if radar_enabled else "🔕 Радар: ВЫКЛ"
    kb.button(text=radar_text, callback_data="toggle_radar")
    kb.button(text="👤 Мой профиль", callback_data="my_profile")
    kb.button(text="🎁 Пригласить друзей (ТОП)", callback_data="referral_menu")
    vip_text = "👑 VIP и услуги (активен)" if is_vip else "👑 VIP и платные услуги"
    kb.button(text=vip_text, callback_data="vip_menu")
    if is_admin:
        kb.button(text="⚙️ Админ-панель", callback_data="admin_panel")
    if WEBAPP_URL:
        kb.adjust(1, 1, 2, 2, 2, 1, 1, 1)
    else:
        kb.adjust(1, 2, 2, 2, 1, 1, 1)
    return kb.as_markup()


async def build_main_menu_payload(user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    stats = await db.get_stats(user["city_lower"])
    now = int(time.time())
    is_vip = user.get("vip_until", 0) > now
    has_pass = user.get("day_pass_until", 0) > now

    badges = []
    if is_vip:
        badges.append("👑 <b>VIP</b>")
    elif has_pass:
        badges.append("⚡ <b>24ч-пропуск</b>")
    badge_str = f"  {' '.join(badges)}" if badges else ""

    text = (
        f"🔥 <b>Свой Движ</b>{badge_str}\n"
        f"━━━━━━━━━━━━━━\n"
        f"👥 Участников в боте: <b>{stats['total_users']}</b>\n"
        f"📍 <b>{html.escape(user['city'])}</b>: "
        f"<b>{stats['city_users']}</b> чел. • <b>{stats['city_events']}</b> движей\n"
        f"⚡ Всего активных движей: <b>{stats['total_events']}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"Выбирайте, куда залететь сегодня, или кидайте свой план — карточка сама сгорит по таймеру."
    )
    kb = main_menu_kb(user["city"], stats["city_events"], user["radar_enabled"], is_vip, user["user_id"] in ADMIN_IDS)
    return text, kb


async def show_main_menu(
    bot: Bot,
    chat_id: int,
    user_id: int,
    old_message: Optional[Message] = None,
) -> None:
    user = await db.get_user(user_id)
    if not user:
        return
    text, kb = await build_main_menu_payload(user)

    if old_message and old_message.text:
        try:
            await old_message.edit_text(text, reply_markup=kb)
            await track_ui(chat_id, old_message.message_id, on_main_menu=True)
            return
        except TelegramBadRequest as e:
            if "message is not modified" in str(e).lower():
                await track_ui(chat_id, old_message.message_id, on_main_menu=True)
                return

    await clear_old_ui(bot, chat_id)
    await safe_delete(old_message)
    msg = await bot.send_message(chat_id, text, reply_markup=kb)
    await track_ui(chat_id, msg.message_id, on_main_menu=True)


# ================== СТАРТ, DEEP-LINKS И НИЖНЕЕ МЕНЮ ==================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await safe_delete(message)

    # Разбираем реферальную ссылку или ссылку на конкретный движ
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1:
        arg = parts[1].strip()
        if arg.startswith("ref_"):
            ref_str = arg[4:]
            if ref_str.isdigit() and int(ref_str) != message.from_user.id:
                PENDING_REFS[message.from_user.id] = int(ref_str)
        elif arg.startswith("ev_"):
            ev_parts = arg.split("_")
            if len(ev_parts) >= 2 and ev_parts[1].isdigit():
                PENDING_DEEP_EVENT[message.from_user.id] = int(ev_parts[1])
            if len(ev_parts) >= 3 and ev_parts[2].isdigit() and int(ev_parts[2]) != message.from_user.id:
                PENDING_REFS[message.from_user.id] = int(ev_parts[2])

    username = await ensure_verified_username(message)
    if not username:
        return

    user = await db.get_user(message.from_user.id)
    if user:
        nav_msg = await message.answer("🔄", reply_markup=bottom_menu_kb())
        asyncio.create_task(delete_later(nav_msg, 1))
        deep_ev_id = PENDING_DEEP_EVENT.pop(message.from_user.id, 0)
        if deep_ev_id:
            await show_single_event_card(message.bot, message.chat.id, message.from_user.id, deep_ev_id)
        else:
            await show_main_menu(message.bot, message.chat.id, message.from_user.id)
    else:
        await start_registration(message.bot, message.chat.id, state)


@router.message(F.text.in_(BOTTOM_BUTTONS))
async def handle_bottom_menu(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)
    await state.clear()

    username = await ensure_verified_username(message)
    if not username:
        return

    user = await db.get_user(message.from_user.id)
    if not user:
        await start_registration(message.bot, message.chat.id, state)
        return

    if message.text == BTN_MENU:
        await show_main_menu(message.bot, message.chat.id, message.from_user.id)
    elif message.text == BTN_FEED:
        USER_FEED_CTX[message.from_user.id] = {"city": user["city"], "cat": "all"}
        await open_feed(message.bot, message.chat.id, message.from_user.id, index=0)
    elif message.text == BTN_CREATE:
        await open_create_event(message.bot, message.chat.id, message.from_user.id, state)
    elif message.text == BTN_ROULETTE:
        await open_roulette(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "check_username")
async def cb_check_username(call: CallbackQuery, state: FSMContext) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return
    await call.answer(f"Аккаунт @{username} подтвержден!", show_alert=False)
    await clear_old_ui(call.bot, call.message.chat.id)
    await safe_delete(call.message)

    user = await db.get_user(call.from_user.id)
    if user:
        nav_msg = await call.message.answer("🔄", reply_markup=bottom_menu_kb())
        asyncio.create_task(delete_later(nav_msg, 1))
        await show_main_menu(call.bot, call.message.chat.id, call.from_user.id)
    else:
        await start_registration(call.bot, call.message.chat.id, state)


# ================== РЕГИСТРАЦИЯ ==================
async def start_registration(bot: Bot, chat_id: int, state: FSMContext) -> None:
    await clear_old_ui(bot, chat_id)
    stats = await db.get_stats()
    await state.set_state(RegState.name)
    msg = await bot.send_message(
        chat_id,
        f"🎉 <b>Аккаунт подтвержден!</b>\n"
        f"👥 В «Своём Движе» уже <b>{stats['total_users']}</b> чел.\n"
        f"━━━━━━━━━━━━━━\n"
        f"Создадим короткую анкету за 30 секунд.\n"
        f"<b>Шаг 1/5:</b> Как вас зовут?",
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(RegState.name)
async def reg_name(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    name = (message.text or "").strip()
    if len(name) < 2 or len(name) > 30:
        msg = await message.answer("❌ Введите корректное имя (от 2 до 30 символов):")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.update_data(name=name)
    await state.set_state(RegState.age)
    msg = await message.answer("<b>Шаг 2/5:</b> Сколько вам лет? (число от 16 до 80)")
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(RegState.age)
async def reg_age(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    text = (message.text or "").strip()
    if not text.isdigit() or not (16 <= int(text) <= 80):
        msg = await message.answer("❌ Укажите возраст числом от 16 до 80:")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.update_data(age=int(text))
    await state.set_state(RegState.city)
    msg = await message.answer(
        "<b>Шаг 3/5:</b> В каком вы городе?\n"
        "<i>Например: Москва, Казань, Воткинск</i>"
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(RegState.city)
async def reg_city(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    city = (message.text or "").strip()
    if len(city) < 2 or len(city) > 40:
        msg = await message.answer("❌ Введите название города (от 2 до 40 символов):")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.update_data(city=city)
    await state.set_state(RegState.bio)
    msg = await message.answer(
        "<b>Шаг 4/5 (обязательно):</b> Напишите короткий комментарий в анкету — кого ищете или чем любите заниматься.\n"
        "<i>Например: «Ищу с кем выпить в пятницу», «Люблю спонтанные покатушки» или «Ищу пару».</i>"
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(RegState.bio)
async def reg_bio(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    bio = (message.text or "").strip()
    if len(bio) < 5 or len(bio) > 200:
        msg = await message.answer("❌ Комментарий обязателен — напишите от 5 до 200 символов:")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.update_data(bio=bio)
    await state.set_state(RegState.photo)

    kb = InlineKeyboardBuilder()
    kb.button(text="⏭ Пропустить (без фото)", callback_data="reg_skip_photo")
    msg = await message.answer(
        "<b>Шаг 5/5 (по желанию):</b> Отправьте ваше фото или нажмите кнопку ниже, чтобы продолжить без фото.",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)


async def _finish_registration(
    bot: Bot,
    chat_id: int,
    user_id: int,
    username: str,
    state: FSMContext,
    photo_id: str,
) -> None:
    data = await state.get_data()
    ref_id = PENDING_REFS.pop(user_id, 0)
    ref_result = await db.upsert_user(
        user_id=user_id,
        username=username,
        name=data["name"],
        age=data["age"],
        city=data["city"],
        bio=data["bio"],
        photo_id=photo_id,
        referrer_id=ref_id,
    )
    await state.clear()
    asyncio.create_task(notify_referrer(bot, ref_result))

    done_msg = await bot.send_message(chat_id, "✅ <b>Анкета готова!</b>", reply_markup=bottom_menu_kb())
    asyncio.create_task(delete_later(done_msg, 3))

    deep_ev_id = PENDING_DEEP_EVENT.pop(user_id, 0)
    if deep_ev_id:
        await show_single_event_card(bot, chat_id, user_id, deep_ev_id)
    else:
        await show_main_menu(bot, chat_id, user_id)


@router.message(RegState.photo)
async def reg_photo(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    if not message.photo:
        kb = InlineKeyboardBuilder()
        kb.button(text="⏭ Пропустить (без фото)", callback_data="reg_skip_photo")
        msg = await message.answer(
            "❌ Отправьте именно фотографию или нажмите «Пропустить»:",
            reply_markup=kb.as_markup(),
        )
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    username = await ensure_verified_username(message)
    if not username:
        return
    await _finish_registration(message.bot, message.chat.id, message.from_user.id, username, state, message.photo[-1].file_id)


@router.callback_query(RegState.photo, F.data == "reg_skip_photo")
async def cb_reg_skip_photo(call: CallbackQuery, state: FSMContext) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return
    await call.answer("Анкета сохранена без фото!")
    await safe_delete(call.message)
    await _finish_registration(call.bot, call.message.chat.id, call.from_user.id, username, state, "")


async def notify_referrer(bot: Bot, ref_result: dict[str, Any]) -> None:
    if not ref_result.get("credited"):
        return

    ref_id = ref_result["referrer_id"]
    count = ref_result["new_count"]

    if ref_result.get("earned_boost"):
        if ref_result.get("auto_boosted_event"):
            text = (
                f"🎉 <b>По вашей ссылке зарегистрировался друг!</b> (+2 к карме 🏆)\n"
                f"Всего приглашено: <b>{count}</b> чел.\n\n"
                f"🚀 <b>Награда активирована автоматически:</b> ваш движ "
                f"<b>{ref_result['auto_boosted_event']}</b> поднят в ТОП ленты на 24 часа!"
            )
        else:
            text = (
                f"🎉 <b>По вашей ссылке зарегистрировался друг!</b> (+2 к карме 🏆)\n"
                f"Всего приглашено: <b>{count}</b> чел.\n\n"
                f"🎁 <b>Вам начислен 1 бесплатный буст в ТОП (24ч)!</b>\n"
                f"Используйте его в 1 клик при создании движа или в разделе «📋 Мои движи»."
            )
    else:
        left = REFS_PER_BOOST - (count % REFS_PER_BOOST)
        text = (
            f"🎉 <b>По вашей ссылке зарегистрировался друг!</b> (+2 к карме 🏆)\n"
            f"Всего приглашено: <b>{count}</b> чел.\n"
            f"До бесплатного буста в ТОП осталось пригласить ещё <b>{left}</b> чел."
        )

    await send_expiring_message(bot, ref_id, text)


# ================== ПРОФИЛЬ И РАДАР ==================
@router.callback_query(F.data == "back_to_menu")
async def cb_back_to_menu(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.answer()
    await show_main_menu(call.bot, call.message.chat.id, call.from_user.id, call.message)


@router.callback_query(F.data == "toggle_radar")
async def cb_toggle_radar(call: CallbackQuery) -> None:
    new_val = await db.toggle_radar(call.from_user.id)
    msg = "🔔 Радар включен: пришлю уведомление о новых движах в городе!" if new_val else "🔕 Радар выключен."
    await call.answer(msg, show_alert=True)
    await show_main_menu(call.bot, call.message.chat.id, call.from_user.id, call.message)


@router.callback_query(F.data == "my_profile")
async def cb_my_profile(call: CallbackQuery) -> None:
    user = await db.get_user(call.from_user.id)
    if not user:
        await call.answer("Сначала пройдите регистрацию: /start", show_alert=True)
        return

    await call.answer()
    await clear_old_ui(call.bot, call.message.chat.id)
    await safe_delete(call.message)

    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Заполнить заново", callback_data="edit_profile")
    kb.button(text="🏠 В меню", callback_data="back_to_menu")
    kb.adjust(1)

    vip_badge = " 👑" if user.get("vip_until", 0) > int(time.time()) else ""
    bio_text = html.escape(user.get("bio") or "Не указан")
    caption = (
        f"👤 <b>Ваш профиль{vip_badge}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"• Имя: <b>{html.escape(user['name'])}, {user['age']}</b>\n"
        f"• Город: <b>{html.escape(user['city'])}</b>\n"
        f"• Карма: <b>🏆 {user.get('karma', 0)}</b> | Друзей: <b>{user.get('referrals_count', 0)}</b>\n"
        f"• Комментарий: <i>«{bio_text}»</i>\n"
        f"• Аккаунт: <b>@{html.escape(user['username'])}</b> ✅"
    )
    if user.get("photo_id"):
        msg = await call.message.answer_photo(user["photo_id"], caption=caption, reply_markup=kb.as_markup())
    else:
        msg = await call.message.answer(caption, reply_markup=kb.as_markup())
    await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "edit_profile")
async def cb_edit_profile(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await clear_old_ui(call.bot, call.message.chat.id)
    await safe_delete(call.message)
    await start_registration(call.bot, call.message.chat.id, state)


# ================== СОЗДАНИЕ ДВИЖА ==================
async def open_create_event(
    bot: Bot,
    chat_id: int,
    user_id: int,
    state: FSMContext,
    old_msg: Optional[Message] = None,
) -> None:
    user = await db.get_user(user_id)
    if not user:
        await start_registration(bot, chat_id, state)
        return

    is_vip = await db.is_user_vip(user_id)
    active_events = await db.get_user_active_events(user_id)
    limit = VIP_MAX_EVENTS if is_vip else FREE_MAX_EVENTS
    if len(active_events) >= limit:
        await clear_old_ui(bot, chat_id)
        kb = InlineKeyboardBuilder()
        kb.button(text="📋 Мои движи", callback_data="my_events")
        kb.button(text="👑 Подключить VIP", callback_data="vip_menu")
        kb.button(text="🏠 В меню", callback_data="back_to_menu")
        kb.adjust(1)
        msg = await bot.send_message(
            chat_id,
            f"⚠️ Достигнут лимит активных движей (<b>{limit}</b>).\n"
            f"Закончите старый или подключите VIP для расширения лимита!",
            reply_markup=kb.as_markup(),
        )
        await track_ui(chat_id, msg.message_id, on_main_menu=False)
        return

    await state.clear()
    await state.set_state(EventState.category)

    kb = InlineKeyboardBuilder()
    for label, code in CATEGORIES:
        kb.button(text=label, callback_data=f"ev_cat:{code}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="❌ Отмена", callback_data="back_to_menu"))

    text = "➕ <b>Новый движ • Шаг 1/5</b>\n━━━━━━━━━━━━━━\nЧем займемся сегодня?"
    if old_msg and old_msg.text:
        try:
            await old_msg.edit_text(text, reply_markup=kb.as_markup())
            await track_ui(chat_id, old_msg.message_id, on_main_menu=False)
            return
        except TelegramBadRequest:
            pass
    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)
    msg = await bot.send_message(chat_id, text, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "create_event")
async def cb_create_event(call: CallbackQuery, state: FSMContext) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return
    await call.answer()
    await open_create_event(call.bot, call.message.chat.id, call.from_user.id, state, call.message)


@router.callback_query(EventState.category, F.data.startswith("ev_cat:"))
async def ev_pick_category(call: CallbackQuery, state: FSMContext) -> None:
    cat_code = call.data.split(":")[1]
    await state.update_data(category=CATEGORY_MAP[cat_code], category_code=cat_code)
    await state.set_state(EventState.time_slot)
    await call.answer()

    kb = InlineKeyboardBuilder()
    for label, code, _ in TIME_SLOTS:
        kb.button(text=label, callback_data=f"ev_time:{code}")
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    kb.adjust(1)

    await call.message.edit_text(
        "⏰ <b>Шаг 2/5 • Когда встречаемся?</b>\n"
        "<i>После истечения времени карточка автоматически сгорит.</i>",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(EventState.time_slot, F.data.startswith("ev_time:"))
async def ev_pick_time(call: CallbackQuery, state: FSMContext) -> None:
    time_code = call.data.split(":")[1]
    label, hours = TIME_MAP[time_code]
    await state.update_data(time_label=label, duration_hours=hours)
    await state.set_state(EventState.format_type)
    await call.answer()

    kb = InlineKeyboardBuilder()
    for fmt_label, fmt_code in FORMATS:
        kb.button(text=fmt_label, callback_data=f"ev_fmt:{fmt_code}")
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    kb.adjust(2, 1)

    await call.message.edit_text("👥 <b>Шаг 3/5 • Сколько человек ищете?</b>", reply_markup=kb.as_markup())


@router.callback_query(EventState.format_type, F.data.startswith("ev_fmt:"))
async def ev_pick_format(call: CallbackQuery, state: FSMContext) -> None:
    fmt_code = call.data.split(":")[1]
    await state.update_data(format_type=FORMAT_MAP[fmt_code])
    await state.set_state(EventState.city)
    await call.answer()

    user = await db.get_user(call.from_user.id)
    kb = InlineKeyboardBuilder()
    if user:
        kb.button(text=f"📍 Мой город: {user['city']}", callback_data="ev_city_default")
    kb.button(text="🌐 Онлайн (вся страна)", callback_data="ev_city_online")
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    kb.adjust(1)

    msg = await call.message.edit_text(
        "🏙 <b>Шаг 4/5 • Город проведения</b>\n\n"
        "Нажмите кнопку ниже или напишите название любого другого города:",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.callback_query(EventState.city, F.data.in_({"ev_city_default", "ev_city_online"}))
async def ev_city_button(call: CallbackQuery, state: FSMContext) -> None:
    user = await db.get_user(call.from_user.id)
    city = "Онлайн" if call.data == "ev_city_online" or not user else user["city"]
    await state.update_data(city=city)
    await state.set_state(EventState.description)
    await call.answer()

    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    msg = await call.message.edit_text(
        f"✍️ <b>Шаг 5/5 • Короткое описание</b> ({html.escape(city)})\n\n"
        "Напишите пару слов о плане (до 200 символов).\n"
        "<i>Например: «Еду в центр к 19:00, буду рад компании!»</i>",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(EventState.city)
async def ev_city_text(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    city = (message.text or "").strip()
    if len(city) < 2 or len(city) > 40:
        msg = await message.answer("❌ Введите корректное название города (от 2 до 40 символов):")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.update_data(city=city.title())
    await state.set_state(EventState.description)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    msg = await message.answer(
        f"✍️ <b>Шаг 5/5 • Короткое описание</b> ({html.escape(city.title())})\n\n"
        "Напишите пару слов о плане (до 200 символов):",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)
    await track_ui(message.chat.id, msg.message_id, on_main_menu=False)


def build_event_share_url(event_id: int, author_id: int, category: str, city: str) -> str:
    link = f"https://t.me/{BOT_USERNAME}?start=ev_{event_id}_{author_id}"
    text = f"Го со мной на движ «{category}» ({city})! Залетай по ссылке в «Свой Движ» 👇"
    return f"https://t.me/share/url?url={quote(link)}&text={quote(text)}"


@router.message(EventState.description)
async def ev_description(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    desc = (message.text or "").strip()
    if len(desc) < 5 or len(desc) > 200:
        msg = await message.answer("❌ Описание должно быть от 5 до 200 символов. Попробуйте ещё раз:")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    data = await state.get_data()
    event_id = await db.create_event(
        author_id=message.from_user.id,
        category=data["category"],
        category_code=data["category_code"],
        time_label=data["time_label"],
        duration_hours=data["duration_hours"],
        format_type=data["format_type"],
        city=data["city"],
        description=desc,
    )
    await state.clear()

    asyncio.create_task(notify_radar(message.bot, data["city"], event_id, message.from_user.id, data["category"]))

    share_url = build_event_share_url(event_id, message.from_user.id, data["category"], data["city"])
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📤 Позвать друзей в этот движ", url=share_url))
    kb.row(
        InlineKeyboardButton(text=f"🚀 ТОП ({BOOST_PRICE_RUB} ₽)", callback_data=f"buy_boost:{event_id}"),
        InlineKeyboardButton(text=f"📣 Мегафон ({MEGA_PRICE_RUB} ₽)", callback_data=f"buy_mega:{event_id}"),
    )
    kb.row(
        InlineKeyboardButton(text="🏁 Закончить", callback_data=f"ask_fin_ev:{event_id}"),
        InlineKeyboardButton(text="🗑 Удалить", callback_data=f"ask_del_ev:{event_id}"),
    )
    kb.row(InlineKeyboardButton(text="🏠 В главное меню", callback_data="back_to_menu"))

    await clear_old_ui(message.bot, message.chat.id)
    msg = await message.answer(
        f"✅ <b>Движ опубликован в городе {html.escape(data['city'])}!</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"• Поделитесь ссылкой с друзьями или запустите <b>📣 Мегафон</b>, чтобы моментально оповестить весь город.\n"
        f"• Когда встреча пройдёт — нажмите «🏁 Закончить».",
        reply_markup=kb.as_markup(),
    )
    await track_ui(message.chat.id, msg.message_id, on_main_menu=False)


async def notify_radar(bot: Bot, city: str, event_id: int, author_id: int, category: str) -> None:
    subscribers = await db.get_radar_subscribers(city.lower(), exclude_user_id=author_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="👀 Посмотреть движ", callback_data=f"open_single_ev:{event_id}")
    text = f"🔔 <b>Новый движ в городе {html.escape(city)}!</b>\nФормат: {category}"
    for uid in subscribers:
        await send_expiring_message(bot, uid, text, reply_markup=kb.as_markup())
        await asyncio.sleep(0.05)


async def fire_megaphone(bot: Bot, event_id: int) -> int:
    """Рассылает пуш-анонс движа всем пользователям в этом городе."""
    ev = await db.get_event_by_id(event_id)
    if not ev:
        return 0
    await db.boost_event(event_id, hours=24)
    recipients = await db.get_city_users_for_megaphone(ev["city_lower"], exclude_user_id=ev["author_id"])
    kb = InlineKeyboardBuilder()
    kb.button(text="🔥 Открыть движ", callback_data=f"open_single_ev:{event_id}")
    text = (
        f"📣 <b>МЕГАФОН • {html.escape(ev['city'])}!</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"<b>{ev['category']}</b> | {ev['format_type']}\n"
        f"💬 <i>«{html.escape(ev['description'])}»</i>\n"
        f"👤 Зовёт: <b>{html.escape(ev['name'])}, {ev['age']}</b>"
    )
    sent = 0
    for uid in recipients:
        msg = await send_expiring_message(bot, uid, text, reply_markup=kb.as_markup())
        if msg:
            sent += 1
        await asyncio.sleep(0.05)
    return sent


# ================== МОИ ДВИЖИ, РЕДАКТИРОВАНИЕ, ЗАВЕРШЕНИЕ И УДАЛЕНИЕ ==================
async def render_my_events(
    bot: Bot,
    chat_id: int,
    user_id: int,
    old_msg: Optional[Message] = None,
) -> None:
    events = await db.get_user_active_events(user_id)
    kb = InlineKeyboardBuilder()

    if not events:
        kb.button(text="➕ Создать движ", callback_data="create_event")
        kb.button(text="🏠 В меню", callback_data="back_to_menu")
        kb.adjust(1)
        text = "📋 У вас сейчас нет активных движей."
    else:
        now = int(time.time())
        lines = ["📋 <b>Ваши активные движи</b>\n━━━━━━━━━━━━━━"]
        for ev in events:
            left = format_time_left(ev["expires_at"])
            boost_mark = " 🚀 <b>[ТОП]</b>" if ev.get("boosted_until", 0) > now else ""
            lines.append(
                f"• <b>{ev['category']}</b>{boost_mark} ({html.escape(ev['city'])}) — {left}\n"
                f"  <i>«{html.escape(ev['description'])}»</i>"
            )
            share_url = build_event_share_url(ev["id"], user_id, ev["category"], ev["city"])
            kb.row(InlineKeyboardButton(text=f"📤 Позвать в: {ev['category'][:18]}", url=share_url))
            row_promo = []
            if ev.get("boosted_until", 0) <= now:
                row_promo.append(InlineKeyboardButton(text=f"🚀 ТОП ({BOOST_PRICE_RUB}₽)", callback_data=f"buy_boost:{ev['id']}"))
            row_promo.append(InlineKeyboardButton(text=f"📣 Мегафон ({MEGA_PRICE_RUB}₽)", callback_data=f"buy_mega:{ev['id']}"))
            kb.row(*row_promo)
            kb.row(
                InlineKeyboardButton(text="✏️ Изменить", callback_data=f"edit_ev:{ev['id']}"),
                InlineKeyboardButton(text="🏁 Закончить", callback_data=f"ask_fin_ev:{ev['id']}"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"ask_del_ev:{ev['id']}"),
            )
        kb.row(InlineKeyboardButton(text="🏠 В меню", callback_data="back_to_menu"))
        text = "\n".join(lines)

    if old_msg and old_msg.text:
        try:
            await old_msg.edit_text(text, reply_markup=kb.as_markup())
            await track_ui(chat_id, old_msg.message_id, on_main_menu=False)
            return
        except TelegramBadRequest:
            pass

    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)
    msg = await bot.send_message(chat_id, text, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "my_events")
async def cb_my_events(call: CallbackQuery) -> None:
    await call.answer()
    await render_my_events(call.bot, call.message.chat.id, call.from_user.id, call.message)


@router.callback_query(F.data.startswith("edit_ev:"))
async def cb_edit_event(call: CallbackQuery, state: FSMContext) -> None:
    event_id = int(call.data.split(":")[1])
    ev = await db.get_event_by_id(event_id)
    if not ev or ev["author_id"] != call.from_user.id or not ev["is_active"]:
        await call.answer("Движ не найден или уже закрыт.", show_alert=True)
        return

    await call.answer()
    await state.set_state(EditEventState.waiting_description)
    await state.update_data(edit_event_id=event_id)

    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="my_events")
    msg = await call.message.edit_text(
        f"✏️ <b>Редактирование плана</b>\n"
        f"Текущий текст: <i>«{html.escape(ev['description'])}»</i>\n\n"
        f"Отправьте новое описание (от 5 до 200 символов):",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)


@router.message(EditEventState.waiting_description)
async def msg_edit_event_desc(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    new_desc = (message.text or "").strip()
    if len(new_desc) < 5 or len(new_desc) > 200:
        msg = await message.answer("❌ Описание должно быть от 5 до 200 символов. Попробуйте ещё раз:")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    data = await state.get_data()
    await db.update_event_description(data["edit_event_id"], message.from_user.id, new_desc)
    await state.clear()
    await render_my_events(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data.startswith("ask_fin_ev:"))
async def cb_ask_finish_event(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    ev = await db.get_event_by_id(event_id)
    if not ev or ev["author_id"] != call.from_user.id or not ev["is_active"]:
        await call.answer("Этот движ уже завершён.", show_alert=True)
        await render_my_events(call.bot, call.message.chat.id, call.from_user.id)
        return

    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🏁 Да, закончить движ", callback_data=f"confirm_fin_ev:{event_id}")
    kb.button(text="↩️ Отмена", callback_data="my_events")
    kb.adjust(1)

    text = (
        f"🏁 <b>Закончить движ?</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"<b>{ev['category']}</b> ({html.escape(ev['city'])})\n"
        f"<i>«{html.escape(ev['description'])}»</i>\n\n"
        f"Движ сразу исчезнет из ленты города и закроется для новых откликов."
    )
    await clear_old_ui(call.bot, call.message.chat.id)
    msg = await call.message.answer(text, reply_markup=kb.as_markup())
    await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("confirm_fin_ev:"))
async def cb_confirm_finish_event(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    ok, ev, participants = await db.finish_event(event_id, call.from_user.id)
    if not ok:
        await call.answer("Движ уже был завершён.", show_alert=True)
        await render_my_events(call.bot, call.message.chat.id, call.from_user.id, call.message)
        return

    for uid in participants:
        kb_p = InlineKeyboardBuilder()
        kb_p.button(text="👍 Респект организатору (+1 карма)", callback_data=f"respect:{call.from_user.id}")
        await send_expiring_message(
            call.bot,
            uid,
            f"🏁 <b>Движ завершён!</b>\n"
            f"Организатор закрыл встречу: <b>{ev['category']}</b> ({html.escape(ev['city'])}).\n"
            f"Если встреча прошла круто — киньте респект организатору!",
            reply_markup=kb_p.as_markup(),
        )

    await call.answer("🏁 Движ успешно завершён!")
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Создать новый движ", callback_data="create_event")
    kb.button(text="🏠 В главное меню", callback_data="back_to_menu")
    kb.adjust(1)
    try:
        await call.message.edit_text(
            f"🏁 <b>Движ завершён!</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"<b>{ev['category']}</b> убран из ленты города.\n"
            f"Надеемся, встреча прошла круто!",
            reply_markup=kb.as_markup(),
        )
    except TelegramBadRequest:
        await show_main_menu(call.bot, call.message.chat.id, call.from_user.id)


@router.callback_query(F.data.startswith("respect:"))
async def cb_respect(call: CallbackQuery) -> None:
    target_id = int(call.data.split(":")[1])
    if target_id != call.from_user.id:
        await db.add_karma(target_id, 1)
    await call.answer("👍 Респект отправлен!", show_alert=False)
    await safe_delete(call.message)


@router.callback_query(F.data.startswith("ask_del_ev:"))
async def cb_ask_delete_event(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    ev = await db.get_event_by_id(event_id)
    if not ev or ev["author_id"] != call.from_user.id:
        await call.answer("Движ уже удален.", show_alert=True)
        await render_my_events(call.bot, call.message.chat.id, call.from_user.id, call.message)
        return

    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Да, удалить", callback_data=f"confirm_del_ev:{event_id}")
    kb.button(text="↩️ Нет, оставить", callback_data="my_events")
    kb.adjust(2)

    text = (
        f"🗑 <b>Удалить движ?</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"<b>{ev['category']}</b> ({html.escape(ev['city'])})\n"
        f"<i>«{html.escape(ev['description'])}»</i>\n\n"
        f"Карточка сразу исчезнет из ленты города."
    )
    try:
        await call.message.edit_text(text, reply_markup=kb.as_markup())
    except TelegramBadRequest:
        await clear_old_ui(call.bot, call.message.chat.id)
        await safe_delete(call.message)
        msg = await call.message.answer(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("confirm_del_ev:"))
async def cb_confirm_delete_event(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    deleted = await db.delete_event(event_id, call.from_user.id)
    await call.answer("🗑 Движ удален из ленты." if deleted else "Движ уже был удален.")
    await render_my_events(call.bot, call.message.chat.id, call.from_user.id, call.message)


# ================== РЕФЕРАЛЬНАЯ СИСТЕМА ==================
@router.callback_query(F.data == "referral_menu")
async def cb_referral_menu(call: CallbackQuery) -> None:
    user = await db.get_user(call.from_user.id)
    if not user:
        await call.answer("Профиль не найден", show_alert=True)
        return

    await call.answer()
    refs_count = user.get("referrals_count", 0)
    free_boosts = user.get("free_boosts", 0)
    left = REFS_PER_BOOST - (refs_count % REFS_PER_BOOST)

    ref_link = f"https://t.me/{BOT_USERNAME}?start=ref_{call.from_user.id}"
    share_text = (
        "Залетай в «Свой Движ» 🔥 — находи компанию на сегодня в своём городе "
        "(попить пивка, покататься, кино или поиск пары). Планы сами сгорают через 24ч!"
    )
    share_url = f"https://t.me/share/url?url={quote(ref_link)}&text={quote(share_text)}"

    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📤 Поделиться ссылкой с друзьями", url=share_url))
    if free_boosts > 0:
        kb.row(InlineKeyboardButton(text=f"🚀 Потратить буст ({free_boosts} шт.)", callback_data="my_events"))
    kb.row(InlineKeyboardButton(text="🏠 В главное меню", callback_data="back_to_menu"))

    text = (
        f"🎁 <b>Приглашай друзей — получай ТОП бесплатно!</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"За каждых <b>{REFS_PER_BOOST} друзей</b>, которые заполнят анкету по твоей ссылке, "
        f"ты получаешь <b>бесплатный буст движа в ТОП на 24ч</b> + <b>2 к карме</b> за каждого.\n\n"
        f"👥 Приглашено друзей: <b>{refs_count}</b>\n"
        f"🚀 До следующего буста: <b>{left}</b> из {REFS_PER_BOOST}\n"
        f"🎁 Бесплатных бустов в запасе: <b>{free_boosts}</b>\n\n"
        f"<b>Твоя личная ссылка (нажми, чтобы скопировать):</b>\n"
        f"<code>{ref_link}</code>"
    )
    try:
        await call.message.edit_text(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, call.message.message_id, on_main_menu=False)
    except TelegramBadRequest:
        await clear_old_ui(call.bot, call.message.chat.id)
        await safe_delete(call.message)
        msg = await call.message.answer(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("use_free_boost:"))
async def cb_use_free_boost(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    ok = await db.use_free_boost(call.from_user.id, event_id, hours=24)
    if not ok:
        await call.answer("Нет доступных бесплатных бустов или движ уже закрыт.", show_alert=True)
        return
    await call.answer("🚀 Бесплатный буст активирован на 24 часа!", show_alert=True)
    await render_my_events(call.bot, call.message.chat.id, call.from_user.id, call.message)


# ================== ПЛАТНЫЕ УСЛУГИ (TELEGRAM STARS + СБП РУБЛИ) ==================
ITEM_CATALOG = {
    "vip": ("👑 VIP-статус (30 дней)", VIP_PRICE_RUB, VIP_PRICE_STARS),
    "daypass": ("⚡ Дневной пропуск (24 часа)", DAYPASS_PRICE_RUB, DAYPASS_PRICE_STARS),
    "boost": ("🚀 Буст движа в ТОП (24 часа)", BOOST_PRICE_RUB, BOOST_PRICE_STARS),
    "mega": ("📣 Мегафон на город + ТОП (24ч)", MEGA_PRICE_RUB, MEGA_PRICE_STARS),
    "super": ("💌 Супер-отклик с сообщением", SUPER_PRICE_RUB, SUPER_PRICE_STARS),
}


@router.callback_query(F.data == "vip_menu")
async def cb_vip_menu(call: CallbackQuery) -> None:
    user = await db.get_user(call.from_user.id)
    await call.answer()
    now = int(time.time())
    is_vip = user and user.get("vip_until", 0) > now
    has_pass = user and user.get("day_pass_until", 0) > now

    kb = InlineKeyboardBuilder()
    kb.button(text=f"👑 VIP (30 дней) — {VIP_PRICE_RUB} ₽ / {VIP_PRICE_STARS} ⭐", callback_data="pick_pay:vip:0")
    kb.button(text=f"⚡ Дневной пропуск (24ч) — {DAYPASS_PRICE_RUB} ₽ / {DAYPASS_PRICE_STARS} ⭐", callback_data="pick_pay:daypass:0")
    kb.button(text="🚀 Продвинуть мой движ (ТОП / Мегафон)", callback_data="my_events")
    kb.button(text="🏠 В меню", callback_data="back_to_menu")
    kb.adjust(1)

    status_lines = []
    if is_vip:
        status_lines.append(f"✅ VIP активен до <b>{time.strftime('%d.%m.%Y', time.localtime(user['vip_until']))}</b>")
    if has_pass:
        status_lines.append(f"⚡ Дневной пропуск: осталось <b>{format_time_left(user['day_pass_until'])}</b>")
    status_block = ("\n".join(status_lines) + "\n\n") if status_lines else ""

    text = (
        f"👑 <b>VIP и платные возможности</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"{status_block}"
        f"<b>👑 VIP на 30 дней:</b>\n"
        f"• Безлимит откликов (обычно {FREE_DAILY_RESPONSES}/день)\n"
        f"• До {VIP_MAX_EVENTS} активных движей одновременно\n"
        f"• 1 бесплатный 💌 Супер-отклик каждый день\n"
        f"• Корона 👑 рядом с именем\n\n"
        f"<b>⚡ Дневной пропуск (24ч):</b>\n"
        f"• Снимает лимит откликов на сутки — идеально на выходные!\n\n"
        f"<i>Также доступны 🚀 Буст в ТОП, 📣 Мегафон на город и 💌 Супер-отклик прямо из ленты.</i>"
    )
    try:
        await call.message.edit_text(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, call.message.message_id, on_main_menu=False)
    except TelegramBadRequest:
        await clear_old_ui(call.bot, call.message.chat.id)
        await safe_delete(call.message)
        msg = await call.message.answer(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


async def show_payment_methods(
    bot: Bot,
    chat_id: int,
    user_id: int,
    item_type: str,
    target_id: int,
    old_msg: Optional[Message] = None,
) -> None:
    title, price_rub, price_stars = ITEM_CATALOG[item_type]
    kb = InlineKeyboardBuilder()

    if item_type == "boost":
        user = await db.get_user(user_id)
        if user and user.get("free_boosts", 0) > 0:
            kb.button(
                text=f"🎁 Использовать бесплатный буст ({user['free_boosts']} шт.)",
                callback_data=f"use_free_boost:{target_id}",
            )

    kb.button(text=f"💳 Оплатить по СБП — {price_rub} ₽", callback_data=f"rub_pay:{item_type}:{target_id}")
    kb.button(text=f"⭐ Оплатить Stars — {price_stars} ⭐", callback_data=f"stars_pay:{item_type}:{target_id}")
    kb.button(text="↩️ Назад", callback_data="vip_menu" if item_type in {"vip", "daypass"} else "my_events")
    kb.adjust(1)

    text = (
        f"🛒 <b>{title}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"Стоимость: <b>{price_rub} ₽</b> (СБП) или <b>{price_stars} ⭐</b> (Stars).\n\n"
        f"Выберите удобный способ оплаты:"
    )
    if old_msg and old_msg.text:
        try:
            await old_msg.edit_text(text, reply_markup=kb.as_markup())
            await track_ui(chat_id, old_msg.message_id, on_main_menu=False)
            return
        except TelegramBadRequest:
            pass
    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)
    msg = await bot.send_message(chat_id, text, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("pick_pay:"))
async def cb_pick_pay(call: CallbackQuery) -> None:
    _, item_type, target_id_str = call.data.split(":")
    await call.answer()
    await show_payment_methods(call.bot, call.message.chat.id, call.from_user.id, item_type, int(target_id_str), call.message)


@router.callback_query(F.data.startswith("buy_boost:"))
async def cb_buy_boost(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    await call.answer()
    await show_payment_methods(call.bot, call.message.chat.id, call.from_user.id, "boost", event_id, call.message)


@router.callback_query(F.data.startswith("buy_mega:"))
async def cb_buy_mega(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    await call.answer()
    await show_payment_methods(call.bot, call.message.chat.id, call.from_user.id, "mega", event_id, call.message)


@router.callback_query(F.data.startswith("stars_pay:"))
async def cb_stars_pay(call: CallbackQuery) -> None:
    _, item_type, target_id_str = call.data.split(":")
    title, _, price_stars = ITEM_CATALOG[item_type]
    await call.answer()

    old_inv = USER_INVOICE_MSG.pop(call.message.chat.id, None)
    if old_inv:
        try:
            await call.bot.delete_message(call.message.chat.id, old_inv)
        except TelegramBadRequest:
            pass

    inv = await call.message.answer_invoice(
        title=title,
        description=f"Оплата услуги «{title}» в боте «Свой Движ».",
        payload=f"{item_type}:{target_id_str}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=title[:32], amount=price_stars)],
    )
    USER_INVOICE_MSG[call.message.chat.id] = inv.message_id
    await db.schedule_delete(call.message.chat.id, inv.message_id, delay_seconds=AUTO_DELETE_TTL)


async def fulfill_paid_item(
    bot: Bot,
    user_id: int,
    item_type: str,
    target_id: int,
    extra_text: str = "",
) -> None:
    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 В главное меню", callback_data="back_to_menu")

    if item_type == "vip":
        until = await db.grant_vip(user_id, days=30)
        date_str = time.strftime("%d.%m.%Y", time.localtime(until))
        await send_expiring_message(
            bot, user_id,
            f"👑 <b>VIP-статус активирован до {date_str}!</b>\nСпасибо за поддержку проекта.",
            reply_markup=kb.as_markup(),
        )
    elif item_type == "daypass":
        await db.grant_day_pass(user_id, hours=24)
        await send_expiring_message(
            bot, user_id,
            "⚡ <b>Дневной пропуск активирован!</b>\nБезлимитные отклики открыты на ближайшие 24 часа.",
            reply_markup=kb.as_markup(),
        )
    elif item_type == "boost":
        await db.boost_event(target_id, hours=24)
        await send_expiring_message(
            bot, user_id,
            "🚀 <b>Готово! Ваш движ поднят в ТОП ленты города на 24 часа.</b>",
            reply_markup=kb.as_markup(),
        )
    elif item_type == "mega":
        sent_cnt = await fire_megaphone(bot, target_id)
        await send_expiring_message(
            bot, user_id,
            f"📣 <b>Мегафон запущен!</b>\nВаш движ поднят в ТОП на 24ч, а приглашение доставлено <b>{sent_cnt}</b> участникам города.",
            reply_markup=kb.as_markup(),
        )
    elif item_type == "super":
        await deliver_super_response(bot, user_id, target_id, extra_text)


@router.pre_checkout_query()
async def on_pre_checkout(pre_checkout: PreCheckoutQuery) -> None:
    await pre_checkout.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    USER_INVOICE_MSG.pop(message.chat.id, None)
    payload = message.successful_payment.invoice_payload
    item_type, target_str = payload.split(":", 1)
    target_id = int(target_str) if target_str.isdigit() else 0

    extra_text = ""
    if item_type == "super":
        saved = PENDING_SUPER_TEXT.pop(message.from_user.id, None)
        if saved and saved[0] == target_id:
            extra_text = saved[1]

    await fulfill_paid_item(message.bot, message.from_user.id, item_type, target_id, extra_text)


@router.callback_query(F.data.startswith("rub_pay:"))
async def cb_rub_pay(call: CallbackQuery) -> None:
    _, item_type, target_id_str = call.data.split(":")
    title, amount, _ = ITEM_CATALOG[item_type]
    await call.answer()

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Я оплатил", callback_data=f"rub_paid:{item_type}:{target_id_str}")
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    kb.adjust(1)

    text = (
        f"💳 <b>Оплата в рублях (СБП)</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"Услуга: <b>{title}</b>\n"
        f"К оплате: <b>{amount} ₽</b>\n\n"
        f"<b>Реквизиты для перевода:</b>\n"
        f"<code>{html.escape(PAY_DETAILS)}</code>\n\n"
        f"💬 В комментарии к переводу укажите: <code>{call.from_user.id}</code>\n"
        f"<i>(если банк не даёт указать комментарий — просто переведите и нажмите «Я оплатил»)</i>"
    )
    try:
        await call.message.edit_text(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, call.message.message_id, on_main_menu=False)
    except TelegramBadRequest:
        await clear_old_ui(call.bot, call.message.chat.id)
        await safe_delete(call.message)
        msg = await call.message.answer(text, reply_markup=kb.as_markup())
        await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("rub_paid:"))
async def cb_rub_paid(call: CallbackQuery) -> None:
    _, item_type, target_id_str = call.data.split(":")
    target_id = int(target_id_str)
    title, amount, _ = ITEM_CATALOG[item_type]

    extra_text = ""
    if item_type == "super":
        saved = PENDING_SUPER_TEXT.pop(call.from_user.id, None)
        if saved and saved[0] == target_id:
            extra_text = saved[1]

    payment_id = await db.create_payment_request(call.from_user.id, item_type, target_id, amount, extra_text)
    user = await db.get_user(call.from_user.id)
    uname = f"@{html.escape(user['username'])}" if user and user.get("username") else "без ника"

    await call.answer("Заявка отправлена на проверку!")

    kb_adm = InlineKeyboardBuilder()
    kb_adm.button(text="✅ Подтвердить и выдать", callback_data=f"adm_pay_ok:{payment_id}")
    kb_adm.button(text="❌ Отклонить", callback_data=f"adm_pay_no:{payment_id}")
    kb_adm.adjust(1)

    adm_text = (
        f"💳 <b>Новая заявка на оплату #{payment_id}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"От: <b>{html.escape(user['name']) if user else 'Пользователь'}</b> ({uname})\n"
        f"ID: <code>{call.from_user.id}</code>\n"
        f"Услуга: <b>{title}</b>\n"
        f"Сумма: <b>{amount} ₽</b>\n\n"
        f"Проверьте поступление перевода и нажмите кнопку ниже:"
    )
    for admin_id in ADMIN_IDS:
        await send_expiring_message(call.bot, admin_id, adm_text, reply_markup=kb_adm.as_markup())

    kb_user = InlineKeyboardBuilder()
    kb_user.button(text="🏠 В главное меню", callback_data="back_to_menu")
    try:
        await call.message.edit_text(
            f"⏳ <b>Заявка #{payment_id} отправлена администратору!</b>\n\n"
            f"Как только перевод на <b>{amount} ₽</b> будет проверен, "
            f"услуга <b>«{title}»</b> активируется автоматически.",
            reply_markup=kb_user.as_markup(),
        )
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("adm_pay_ok:"))
async def cb_admin_pay_ok(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    payment_id = int(call.data.split(":")[1])
    pay = await db.get_payment_request(payment_id)
    if not pay or pay["status"] != "pending":
        await call.answer("Заявка уже обработана.", show_alert=True)
        await safe_delete(call.message)
        return

    await db.update_payment_status(payment_id, "approved")
    await fulfill_paid_item(call.bot, pay["user_id"], pay["item_type"], pay["target_id"], pay.get("extra_text", ""))

    await call.answer("✅ Оплата подтверждена, услуга выдана!")
    try:
        await call.message.edit_text(f"✅ <b>Заявка #{payment_id} одобрена</b> ({pay['amount_rub']} ₽, ID <code>{pay['user_id']}</code>).")
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("adm_pay_no:"))
async def cb_admin_pay_no(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    payment_id = int(call.data.split(":")[1])
    pay = await db.get_payment_request(payment_id)
    if not pay or pay["status"] != "pending":
        await call.answer("Заявка уже обработана.", show_alert=True)
        await safe_delete(call.message)
        return

    await db.update_payment_status(payment_id, "rejected")
    await send_expiring_message(
        call.bot,
        pay["user_id"],
        f"❌ <b>Заявка на оплату #{payment_id} отклонена.</b>\nПеревод не найден.",
    )
    await call.answer("❌ Заявка отклонена.")
    try:
        await call.message.edit_text(f"❌ <b>Заявка #{payment_id} отклонена</b> (ID <code>{pay['user_id']}</code>).")
    except TelegramBadRequest:
        pass


# ================== ПОИСК ПО ГОРОДАМ, ФИЛЬТР, РУЛЕТКА И ЛЕНТА ==================
async def open_city_search(
    bot: Bot,
    chat_id: int,
    user_id: int,
    state: FSMContext,
    old_msg: Optional[Message] = None,
) -> None:
    await state.set_state(SearchState.waiting_city)
    top_cities = await db.get_active_cities(limit=8)
    USER_CITY_CHOICES[user_id] = [c[0] for c in top_cities]

    kb = InlineKeyboardBuilder()
    for i, (city_name, cnt) in enumerate(top_cities):
        kb.button(text=f"📍 {city_name} ({cnt})", callback_data=f"pick_city:{i}")
    kb.button(text="🌐 Онлайн-движ", callback_data="pick_city:online")
    kb.button(text="🏠 В меню", callback_data="back_to_menu")
    kb.adjust(2)

    text = (
        "🔍 <b>Поиск по городам</b>\n"
        "━━━━━━━━━━━━━━\n"
        "Выберите активный город из списка ниже или просто <b>напишите название любого города</b> в чат:"
    )
    if old_msg and old_msg.text:
        try:
            msg = await old_msg.edit_text(text, reply_markup=kb.as_markup())
            await state.update_data(prompt_msg_id=msg.message_id)
            await track_ui(chat_id, msg.message_id, on_main_menu=False)
            return
        except TelegramBadRequest:
            pass
    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)
    msg = await bot.send_message(chat_id, text, reply_markup=kb.as_markup())
    await state.update_data(prompt_msg_id=msg.message_id)
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "search_city")
async def cb_search_city(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await open_city_search(call.bot, call.message.chat.id, call.from_user.id, state, call.message)


@router.callback_query(F.data.startswith("pick_city:"))
async def cb_pick_city(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    key = call.data.split(":")[1]
    if key == "online":
        city = "Онлайн"
    else:
        choices = USER_CITY_CHOICES.get(call.from_user.id, [])
        idx = int(key) if key.isdigit() else -1
        if 0 <= idx < len(choices):
            city = choices[idx]
        else:
            user = await db.get_user(call.from_user.id)
            city = user["city"] if user else "Онлайн"

    USER_FEED_CTX[call.from_user.id] = {"city": city, "cat": "all"}
    await call.answer()
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, index=0, old_msg=call.message)


@router.message(SearchState.waiting_city)
async def msg_search_city(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    city_query = (message.text or "").strip()
    if len(city_query) < 2 or len(city_query) > 40:
        msg = await message.answer("❌ Введите название города (от 2 до 40 символов):")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    await state.clear()
    USER_FEED_CTX[message.from_user.id] = {"city": city_query, "cat": "all"}
    await open_feed(message.bot, message.chat.id, message.from_user.id, index=0)


@router.callback_query(F.data == "feed_my_city")
async def cb_feed_my_city(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await db.get_user(call.from_user.id)
    if not user:
        await call.answer("Сначала пройдите регистрацию: /start", show_alert=True)
        return
    USER_FEED_CTX[call.from_user.id] = {"city": user["city"], "cat": "all"}
    await call.answer()
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, index=0, old_msg=call.message)


@router.callback_query(F.data == "feed_filter_menu")
async def cb_feed_filter_menu(call: CallbackQuery) -> None:
    await call.answer()
    ctx = USER_FEED_CTX.get(call.from_user.id, {})
    city = ctx.get("city", "Ваш город")

    kb = InlineKeyboardBuilder()
    kb.button(text="🌟 Все категории", callback_data="set_cat:all")
    for label, code in CATEGORIES:
        kb.button(text=label, callback_data=f"set_cat:{code}")
    kb.adjust(1, 2, 2, 2, 2, 1)
    kb.row(InlineKeyboardButton(text="↩️ Назад в ленту", callback_data="feed_next:0"))

    await clear_old_ui(call.bot, call.message.chat.id)
    await safe_delete(call.message)
    msg = await call.message.answer(
        f"🎯 <b>Фильтр ленты ({html.escape(city.title())})</b>\nВыберите интересную категорию:",
        reply_markup=kb.as_markup(),
    )
    await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("set_cat:"))
async def cb_set_cat(call: CallbackQuery) -> None:
    cat_code = call.data.split(":")[1]
    ctx = USER_FEED_CTX.get(call.from_user.id)
    if not ctx:
        user = await db.get_user(call.from_user.id)
        ctx = {"city": user["city"] if user else "Онлайн", "cat": "all"}
    ctx["cat"] = cat_code
    USER_FEED_CTX[call.from_user.id] = ctx
    await call.answer()
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, index=0, old_msg=call.message)


@router.callback_query(F.data.startswith("feed_next:"))
async def cb_feed_next(call: CallbackQuery) -> None:
    idx = int(call.data.split(":")[1])
    await call.answer()
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, index=idx, old_msg=call.message)


def _format_event_caption(ev: dict[str, Any]) -> str:
    now = int(time.time())
    left = format_time_left(ev["expires_at"])
    top_badge = "🚀 <b>ТОП-ДВИЖ</b>\n" if ev.get("boosted_until", 0) > now else ""
    vip_crown = " 👑" if ev.get("vip_until", 0) > now else ""
    karma = ev.get("karma", 0)
    karma_str = f" • 🏆 {karma}" if karma > 0 else ""
    bio_line = f"\n📝 В анкете: <i>«{html.escape(ev['bio'])}»</i>" if ev.get("bio") else ""

    return (
        f"{top_badge}"
        f"🔥 <b>{ev['category']}</b> | {ev['format_type']}\n"
        f"📍 <b>{html.escape(ev['city'])}</b> • {ev['time_label']}\n"
        f"⏳ Исчезнет через: {left}\n"
        f"━━━━━━━━━━━━━━\n"
        f"💬 План: <i>«{html.escape(ev['description'])}»</i>\n\n"
        f"👤 Автор: <b>{html.escape(ev['name'])}, {ev['age']}</b>{vip_crown}{karma_str}"
        f"{bio_line}"
    )


async def open_feed(
    bot: Bot,
    chat_id: int,
    viewer_id: int,
    index: int = 0,
    old_msg: Optional[Message] = None,
) -> None:
    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)

    ctx = USER_FEED_CTX.get(viewer_id)
    if not ctx:
        user = await db.get_user(viewer_id)
        ctx = {"city": user["city"] if user else "Онлайн", "cat": "all"}
        USER_FEED_CTX[viewer_id] = ctx

    city_query = ctx["city"]
    cat_code = ctx.get("cat", "all")
    events = await db.get_feed_events(viewer_id, city_query, category_code=cat_code)
    city_title = city_query.strip().title()

    if not events or index >= len(events):
        kb = InlineKeyboardBuilder()
        if cat_code != "all":
            kb.button(text="🌟 Показать все категории", callback_data="set_cat:all")
        kb.button(text="➕ Создать движ здесь", callback_data="create_event")
        kb.button(text="🎲 Случайный движ (рулетка)", callback_data="roulette_event")
        kb.button(text="🔍 Выбрать другой город", callback_data="search_city")
        kb.button(text="🏠 В меню", callback_data="back_to_menu")
        kb.adjust(1)

        cat_note = f" в категории «{CATEGORY_MAP.get(cat_code, '')}»" if cat_code != "all" else ""
        msg = await bot.send_message(
            chat_id,
            f"🏜 В городе <b>{html.escape(city_title)}</b>{cat_note} сейчас нет новых движей.\n\n"
            f"Создайте свой или испытайте удачу в рулетке!",
            reply_markup=kb.as_markup(),
        )
        await track_ui(chat_id, msg.message_id, on_main_menu=False)
        return

    ev = events[index]
    caption = _format_event_caption(ev)

    kb = InlineKeyboardBuilder()
    if ev["author_id"] == viewer_id:
        kb.row(
            InlineKeyboardButton(text="🏁 Закончить движ", callback_data=f"ask_fin_ev:{ev['id']}"),
            InlineKeyboardButton(text="➡️ Дальше", callback_data=f"feed_next:{index + 1}"),
        )
    else:
        kb.row(
            InlineKeyboardButton(text="🤝 Я в деле", callback_data=f"join_ev:{ev['id']}:{index}"),
            InlineKeyboardButton(text="➡️ Дальше", callback_data=f"feed_next:{index + 1}"),
        )
        kb.row(
            InlineKeyboardButton(text="💌 Супер-отклик (с текстом)", callback_data=f"super_ev:{ev['id']}"),
        )
    row_bottom = [InlineKeyboardButton(text="🎯 Фильтр", callback_data="feed_filter_menu")]
    if ev["author_id"] != viewer_id:
        row_bottom.append(InlineKeyboardButton(text="⚠️ Жалоба", callback_data=f"report_ev:{ev['id']}:{index}"))
    row_bottom.append(InlineKeyboardButton(text="🏠 Меню", callback_data="back_to_menu"))
    kb.row(*row_bottom)

    if ev.get("photo_id"):
        msg = await bot.send_photo(chat_id, ev["photo_id"], caption=caption, reply_markup=kb.as_markup())
    else:
        msg = await bot.send_message(chat_id, caption, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


# --- Показ одного конкретного движа (из радара, мегафона, ссылки или рулетки) ---
async def show_single_event_card(
    bot: Bot,
    chat_id: int,
    viewer_id: int,
    event_id: int,
    is_roulette: bool = False,
) -> None:
    await clear_old_ui(bot, chat_id)
    ev = await db.get_event_by_id(event_id)
    if not ev or not ev["is_active"] or ev["expires_at"] <= int(time.time()):
        kb = InlineKeyboardBuilder()
        kb.button(text="🔥 Открыть ленту", callback_data="feed_my_city")
        kb.button(text="🏠 В меню", callback_data="back_to_menu")
        kb.adjust(1)
        msg = await bot.send_message(chat_id, "⏳ Этот движ уже завершён или сгорел по таймеру.", reply_markup=kb.as_markup())
        await track_ui(chat_id, msg.message_id, on_main_menu=False)
        return

    prefix = "🎲 <b>СЛУЧАЙНЫЙ ДВИЖ</b>\n" if is_roulette else ""
    caption = prefix + _format_event_caption(ev)

    kb = InlineKeyboardBuilder()
    if ev["author_id"] == viewer_id:
        kb.row(InlineKeyboardButton(text="🏁 Закончить движ", callback_data=f"ask_fin_ev:{ev['id']}"))
    else:
        kb.row(
            InlineKeyboardButton(text="🤝 Я в деле", callback_data=f"join_ev:{ev['id']}:0"),
            InlineKeyboardButton(text="💌 Супер-отклик", callback_data=f"super_ev:{ev['id']}"),
        )
    if is_roulette:
        kb.row(InlineKeyboardButton(text="🎲 Крутить ещё раз", callback_data="roulette_event"))
    kb.row(InlineKeyboardButton(text="🏠 В главное меню", callback_data="back_to_menu"))

    if ev.get("photo_id"):
        msg = await bot.send_photo(chat_id, ev["photo_id"], caption=caption, reply_markup=kb.as_markup())
    else:
        msg = await bot.send_message(chat_id, caption, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data.startswith("open_single_ev:"))
async def cb_open_single_ev(call: CallbackQuery) -> None:
    event_id = int(call.data.split(":")[1])
    await call.answer()
    await show_single_event_card(call.bot, call.message.chat.id, call.from_user.id, event_id)


async def open_roulette(bot: Bot, chat_id: int, viewer_id: int) -> None:
    user = await db.get_user(viewer_id)
    ev = await db.get_random_event(viewer_id, city_query=user["city"] if user else None)
    if not ev:
        await clear_old_ui(bot, chat_id)
        kb = InlineKeyboardBuilder()
        kb.button(text="➕ Создать движ", callback_data="create_event")
        kb.button(text="🏠 В меню", callback_data="back_to_menu")
        kb.adjust(1)
        msg = await bot.send_message(
            chat_id,
            "🎲 Сейчас нет доступных чужих движей для рулетки. Станьте первым — создайте свой!",
            reply_markup=kb.as_markup(),
        )
        await track_ui(chat_id, msg.message_id, on_main_menu=False)
        return
    await show_single_event_card(bot, chat_id, viewer_id, ev["id"], is_roulette=True)


@router.callback_query(F.data == "roulette_event")
async def cb_roulette_event(call: CallbackQuery) -> None:
    await call.answer()
    await open_roulette(call.bot, call.message.chat.id, call.from_user.id)


# ================== ОТКЛИКИ, СУПЕР-ОТКЛИК И МЭТЧ ==================
async def _send_response_to_author(
    bot: Bot,
    event: dict[str, Any],
    responder: dict[str, Any],
    response_id: int,
    is_super: bool = False,
    custom_text: str = "",
) -> None:
    kb_author = InlineKeyboardBuilder()
    kb_author.button(text="✅ Принять и открыть чат", callback_data=f"resp_ok:{response_id}")
    kb_author.button(text="❌ Отклонить", callback_data=f"resp_no:{response_id}")
    kb_author.adjust(1)

    header = "⚡💌 <b>СУПЕР-ОТКЛИК на ваш движ!</b>" if is_super else "📩 <b>Новый отклик на ваш движ!</b>"
    bio_line = f"\n📝 В анкете: <i>«{html.escape(responder['bio'])}»</i>" if responder.get("bio") else ""
    msg_line = f"\n\n💬 <b>Личное сообщение:</b>\n<i>«{html.escape(custom_text)}»</i>" if custom_text else ""

    author_caption = (
        f"{header}\n"
        f"━━━━━━━━━━━━━━\n"
        f"План: <b>{event['category']}</b> ({html.escape(event['city'])})\n\n"
        f"👤 <b>{html.escape(responder['name'])}, {responder['age']}</b> из г. {html.escape(responder['city'])}"
        f"{bio_line}{msg_line}\n\n"
        f"Если согласны — открою вам обоим прямой переход в личку."
    )
    await send_expiring_message(
        bot,
        event["author_id"],
        author_caption,
        reply_markup=kb_author.as_markup(),
        photo_id=responder.get("photo_id") or None,
    )


async def deliver_super_response(bot: Bot, responder_id: int, event_id: int, custom_text: str) -> None:
    event = await db.get_event_by_id(event_id)
    responder = await db.get_user(responder_id)
    if not event or not responder or not event["is_active"]:
        await send_expiring_message(bot, responder_id, "⏳ Движ уже закрылся до отправки супер-отклика.")
        return

    response_id = await db.add_response(event_id, responder_id, is_super=1, message_text=custom_text)
    if not response_id:
        await send_expiring_message(bot, responder_id, "Вы уже откликались на этот движ ранее.")
        return

    await _send_response_to_author(bot, event, responder, response_id, is_super=True, custom_text=custom_text)
    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 В главное меню", callback_data="back_to_menu")
    await send_expiring_message(
        bot, responder_id,
        "⚡💌 <b>Супер-отклик доставлен автору!</b>\nВаше сообщение выделено и точно не останется незамеченным.",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("super_ev:"))
async def cb_super_event(call: CallbackQuery, state: FSMContext) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return
    event_id = int(call.data.split(":")[1])
    if await db.has_responded(event_id, call.from_user.id):
        await call.answer("Вы уже откликались на этот движ!", show_alert=True)
        return

    await call.answer()
    await state.set_state(SuperRespState.waiting_text)
    await state.update_data(super_event_id=event_id)

    is_free_vip = await db.can_use_vip_free_super(call.from_user.id)
    price_note = (
        "👑 Для вас сегодня <b>бесплатно по VIP</b>!"
        if is_free_vip
        else f"Стоимость: <b>{SUPER_PRICE_RUB} ₽</b> или <b>{SUPER_PRICE_STARS} ⭐</b>."
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="back_to_menu")
    await clear_old_ui(call.bot, call.message.chat.id)
    await safe_delete(call.message)
    msg = await call.message.answer(
        f"⚡💌 <b>Супер-отклик с личным сообщением</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"{price_note}\n\n"
        f"Напишите короткое сообщение автору (до 120 символов):\n"
        f"<i>Например: «Я тоже на машине, могу заехать за тобой к 20:00!»</i>",
        reply_markup=kb.as_markup(),
    )
    await state.update_data(prompt_msg_id=msg.message_id)
    await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.message(SuperRespState.waiting_text)
async def msg_super_text(message: Message, state: FSMContext) -> None:
    await safe_delete(message)
    await clear_prompt(message.bot, message.chat.id, state)

    text = (message.text or "").strip()
    if len(text) < 3 or len(text) > 120:
        msg = await message.answer("❌ Сообщение должно быть от 3 до 120 символов. Попробуйте ещё раз:")
        await state.update_data(prompt_msg_id=msg.message_id)
        return

    data = await state.get_data()
    event_id = data["super_event_id"]
    await state.clear()

    if await db.can_use_vip_free_super(message.from_user.id):
        await db.mark_vip_free_super_used(message.from_user.id)
        await deliver_super_response(message.bot, message.from_user.id, event_id, text)
        await show_main_menu(message.bot, message.chat.id, message.from_user.id)
        return

    PENDING_SUPER_TEXT[message.from_user.id] = (event_id, text)
    await show_payment_methods(message.bot, message.chat.id, message.from_user.id, "super", event_id)


@router.callback_query(F.data.startswith("join_ev:"))
async def cb_join_event(call: CallbackQuery) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return

    if not await db.has_unlimited_responses(call.from_user.id):
        used = await db.count_daily_responses(call.from_user.id)
        if used >= FREE_DAILY_RESPONSES:
            await call.answer(
                f"Дневной лимит ({FREE_DAILY_RESPONSES} откликов) исчерпан! Подключите 24ч-пропуск или VIP.",
                show_alert=True,
            )
            await cb_vip_menu(call)
            return

    _, ev_id_str, idx_str = call.data.split(":", 2)
    event_id = int(ev_id_str)
    event = await db.get_event_by_id(event_id)
    if not event or not event["is_active"]:
        await call.answer("Этот движ уже закрыт.", show_alert=True)
        await open_feed(call.bot, call.message.chat.id, call.from_user.id, int(idx_str), call.message)
        return

    response_id = await db.add_response(event_id, call.from_user.id)
    if not response_id:
        await call.answer("Вы уже откликались на этот движ.", show_alert=True)
        await open_feed(call.bot, call.message.chat.id, call.from_user.id, int(idx_str), call.message)
        return

    responder = await db.get_user(call.from_user.id)
    await _send_response_to_author(call.bot, event, responder, response_id, is_super=False)

    await call.answer("Отклик отправлен! Ждем ответа автора.")
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, int(idx_str), call.message)


@router.callback_query(F.data.startswith("resp_ok:"))
async def cb_accept_response(call: CallbackQuery) -> None:
    username = await ensure_verified_username(call)
    if not username:
        return

    response_id = int(call.data.split(":")[1])
    resp = await db.get_response_details(response_id)
    if not resp or resp["status"] != "pending":
        await call.answer("Заявка уже обработана.", show_alert=True)
        await safe_delete(call.message)
        return

    await db.update_response_status(response_id, "accepted")
    author = await db.get_user(resp["author_id"])
    responder = await db.get_user(resp["responder_id"])

    icebreaker = random.choice(ICEBREAKERS)
    ad_text = await db.get_matching_ad(resp["city_lower"], resp["category_code"])
    ad_block = f"\n\n🎁 <i>{ad_text}</i>" if ad_text else ""

    await call.answer("Взаимно! Контакт открыт.")
    await safe_delete(call.message)

    kb_for_author = InlineKeyboardBuilder()
    kb_for_author.row(
        InlineKeyboardButton(text=f"💬 Написать {responder['name']}", url=f"https://t.me/{responder['username']}")
    )
    kb_for_author.row(
        InlineKeyboardButton(text="🏁 Закончить движ", callback_data=f"ask_fin_ev:{resp['event_id']}")
    )
    await send_expiring_message(
        call.bot,
        author["user_id"],
        f"🎉 <b>Отлично, вы договорились!</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"Движ: <b>{resp['category']}</b>\n"
        f"Собеседник: <b>{html.escape(responder['name'])}, {responder['age']}</b> (@{html.escape(responder['username'])})\n\n"
        f"💡 <i>Тема для старта: {icebreaker}</i>{ad_block}",
        reply_markup=kb_for_author.as_markup(),
    )

    kb_for_resp = InlineKeyboardBuilder()
    kb_for_resp.row(
        InlineKeyboardButton(text=f"💬 Написать {author['name']}", url=f"https://t.me/{author['username']}")
    )
    await send_expiring_message(
        call.bot,
        responder["user_id"],
        f"🎉 <b>Ваш отклик приняли!</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"Движ: <b>{resp['category']}</b> ({html.escape(resp['city'])})\n"
        f"Организатор: <b>{html.escape(author['name'])}, {author['age']}</b> (@{html.escape(author['username'])})\n\n"
        f"💡 <i>Тема для старта: {icebreaker}</i>{ad_block}",
        reply_markup=kb_for_resp.as_markup(),
    )


@router.callback_query(F.data.startswith("resp_no:"))
async def cb_decline_response(call: CallbackQuery) -> None:
    response_id = int(call.data.split(":")[1])
    await db.update_response_status(response_id, "declined")
    await call.answer("Отклик отклонен.")
    await safe_delete(call.message)


# ================== ЖАЛОБЫ ==================
@router.callback_query(F.data.startswith("report_ev:"))
async def cb_report_event(call: CallbackQuery) -> None:
    _, ev_id_str, idx_str = call.data.split(":", 2)
    event_id = int(ev_id_str)
    event = await db.get_event_by_id(event_id)
    if event:
        total_reports = await db.add_report(call.from_user.id, event["author_id"], event_id)
        if total_reports >= 2:
            kb = InlineKeyboardBuilder()
            kb.button(text="⛔ Забанить автора", callback_data=f"admin_ban:{event['author_id']}")
            for admin_id in ADMIN_IDS:
                await send_expiring_message(
                    call.bot,
                    admin_id,
                    f"⚠️ <b>Жалобы на пользователя</b>\n"
                    f"ID: <code>{event['author_id']}</code> (@{html.escape(event['username'])})\n"
                    f"Всего жалоб: <b>{total_reports}</b>\n"
                    f"Текст движа: <i>{html.escape(event['description'])}</i>",
                    reply_markup=kb.as_markup(),
                )

    await call.answer("Жалоба отправлена модераторам.")
    await open_feed(call.bot, call.message.chat.id, call.from_user.id, int(idx_str), call.message)


# ================== АДМИН-ПАНЕЛЬ ==================
@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    await safe_delete(message)
    if message.from_user.id not in ADMIN_IDS:
        return
    await render_admin_panel(message.bot, message.chat.id)


@router.callback_query(F.data == "admin_panel")
async def cb_admin_panel(call: CallbackQuery, state: FSMContext) -> None:
    if call.from_user.id not in ADMIN_IDS:
        await call.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await call.answer()
    await render_admin_panel(call.bot, call.message.chat.id, call.message)


async def render_admin_panel(bot: Bot, chat_id: int, old_msg: Optional[Message] = None) -> None:
    stats = await db.get_stats()
    top_cities = await db.get_active_cities(limit=5)
    pending = await db.get_pending_payments()
    cities_str = "\n".join([f"• {html.escape(c)}: {cnt}" for c, cnt in top_cities]) or "Пока пусто"

    text = (
        f"⚙️ <b>Админ-панель</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"👥 Пользователей: <b>{stats['total_users']}</b>\n"
        f"🔥 Активных движей: <b>{stats['total_events']}</b>\n"
        f"💳 Заявок на оплату: <b>{len(pending)}</b>\n\n"
        f"<b>Топ городов сейчас:</b>\n{cities_str}"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text=f"💳 Заявки на оплату ({len(pending)})", callback_data="admin_payments")
    kb.button(text="📢 Рассылка (всем / по городу)", callback_data="admin_broadcast")
    kb.button(text="🏪 Реклама заведений (промокоды)", callback_data="admin_ads")
    kb.button(text="💾 Скачать базу (.db)", callback_data="admin_backup")
    kb.button(text="🏠 В главное меню", callback_data="back_to_menu")
    kb.adjust(1)

    if old_msg and old_msg.text:
        try:
            await old_msg.edit_text(text, reply_markup=kb.as_markup())
            await track_ui(chat_id, old_msg.message_id, on_main_menu=False)
            return
        except TelegramBadRequest:
            pass
    await clear_old_ui(bot, chat_id)
    await safe_delete(old_msg)
    msg = await bot.send_message(chat_id, text, reply_markup=kb.as_markup())
    await track_ui(chat_id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "admin_payments")
async def cb_admin_payments(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer()
    pending = await db.get_pending_payments()
    if not pending:
        kb = InlineKeyboardBuilder()
        kb.button(text="⬅️ Назад", callback_data="admin_panel")
        await call.message.edit_text("💳 Ожидающих заявок на оплату нет.", reply_markup=kb.as_markup())
        return

    await safe_delete(call.message)
    for pay in pending:
        title = ITEM_CATALOG.get(pay["item_type"], (pay["item_type"], 0, 0))[0]
        uname = f"@{html.escape(pay['username'])}" if pay.get("username") else "без ника"
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Подтвердить и выдать", callback_data=f"adm_pay_ok:{pay['id']}")
        kb.button(text="❌ Отклонить", callback_data=f"adm_pay_no:{pay['id']}")
        kb.adjust(2)
        await send_expiring_message(
            call.bot,
            call.message.chat.id,
            f"💳 <b>Заявка #{pay['id']}</b> • <b>{pay['amount_rub']} ₽</b>\n"
            f"От: {html.escape(pay.get('name') or 'Юзер')} ({uname}, ID <code>{pay['user_id']}</code>)\n"
            f"Услуга: <b>{title}</b>",
            reply_markup=kb.as_markup(),
        )
    kb_back = InlineKeyboardBuilder()
    kb_back.button(text="⬅️ В админ-панель", callback_data="admin_panel")
    msg = await call.message.answer("⬆️ Все ожидающие заявки выше.", reply_markup=kb_back.as_markup())
    await track_ui(call.message.chat.id, msg.message_id, on_main_menu=False)


@router.callback_query(F.data == "admin_backup")
async def cb_admin_backup(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer("Отправляю файл базы...")
    if os.path.exists(db.DB_PATH):
        await call.message.answer_document(
            FSInputFile(db.DB_PATH),
            caption=f"💾 Резервная копия БД ({time.strftime('%d.%m.%Y %H:%M')})\nПуть: <code>{db.DB_PATH}</code>",
        )


@router.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(call: CallbackQuery, state: FSMContext) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.broadcast_city)
    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🌍 Всем пользователям", callback_data="bc_all")
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    kb.adjust(1)
    await call.message.edit_text(
        "📢 <b>Рассылка</b>\n\nНажмите кнопку «Всем» или введите название конкретного города:",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(AdminState.broadcast_city, F.data == "bc_all")
async def cb_bc_all(call: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(bc_city=None)
    await state.set_state(AdminState.broadcast_text)
    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    await call.message.edit_text("✍️ Введите текст рассылки для <b>всех</b> (поддерживается HTML):", reply_markup=kb.as_markup())


@router.message(AdminState.broadcast_city)
async def msg_bc_city(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    city = (message.text or "").strip().lower()
    await state.update_data(bc_city=city)
    await state.set_state(AdminState.broadcast_text)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    await message.answer(f"✍️ Введите текст рассылки для города <b>{html.escape(city.title())}</b>:", reply_markup=kb.as_markup())


@router.message(AdminState.broadcast_text)
async def msg_admin_broadcast(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    data = await state.get_data()
    text = message.html_text
    await state.clear()
    user_ids = await db.get_all_user_ids(city_lower=data.get("bc_city"))
    sent = 0
    for uid in user_ids:
        msg = await send_expiring_message(message.bot, uid, text)
        if msg:
            sent += 1
        await asyncio.sleep(0.05)
    await message.answer(f"✅ Рассылка завершена. Доставлено: <b>{sent}</b> из {len(user_ids)}.")


@router.callback_query(F.data == "admin_ads")
async def cb_admin_ads(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer()
    ads = await db.get_all_ads()
    kb = InlineKeyboardBuilder()
    lines = ["🏪 <b>Нативная реклама в мэтчах:</b>\n"]
    if not ads:
        lines.append("Пока нет активных рекламных блоков.")
    for ad in ads:
        lines.append(f"• #{ad['id']} [{ad['city_lower']} / {ad['category_code']}]: {html.escape(ad['ad_text'][:60])}")
        kb.button(text=f"🗑 Удалить #{ad['id']}", callback_data=f"del_ad:{ad['id']}")
    kb.button(text="➕ Добавить рекламу", callback_data="add_ad_start")
    kb.button(text="⬅️ Назад", callback_data="admin_panel")
    kb.adjust(1)
    await call.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("del_ad:"))
async def cb_del_ad(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await db.delete_ad(int(call.data.split(":")[1]))
    await call.answer("Реклама удалена.")
    await cb_admin_ads(call)


@router.callback_query(F.data == "add_ad_start")
async def cb_add_ad_start(call: CallbackQuery, state: FSMContext) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.ad_city)
    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    await call.message.edit_text(
        "🏙 Введите город для рекламы (например: <code>воткинск</code>) или <code>all</code> для всех городов:",
        reply_markup=kb.as_markup(),
    )


@router.message(AdminState.ad_city)
async def msg_ad_city(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    await state.update_data(ad_city=(message.text or "all").strip().lower())
    await state.set_state(AdminState.ad_category)
    codes = ", ".join([code for _, code in CATEGORIES])
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    await message.answer(
        f"📂 Введите код категории (<code>{codes}</code>) или <code>all</code> для всех категорий:",
        reply_markup=kb.as_markup(),
    )


@router.message(AdminState.ad_category)
async def msg_ad_cat(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    await state.update_data(ad_category=(message.text or "all").strip().lower())
    await state.set_state(AdminState.ad_text)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    await message.answer(
        "✍️ Введите текст рекламы (поддерживаются ссылки HTML).\n"
        "<i>Пример: Кстати, в баре «Хмель» сегодня скидка 15% по промокоду ДВИЖ!</i>",
        reply_markup=kb.as_markup(),
    )


@router.message(AdminState.ad_text)
async def msg_ad_text(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    data = await state.get_data()
    await db.add_ad(data["ad_city"], data["ad_category"], message.html_text)
    await state.clear()
    await message.answer("✅ Рекламный блок добавлен! Он будет показываться при совпадениях.")


@router.callback_query(F.data.startswith("admin_ban:"))
async def cb_admin_ban(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    target_id = int(call.data.split(":")[1])
    await db.set_ban(target_id, 1)
    await call.answer(f"Пользователь {target_id} заблокирован.", show_alert=True)
    await safe_delete(call.message)


# ================== ЗАЩИТА ЧАТА ОТ МУСОРА ==================
@router.message()
async def delete_unhandled_spam(message: Message) -> None:
    await safe_delete(message)


# ================== ФОНОВЫЕ ЗАДАЧИ ==================
async def cleanup_loop(bot: Bot) -> None:
    while True:
        try:
            closed = await db.deactivate_expired_events()
            if closed:
                logging.info("Деактивировано просроченных движей: %s", closed)

            due = await db.get_due_deletions(limit=100)
            if due:
                done_ids = []
                for item in due:
                    try:
                        await bot.delete_message(item["chat_id"], item["message_id"])
                    except (TelegramBadRequest, TelegramForbiddenError):
                        pass
                    except TelegramRetryAfter as e:
                        await asyncio.sleep(e.retry_after + 0.5)
                    done_ids.append(item["id"])
                    await asyncio.sleep(0.03)
                await db.remove_scheduled_deletions(done_ids)
        except Exception as e:
            logging.error("Ошибка фоновой очистки: %s", e)
        await asyncio.sleep(60)


async def auto_refresh_loop(bot: Bot) -> None:
    await asyncio.sleep(3)
    while True:
        try:
            users = await db.get_users_on_main_menu()
            for u in users:
                try:
                    text, kb = await build_main_menu_payload(u)
                    await bot.edit_message_text(
                        chat_id=u["user_id"],
                        message_id=u["ui_msg_id"],
                        text=text,
                        reply_markup=kb,
                    )
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 0.5)
                except TelegramBadRequest as e:
                    if "message is not modified" not in str(e).lower():
                        await db.set_user_ui(u["user_id"], 0, 0)
                except TelegramForbiddenError:
                    await db.set_user_ui(u["user_id"], 0, 0)
                await asyncio.sleep(0.05)
        except Exception as e:
            logging.error("Ошибка автообновления меню: %s", e)
        await asyncio.sleep(AUTO_REFRESH_INTERVAL)


# ================== ЗАПУСК ==================
async def main() -> None:
    global BOT_USERNAME
    if not BOT_TOKEN:
        logging.error("Не задана переменная окружения BOT_TOKEN! Укажите её в настройках bothost.ru.")
        sys.exit(1)

    await db.init_db()
    logging.info("Файл базы данных: %s", db.DB_PATH)

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""

    dp = Dispatcher()
    guard = GuardMiddleware()
    dp.message.middleware(guard)
    dp.callback_query.middleware(guard)
    dp.include_router(router)

    await bot.set_my_commands([
        BotCommand(command="start", description="🏠 Открыть главное меню"),
    ])

    webapp_runner = await webapp_server.start_webapp_server(
        bot=bot,
        bot_token=BOT_TOKEN,
        notify_radar_fn=notify_radar,
        send_response_fn=_send_response_to_author,
        send_expiring_fn=send_expiring_message,
    )
    if WEBAPP_URL:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🔥 Свой Движ", web_app=WebAppInfo(url=WEBAPP_URL))
        )

    asyncio.create_task(cleanup_loop(bot))
    asyncio.create_task(auto_refresh_loop(bot))

    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Бот @%s («Свой Движ») запущен! Админы: %s", BOT_USERNAME, ADMIN_IDS)
    try:
        await dp.start_polling(bot)
    finally:
        await webapp_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())