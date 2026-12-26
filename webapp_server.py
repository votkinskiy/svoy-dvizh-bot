import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import os
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db

WEBAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")

CATEGORIES = [
    ("💘 Знакомства", "dating"),
    ("🍺 Пивко", "beer"),
    ("🎬 Кино", "cinema"),
    ("🚗 Покатушки", "car"),
    ("💨 Кальян", "hookah"),
    ("☕ Кофе", "coffee"),
    ("🍕 Еда", "food"),
    ("🎮 Игры", "game"),
    ("🚶 Прогулка", "walk"),
]

FULL_CATEGORY_MAP = {
    "dating": "💘 Знакомства (поиск пары)",
    "beer": "🍺 Попить пивка",
    "cinema": "🎬 Кино (последний ряд 👀)",
    "car": "🚗 Покататься под музон",
    "hookah": "💨 Подымить кальян",
    "coffee": "☕ Кофе и посплетничать",
    "food": "🍕 Ночной дожор",
    "game": "🎮 Потащить катку",
    "walk": "🚶 Просто пошататься",
}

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

FREE_DAILY_RESPONSES = 7
FREE_MAX_EVENTS = 2
VIP_MAX_EVENTS = 5

# Простой кэш аватарок в памяти: user_id -> (bytes, timestamp)
_AVATAR_CACHE: dict[int, tuple[bytes, float]] = {}
_AVATAR_TTL = 3600.0


def verify_init_data(init_data: str, bot_token: str) -> Optional[dict[str, Any]]:
    """Проверяет криптографическую подпись Telegram WebApp initData."""
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        user_raw = parsed.get("user")
        if not user_raw:
            return None
        return json.loads(user_raw)
    except Exception:
        return None


def format_time_left(expires_at: int) -> str:
    left = max(0, expires_at - int(time.time()))
    hours = left // 3600
    minutes = (left % 3600) // 60
    return f"{hours} ч {minutes} мин" if hours > 0 else f"{minutes} мин"


def _get_tg_user(request: web.Request) -> Optional[dict[str, Any]]:
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    bot_token = request.app["bot_token"]
    return verify_init_data(init_data, bot_token)


async def handle_index(request: web.Request) -> web.StreamResponse:
    index_path = os.path.join(WEBAPP_DIR, "index.html")
    if not os.path.exists(index_path):
        return web.Response(text="webapp/index.html не найден", status=404)
    return web.FileResponse(index_path)


async def handle_me(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "banned"}, status=403)

    tg_username = (tg_user.get("username") or "").strip()
    if tg_username:
        await db.sync_username(uid, tg_username)

    user = await db.get_user(uid)
    now = int(time.time())
    cities_raw = await db.get_active_cities(limit=10)

    return web.json_response({
        "registered": bool(user),
        "has_username": bool(tg_username),
        "tg_first_name": tg_user.get("first_name", ""),
        "tg_username": tg_username,
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "age": user["age"],
            "city": user["city"],
            "bio": user.get("bio", ""),
            "username": user["username"],
            "radar_enabled": bool(user["radar_enabled"]),
            "karma": user.get("karma", 0),
            "referrals_count": user.get("referrals_count", 0),
            "is_vip": user.get("vip_until", 0) > now,
            "has_photo": bool(user.get("photo_id")),
        } if user else None,
        "active_cities": [{"city": c, "count": cnt} for c, cnt in cities_raw],
        "categories": [{"label": lbl, "code": code} for lbl, code in CATEGORIES],
    })


async def handle_register(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    tg_username = (tg_user.get("username") or "").strip()
    if not tg_username:
        return web.json_response(
            {"error": "Сначала укажите @username в настройках Telegram, чтобы вам могли написать после совпадения."},
            status=400,
        )

    body = await request.json()
    name = str(body.get("name", "")).strip()
    city = str(body.get("city", "")).strip()
    bio = str(body.get("bio", "")).strip()
    try:
        age = int(body.get("age", 0))
    except (TypeError, ValueError):
        age = 0

    if not (2 <= len(name) <= 30):
        return web.json_response({"error": "Имя должно быть от 2 до 30 символов."}, status=400)
    if not (16 <= age <= 80):
        return web.json_response({"error": "Возраст должен быть от 16 до 80 лет."}, status=400)
    if not (2 <= len(city) <= 40):
        return web.json_response({"error": "Укажите корректный город (от 2 до 40 символов)."}, status=400)
    if not (5 <= len(bio) <= 200):
        return web.json_response({"error": "Коротко напишите о себе (от 5 до 200 символов)."}, status=400)

    existing = await db.get_user(uid)
    photo_id = existing.get("photo_id", "") if existing else ""

    await db.upsert_user(
        user_id=uid,
        username=tg_username,
        name=name,
        age=age,
        city=city,
        bio=bio,
        photo_id=photo_id,
    )
    return web.json_response({"ok": True})


async def handle_feed(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    user = await db.get_user(uid)
    city = request.query.get("city", "").strip()
    if not city:
        city = user["city"] if user else "Воткинск"
    cat = request.query.get("cat", "all").strip() or "all"

    events = await db.get_feed_events(uid, city, category_code=cat)
    now = int(time.time())

    # Считаем количество по категориям для счётчиков на чипах
    all_city_events = await db.get_feed_events(uid, city, category_code="all") if cat != "all" else events
    cat_counts: dict[str, int] = {"all": len(all_city_events)}
    for ev in all_city_events:
        c = ev.get("category_code", "other")
        cat_counts[c] = cat_counts.get(c, 0) + 1

    items = []
    for ev in events:
        items.append({
            "id": ev["id"],
            "author_id": ev["author_id"],
            "is_mine": ev["author_id"] == uid,
            "category": ev["category"],
            "category_code": ev["category_code"],
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "city": ev["city"],
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "author_name": ev["name"],
            "author_age": ev["age"],
            "author_bio": ev.get("bio", ""),
            "author_vip": ev.get("vip_until", 0) > now,
            "author_karma": ev.get("karma", 0),
            "has_photo": bool(ev.get("photo_id")),
        })

    return web.json_response({
        "city": city.title(),
        "total_in_city": len(all_city_events),
        "cat_counts": cat_counts,
        "events": items,
    })


async def handle_create_event(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    user = await db.get_user(uid)
    if not user:
        return web.json_response({"error": "Сначала заполните профиль."}, status=400)

    is_vip = await db.is_user_vip(uid)
    active = await db.get_user_active_events(uid)
    limit = VIP_MAX_EVENTS if is_vip else FREE_MAX_EVENTS
    if len(active) >= limit:
        return web.json_response(
            {"error": f"Достигнут лимит активных движей ({limit}). Завершите старый в разделе «Мои движи»."},
            status=400,
        )

    body = await request.json()
    cat_code = str(body.get("category_code", "")).strip()
    time_code = str(body.get("time_code", "evening")).strip()
    fmt_code = str(body.get("format_code", "1on1")).strip()
    city = str(body.get("city", "")).strip() or user["city"]
    desc = str(body.get("description", "")).strip()

    if cat_code not in FULL_CATEGORY_MAP:
        return web.json_response({"error": "Выберите категорию."}, status=400)
    if time_code not in TIME_MAP:
        return web.json_response({"error": "Выберите время."}, status=400)
    if fmt_code not in FORMAT_MAP:
        return web.json_response({"error": "Выберите формат."}, status=400)
    if not (5 <= len(desc) <= 200):
        return web.json_response({"error": "Описание должно быть от 5 до 200 символов."}, status=400)

    category_label = FULL_CATEGORY_MAP[cat_code]
    time_label, duration_hours = TIME_MAP[time_code]
    format_label = FORMAT_MAP[fmt_code]

    event_id = await db.create_event(
        author_id=uid,
        category=category_label,
        category_code=cat_code,
        time_label=time_label,
        duration_hours=duration_hours,
        format_type=format_label,
        city=city,
        description=desc,
    )

    bot: Bot = request.app["bot"]
    notify_radar_fn = request.app["notify_radar_fn"]
    asyncio.create_task(notify_radar_fn(bot, city.title(), event_id, uid, category_label))

    return web.json_response({"ok": True, "event_id": event_id})


async def handle_respond(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    tg_username = (tg_user.get("username") or "").strip()
    if not tg_username:
        return web.json_response({"error": "Установите @username в настройках Telegram!"}, status=400)
    await db.sync_username(uid, tg_username)

    responder = await db.get_user(uid)
    if not responder:
        return web.json_response({"error": "Сначала заполните профиль."}, status=400)

    event_id = int(request.match_info["event_id"])
    event = await db.get_event_by_id(event_id)
    if not event or not event["is_active"] or event["expires_at"] <= int(time.time()):
        return web.json_response({"error": "Этот движ уже завершён или устарел."}, status=404)
    if event["author_id"] == uid:
        return web.json_response({"error": "Нельзя откликнуться на свой же движ."}, status=400)

    if not await db.has_unlimited_responses(uid):
        used = await db.count_daily_responses(uid)
        if used >= FREE_DAILY_RESPONSES:
            return web.json_response(
                {"error": f"Дневной лимит ({FREE_DAILY_RESPONSES} откликов) исчерпан. Подключите VIP в боте."},
                status=429,
            )

    response_id = await db.add_response(event_id, uid, is_super=0, message_text="")
    if not response_id:
        return web.json_response({"error": "Вы уже откликались на этот движ."}, status=400)

    bot: Bot = request.app["bot"]
    send_response_fn = request.app["send_response_fn"]
    await send_response_fn(bot, event, responder, response_id, is_super=False)

    return web.json_response({"ok": True})


async def handle_my_events(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    events = await db.get_user_active_events(uid)
    now = int(time.time())
    items = [{
        "id": ev["id"],
        "category": ev["category"],
        "city": ev["city"],
        "time_label": ev["time_label"],
        "time_left": format_time_left(ev["expires_at"]),
        "format_type": ev["format_type"],
        "description": ev["description"],
        "is_boosted": ev.get("boosted_until", 0) > now,
    } for ev in events]
    return web.json_response({"events": items})


async def handle_finish_event(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    ok, ev, participants = await db.finish_event(event_id, uid)
    if not ok:
        return web.json_response({"error": "Движ уже завершён."}, status=404)

    bot: Bot = request.app["bot"]
    send_expiring_fn = request.app["send_expiring_fn"]
    for p_uid in participants:
        kb_p = InlineKeyboardBuilder()
        kb_p.button(text="👍 Респект организатору (+1 карма)", callback_data=f"respect:{uid}")
        asyncio.create_task(send_expiring_fn(
            bot,
            p_uid,
            f"🏁 <b>Движ завершён!</b>\n"
            f"Организатор закрыл встречу: <b>{ev['category']}</b> ({html.escape(ev['city'])}).\n"
            f"Если встреча прошла круто — киньте респект организатору!",
            reply_markup=kb_p.as_markup(),
        ))

    return web.json_response({"ok": True})


async def handle_delete_event(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    ok = await db.delete_event(event_id, uid)
    if not ok:
        return web.json_response({"error": "Движ не найден."}, status=404)
    return web.json_response({"ok": True})


async def handle_toggle_radar(request: web.Request) -> web.Response:
    tg_user = _get_tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    new_val = await db.toggle_radar(uid)
    return web.json_response({"radar_enabled": bool(new_val)})


async def handle_avatar(request: web.Request) -> web.Response:
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.Response(status=404)

    now = time.monotonic()
    cached = _AVATAR_CACHE.get(target_uid)
    if cached and (now - cached[1] < _AVATAR_TTL):
        return web.Response(body=cached[0], content_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})

    user = await db.get_user(target_uid)
    if not user or not user.get("photo_id"):
        return web.Response(status=404)

    try:
        bot: Bot = request.app["bot"]
        tg_file = await bot.get_file(user["photo_id"])
        buf = io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=buf)
        img_bytes = buf.getvalue()
        if len(_AVATAR_CACHE) > 200:
            _AVATAR_CACHE.clear()
        _AVATAR_CACHE[target_uid] = (img_bytes, now)
        return web.Response(body=img_bytes, content_type="image/jpeg", headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        return web.Response(status=404)


async def start_webapp_server(
    bot: Bot,
    bot_token: str,
    notify_radar_fn: Callable,
    send_response_fn: Callable,
    send_expiring_fn: Callable,
) -> web.AppRunner:
    app = web.Application()
    app["bot"] = bot
    app["bot_token"] = bot_token
    app["notify_radar_fn"] = notify_radar_fn
    app["send_response_fn"] = send_response_fn
    app["send_expiring_fn"] = send_expiring_fn

    app.router.add_get("/", handle_index)
    app.router.add_get("/api/me", handle_me)
    app.router.add_post("/api/register", handle_register)
    app.router.add_get("/api/feed", handle_feed)
    app.router.add_post("/api/events", handle_create_event)
    app.router.add_post("/api/events/{event_id}/respond", handle_respond)
    app.router.add_get("/api/my-events", handle_my_events)
    app.router.add_post("/api/events/{event_id}/finish", handle_finish_event)
    app.router.add_delete("/api/events/{event_id}", handle_delete_event)
    app.router.add_post("/api/radar", handle_toggle_radar)
    app.router.add_get("/api/avatar/{user_id}", handle_avatar)

    port = int(os.getenv("WEBAPP_PORT", os.getenv("PORT", "8080")))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info("Telegram Mini App сервер запущен на порту %s", port)
    return runner