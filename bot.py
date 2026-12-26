import asyncio
import html
import logging
import os
import random
import sys
import time
from typing import Any, Awaitable, Callable, Dict, Optional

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
    MenuButtonWebApp,
    Message,
    ReplyKeyboardRemove,
    TelegramObject,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db
import webapp_server

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
_admin_env = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = {int(x.strip()) for x in _admin_env.split(",") if x.strip().isdigit()}

VIP_PRICE_RUB = int(os.getenv("VIP_PRICE_RUB", "199"))
DAYPASS_PRICE_RUB = int(os.getenv("DAYPASS_PRICE_RUB", "49"))
BOOST_PRICE_RUB = int(os.getenv("BOOST_PRICE_RUB", "69"))
MEGA_PRICE_RUB = int(os.getenv("MEGA_PRICE_RUB", "99"))
SUPER_PRICE_RUB = int(os.getenv("SUPER_PRICE_RUB", "39"))

PAY_DETAILS = os.getenv(
    "PAY_DETAILS",
    "СБП: +7 (999) 000-00-00 (укажите реквизиты в ENV PAY_DETAILS)",
)

AUTO_DELETE_TTL = 86400
MSG_COOLDOWN = 0.8
CALLBACK_COOLDOWN = 0.5

ITEM_TITLES = {
    "vip": "👑 VIP-статус (30 дней)",
    "daypass": "⚡ Дневной пропуск (24 часа)",
    "boost": "🚀 Буст движа в ТОП (24 часа)",
    "mega": "📣 Мегафон на город + ТОП (24ч)",
    "super": "💌 Супер-отклик с сообщением",
}

ICEBREAKERS = [
    "Какой самый спонтанный поступок был за последний год?",
    "Если бы сегодня был идеальный вечер без бюджета — куда бы поехали?",
    "Топ-1 место в городе, которое ты советуешь всем знакомым?",
    "Кофе, чай или что покрепче — что спасает после долгого дня?",
    "Какой трек сейчас стоит на повторе?",
    "Во сколько обычно просыпается желание куда-то выбраться?",
]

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

BOT_USERNAME = ""
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
router = Router()


class GuardMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._last_msg: Dict[int, float] = {}
        self._last_cb: Dict[int, float] = {}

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
        if uid not in ADMIN_IDS and await db.is_user_banned(uid):
            if isinstance(event, CallbackQuery):
                await event.answer("⛔ Ваш аккаунт заблокирован.", show_alert=True)
            elif isinstance(event, Message):
                await safe_delete(event)
            return

        if isinstance(event, Message):
            if now - self._last_msg.get(uid, 0.0) < MSG_COOLDOWN:
                return
            self._last_msg[uid] = now
        elif isinstance(event, CallbackQuery):
            if now - self._last_cb.get(uid, 0.0) < CALLBACK_COOLDOWN:
                await event.answer()
                return
            self._last_cb[uid] = now

        return await handler(event, data)


class AdminState(StatesGroup):
    broadcast_city = State()
    broadcast_text = State()
    ad_city = State()
    ad_category = State()
    ad_text = State()


async def safe_delete(message: Optional[Message]) -> None:
    if not message:
        return
    try:
        await message.delete()
    except (TelegramBadRequest, TelegramForbiddenError):
        pass


async def send_expiring_message(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    photo_id: Optional[str] = None,
    ttl: int = AUTO_DELETE_TTL,
) -> Optional[Message]:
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


def launch_kb(user_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if WEBAPP_URL:
        kb.button(text="📱 Открыть «Свой Движ»", web_app=WebAppInfo(url=WEBAPP_URL))
    if user_id in ADMIN_IDS:
        kb.button(text="⚙️ Админ-панель", callback_data="admin_panel")
    kb.adjust(1)
    return kb.as_markup()


async def send_launch_card(bot: Bot, chat_id: int, user_id: int) -> None:
    stats = await db.get_stats()
    user = await db.get_user(user_id)
    city_line = ""
    if user:
        c_stats = await db.get_stats(user["city_lower"])
        city_line = f"📍 <b>{html.escape(user['city'])}</b>: <b>{c_stats['city_events']}</b> активных движей\n"

    text = (
        "🔥 <b>Свой Движ</b>\n"
        "━━━━━━━━━━━━━━\n"
        f"{city_line}"
        f"👥 Участников: <b>{stats['total_users']}</b> • ⚡ Движей: <b>{stats['total_events']}</b>\n\n"
        "Лента, создание движей, профиль, рефералы и VIP работают в мини-приложении. "
        "Сюда приходят уведомления об откликах, мэтчах и радаре."
    )
    await bot.send_message(chat_id, text, reply_markup=launch_kb(user_id))


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    if message.from_user.username:
        await db.sync_username(message.from_user.id, message.from_user.username)
    clear_rm = await message.answer(" ", reply_markup=ReplyKeyboardRemove())
    await safe_delete(clear_rm)
    await send_launch_card(message.bot, message.chat.id, message.from_user.id)


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        await send_launch_card(message.bot, message.chat.id, message.from_user.id)
        return
    await state.clear()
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
    pending = await db.get_pending_payments()
    top_cities = await db.get_active_cities(limit=5)
    cities_str = "\n".join(f"• {html.escape(c)}: {cnt}" for c, cnt in top_cities) or "Пока пусто"

    text = (
        "⚙️ <b>Админ-панель • Свой Движ</b>\n"
        "━━━━━━━━━━━━━━\n"
        f"👥 Пользователей: <b>{stats['total_users']}</b>\n"
        f"🔥 Активных движей: <b>{stats['total_events']}</b>\n"
        f"💳 Заявок СБП: <b>{len(pending)}</b>\n\n"
        f"<b>Топ городов:</b>\n{cities_str}"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text=f"💳 Заявки на оплату ({len(pending)})", callback_data="admin_payments")
    kb.button(text="📢 Рассылка", callback_data="admin_broadcast")
    kb.button(text="🏪 Реклама в мэтчах", callback_data="admin_ads")
    kb.button(text="💾 Бэкап БД (.db)", callback_data="admin_backup")
    if WEBAPP_URL:
        kb.button(text="📱 Открыть приложение", web_app=WebAppInfo(url=WEBAPP_URL))
    kb.adjust(1)

    if old_msg and old_msg.text:
        try:
            await old_msg.edit_text(text, reply_markup=kb.as_markup())
            return
        except TelegramBadRequest:
            pass
    await bot.send_message(chat_id, text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "admin_payments")
async def cb_admin_payments(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer()
    pending = await db.get_pending_payments()
    if not pending:
        kb = InlineKeyboardBuilder()
        kb.button(text="⬅️ Назад", callback_data="admin_panel")
        await call.message.edit_text("💳 Ожидающих заявок нет.", reply_markup=kb.as_markup())
        return

    for pay in pending:
        title = ITEM_TITLES.get(pay["item_type"], pay["item_type"])
        uname = f"@{html.escape(pay['username'])}" if pay.get("username") else "без ника"
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Подтвердить", callback_data=f"adm_pay_ok:{pay['id']}")
        kb.button(text="❌ Отклонить", callback_data=f"adm_pay_no:{pay['id']}")
        kb.adjust(2)
        await send_expiring_message(
            call.bot,
            call.message.chat.id,
            f"💳 <b>Заявка #{pay['id']}</b> • <b>{pay['amount_rub']} ₽</b>\n"
            f"{html.escape(pay.get('name') or 'Юзер')} ({uname}, <code>{pay['user_id']}</code>)\n"
            f"Услуга: <b>{title}</b>",
            reply_markup=kb.as_markup(),
        )


async def fulfill_paid_item(bot: Bot, user_id: int, item_type: str, target_id: int, extra_text: str = "") -> None:
    if item_type == "vip":
        until = await db.grant_vip(user_id, days=30)
        date_str = time.strftime("%d.%m.%Y", time.localtime(until))
        await send_expiring_message(bot, user_id, f"👑 <b>VIP активирован до {date_str}!</b>", reply_markup=launch_kb(user_id))
    elif item_type == "daypass":
        await db.grant_day_pass(user_id, hours=24)
        await send_expiring_message(bot, user_id, "⚡ <b>Дневной пропуск (24ч) активирован!</b>", reply_markup=launch_kb(user_id))
    elif item_type == "boost":
        await db.boost_event(target_id, hours=24)
        await send_expiring_message(bot, user_id, "🚀 <b>Движ поднят в ТОП на 24 часа!</b>", reply_markup=launch_kb(user_id))
    elif item_type == "mega":
        sent = await fire_megaphone(bot, target_id)
        await send_expiring_message(
            bot, user_id, f"📣 <b>Мегафон запущен!</b> Уведомлено участников: <b>{sent}</b>.", reply_markup=launch_kb(user_id)
        )
    elif item_type == "super":
        ev = await db.get_event_by_id(target_id)
        responder = await db.get_user(user_id)
        if ev and responder and ev["is_active"]:
            resp_id = await db.add_response(target_id, user_id, is_super=1, message_text=extra_text)
            if resp_id:
                await _send_response_to_author(bot, ev, responder, resp_id, is_super=True, custom_text=extra_text)
                await send_expiring_message(bot, user_id, "⚡💌 <b>Супер-отклик доставлен автору!</b>", reply_markup=launch_kb(user_id))


@router.callback_query(F.data.startswith("adm_pay_ok:"))
async def cb_admin_pay_ok(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    pay_id = int(call.data.split(":")[1])
    pay = await db.get_payment_request(pay_id)
    if not pay or pay["status"] != "pending":
        await call.answer("Уже обработано", show_alert=True)
        return
    await db.update_payment_status(pay_id, "approved")
    await fulfill_paid_item(call.bot, pay["user_id"], pay["item_type"], pay["target_id"], pay.get("extra_text", ""))
    await call.answer("✅ Выдано")
    try:
        await call.message.edit_text(f"✅ Заявка #{pay_id} одобрена ({pay['amount_rub']} ₽).")
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("adm_pay_no:"))
async def cb_admin_pay_no(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    pay_id = int(call.data.split(":")[1])
    pay = await db.get_payment_request(pay_id)
    if not pay or pay["status"] != "pending":
        await call.answer("Уже обработано", show_alert=True)
        return
    await db.update_payment_status(pay_id, "rejected")
    await send_expiring_message(call.bot, pay["user_id"], f"❌ Заявка на оплату #{pay_id} отклонена.")
    await call.answer("❌ Отклонено")
    try:
        await call.message.edit_text(f"❌ Заявка #{pay_id} отклонена.")
    except TelegramBadRequest:
        pass


@router.callback_query(F.data == "admin_backup")
async def cb_admin_backup(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer("Отправляю...")
    if os.path.exists(db.DB_PATH):
        await call.message.answer_document(FSInputFile(db.DB_PATH), caption=f"💾 БД ({time.strftime('%d.%m.%Y %H:%M')})")


@router.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(call: CallbackQuery, state: FSMContext) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.broadcast_city)
    await call.answer()
    kb = InlineKeyboardBuilder()
    kb.button(text="🌍 Всем", callback_data="bc_all")
    kb.button(text="❌ Отмена", callback_data="admin_panel")
    kb.adjust(1)
    await call.message.edit_text("📢 Выберите «Всем» или введите город:", reply_markup=kb.as_markup())


@router.callback_query(AdminState.broadcast_city, F.data == "bc_all")
async def cb_bc_all(call: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(bc_city=None)
    await state.set_state(AdminState.broadcast_text)
    await call.answer()
    await call.message.edit_text("✍️ Введите текст рассылки (HTML):")


@router.message(AdminState.broadcast_city)
async def msg_bc_city(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    city = (message.text or "").strip().lower()
    await state.update_data(bc_city=city)
    await state.set_state(AdminState.broadcast_text)
    await message.answer(f"✍️ Введите текст рассылки для города <b>{html.escape(city.title())}</b>:")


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
        if await send_expiring_message(message.bot, uid, text):
            sent += 1
        await asyncio.sleep(0.05)
    await message.answer(f"✅ Доставлено: <b>{sent}</b> из {len(user_ids)}.", reply_markup=launch_kb(message.from_user.id))


@router.callback_query(F.data == "admin_ads")
async def cb_admin_ads(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await call.answer()
    ads = await db.get_all_ads()
    kb = InlineKeyboardBuilder()
    lines = ["🏪 <b>Реклама в мэтчах:</b>"]
    for ad in ads:
        lines.append(f"• #{ad['id']} [{ad['city_lower']}/{ad['category_code']}]: {html.escape(ad['ad_text'][:50])}")
        kb.button(text=f"🗑 #{ad['id']}", callback_data=f"del_ad:{ad['id']}")
    kb.button(text="➕ Добавить", callback_data="add_ad_start")
    kb.button(text="⬅️ Назад", callback_data="admin_panel")
    kb.adjust(1)
    await call.message.edit_text("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("del_ad:"))
async def cb_del_ad(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await db.delete_ad(int(call.data.split(":")[1]))
    await call.answer("Удалено")
    await cb_admin_ads(call)


@router.callback_query(F.data == "add_ad_start")
async def cb_add_ad_start(call: CallbackQuery, state: FSMContext) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminState.ad_city)
    await call.answer()
    await call.message.edit_text("🏙 Город (например: <code>воткинск</code>) или <code>all</code>:")


@router.message(AdminState.ad_city)
async def msg_ad_city(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    await state.update_data(ad_city=(message.text or "all").strip().lower())
    await state.set_state(AdminState.ad_category)
    codes = ", ".join(c for _, c in CATEGORIES)
    await message.answer(f"📂 Код категории (<code>{codes}</code>) или <code>all</code>:")


@router.message(AdminState.ad_category)
async def msg_ad_cat(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    await state.update_data(ad_category=(message.text or "all").strip().lower())
    await state.set_state(AdminState.ad_text)
    await message.answer("✍️ Текст рекламы (HTML):")


@router.message(AdminState.ad_text)
async def msg_ad_text(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in ADMIN_IDS:
        return
    data = await state.get_data()
    await db.add_ad(data["ad_city"], data["ad_category"], message.html_text)
    await state.clear()
    await message.answer("✅ Реклама добавлена.", reply_markup=launch_kb(message.from_user.id))


@router.callback_query(F.data.startswith("admin_ban:"))
async def cb_admin_ban(call: CallbackQuery) -> None:
    if call.from_user.id not in ADMIN_IDS:
        return
    target_id = int(call.data.split(":")[1])
    await db.set_ban(target_id, 1)
    await call.answer("Забанен", show_alert=True)
    await safe_delete(call.message)


# ================== УВЕДОМЛЕНИЯ (РАДАР, МЕГАФОН, ОТКЛИКИ, МЭТЧИ) ==================
async def notify_radar(bot: Bot, city: str, event_id: int, author_id: int, category: str) -> None:
    subscribers = await db.get_radar_subscribers(city.lower(), exclude_user_id=author_id)
    kb = launch_kb(0)
    text = f"🔔 <b>Новый движ в городе {html.escape(city)}!</b>\n{html.escape(category)} — откройте приложение."
    for uid in subscribers:
        await send_expiring_message(bot, uid, text, reply_markup=launch_kb(uid) if WEBAPP_URL else kb)
        await asyncio.sleep(0.05)


async def fire_megaphone(bot: Bot, event_id: int) -> int:
    ev = await db.get_event_by_id(event_id)
    if not ev:
        return 0
    await db.boost_event(event_id, hours=24)
    recipients = await db.get_city_users_for_megaphone(ev["city_lower"], exclude_user_id=ev["author_id"])
    text = (
        f"📣 <b>МЕГАФОН • {html.escape(ev['city'])}!</b>\n"
        f"<b>{html.escape(ev['category'])}</b> | {html.escape(ev['format_type'])}\n"
        f"💬 <i>«{html.escape(ev['description'])}»</i>\n"
        f"👤 <b>{html.escape(ev['name'])}, {ev['age']}</b>"
    )
    sent = 0
    for uid in recipients:
        if await send_expiring_message(bot, uid, text, reply_markup=launch_kb(uid)):
            sent += 1
        await asyncio.sleep(0.05)
    return sent


async def _send_response_to_author(
    bot: Bot,
    event: dict[str, Any],
    responder: dict[str, Any],
    response_id: int,
    is_super: bool = False,
    custom_text: str = "",
) -> None:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять и открыть чат", callback_data=f"resp_ok:{response_id}")
    kb.button(text="❌ Отклонить", callback_data=f"resp_no:{response_id}")
    kb.adjust(1)

    header = "⚡💌 <b>СУПЕР-ОТКЛИК!</b>" if is_super else "📩 <b>Новый отклик на движ!</b>"
    bio_line = f"\n📝 <i>«{html.escape(responder['bio'])}»</i>" if responder.get("bio") else ""
    msg_line = f"\n💬 <i>«{html.escape(custom_text)}»</i>" if custom_text else ""

    caption = (
        f"{header}\n"
        f"План: <b>{html.escape(event['category'])}</b> ({html.escape(event['city'])})\n"
        f"👤 <b>{html.escape(responder['name'])}, {responder['age']}</b> из {html.escape(responder['city'])}"
        f"{bio_line}{msg_line}"
    )
    await send_expiring_message(bot, event["author_id"], caption, reply_markup=kb.as_markup(), photo_id=responder.get("photo_id") or None)


async def notify_payment_request(bot: Bot, payment_id: int, user_id: int, item_type: str, amount_rub: int) -> None:
    user = await db.get_user(user_id)
    uname = f"@{html.escape(user['username'])}" if user and user.get("username") else "без ника"
    title = ITEM_TITLES.get(item_type, item_type)
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data=f"adm_pay_ok:{payment_id}")
    kb.button(text="❌ Отклонить", callback_data=f"adm_pay_no:{payment_id}")
    kb.adjust(2)
    text = (
        f"💳 <b>Заявка СБП #{payment_id}</b>\n"
        f"От: <b>{html.escape(user['name']) if user else 'Юзер'}</b> ({uname}, <code>{user_id}</code>)\n"
        f"Услуга: <b>{title}</b> • <b>{amount_rub} ₽</b>\n"
        f"Реквизиты: <code>{html.escape(PAY_DETAILS)}</code>"
    )
    for admin_id in ADMIN_IDS:
        await send_expiring_message(bot, admin_id, text, reply_markup=kb.as_markup())


async def notify_report(bot: Bot, reporter_id: int, target_user_id: int, event_id: int, total_reports: int) -> None:
    if total_reports < 2:
        return
    target = await db.get_user(target_user_id)
    ev = await db.get_event_by_id(event_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="⛔ Забанить", callback_data=f"admin_ban:{target_user_id}")
    text = (
        f"⚠️ <b>Жалобы: {total_reports}</b>\n"
        f"Автор: <code>{target_user_id}</code> (@{html.escape(target['username']) if target else '?'})\n"
        f"Движ: <i>{html.escape(ev['description']) if ev else ''}</i>"
    )
    for admin_id in ADMIN_IDS:
        await send_expiring_message(bot, admin_id, text, reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("resp_ok:"))
async def cb_accept_response(call: CallbackQuery) -> None:
    resp_id = int(call.data.split(":")[1])
    resp = await db.get_response_details(resp_id)
    if not resp or resp["status"] != "pending":
        await call.answer("Уже обработано", show_alert=True)
        await safe_delete(call.message)
        return

    await db.update_response_status(resp_id, "accepted")
    author = await db.get_user(resp["author_id"])
    responder = await db.get_user(resp["responder_id"])
    icebreaker = random.choice(ICEBREAKERS)
    ad_text = await db.get_matching_ad(resp["city_lower"], resp["category_code"])
    ad_block = f"\n\n🎁 <i>{ad_text}</i>" if ad_text else ""

    await call.answer("Контакт открыт!")
    await safe_delete(call.message)

    kb_a = InlineKeyboardBuilder()
    kb_a.button(text=f"💬 Написать {responder['name']}", url=f"https://t.me/{responder['username']}")
    await send_expiring_message(
        call.bot,
        author["user_id"],
        f"🎉 <b>Взаимно!</b>\nДвиж: <b>{html.escape(resp['category'])}</b>\n"
        f"Собеседник: <b>{html.escape(responder['name'])}, {responder['age']}</b> (@{html.escape(responder['username'])})\n"
        f"💡 <i>{icebreaker}</i>{ad_block}",
        reply_markup=kb_a.as_markup(),
    )

    kb_r = InlineKeyboardBuilder()
    kb_r.button(text=f"💬 Написать {author['name']}", url=f"https://t.me/{author['username']}")
    await send_expiring_message(
        call.bot,
        responder["user_id"],
        f"🎉 <b>Отклик принят!</b>\nДвиж: <b>{html.escape(resp['category'])}</b> ({html.escape(resp['city'])})\n"
        f"Организатор: <b>{html.escape(author['name'])}, {author['age']}</b> (@{html.escape(author['username'])})\n"
        f"💡 <i>{icebreaker}</i>{ad_block}",
        reply_markup=kb_r.as_markup(),
    )


@router.callback_query(F.data.startswith("resp_no:"))
async def cb_decline_response(call: CallbackQuery) -> None:
    resp_id = int(call.data.split(":")[1])
    await db.update_response_status(resp_id, "declined")
    await call.answer("Отклонено")
    await safe_delete(call.message)


@router.callback_query(F.data.startswith("respect:"))
async def cb_respect(call: CallbackQuery) -> None:
    target_id = int(call.data.split(":")[1])
    if target_id != call.from_user.id:
        await db.add_karma(target_id, 1)
    await call.answer("👍 Респект отправлен!")
    await safe_delete(call.message)


@router.message()
async def fallback_msg(message: Message) -> None:
    await send_launch_card(message.bot, message.chat.id, message.from_user.id)


async def cleanup_loop(bot: Bot) -> None:
    while True:
        try:
            await db.deactivate_expired_events()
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
            logging.error("Ошибка очистки: %s", e)
        await asyncio.sleep(60)


async def main() -> None:
    global BOT_USERNAME
    if not BOT_TOKEN:
        logging.error("Не задан BOT_TOKEN!")
        sys.exit(1)

    await db.init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""

    dp = Dispatcher()
    guard = GuardMiddleware()
    dp.message.middleware(guard)
    dp.callback_query.middleware(guard)
    dp.include_router(router)

    commands = [BotCommand(command="start", description="📱 Открыть «Свой Движ»")]
    await bot.set_my_commands(commands)

    webapp_runner = await webapp_server.start_webapp_server(
        bot=bot,
        bot_token=BOT_TOKEN,
        pay_details=PAY_DETAILS,
        prices_rub={
            "vip": VIP_PRICE_RUB,
            "daypass": DAYPASS_PRICE_RUB,
            "boost": BOOST_PRICE_RUB,
            "mega": MEGA_PRICE_RUB,
            "super": SUPER_PRICE_RUB,
        },
        notify_radar_fn=notify_radar,
        send_response_fn=_send_response_to_author,
        send_expiring_fn=send_expiring_message,
        notify_payment_fn=notify_payment_request,
        notify_report_fn=notify_report,
    )
    if WEBAPP_URL:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🔥 Свой Движ", web_app=WebAppInfo(url=WEBAPP_URL))
        )

    asyncio.create_task(cleanup_loop(bot))
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Бот @%s запущен (режим уведомлений + Mini App).", BOT_USERNAME)
    try:
        await dp.start_polling(bot)
    finally:
        await webapp_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
