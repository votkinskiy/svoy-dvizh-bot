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
ICONS_DIR = os.path.join(WEBAPP_DIR, "icons")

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
    ("💬 Общение", "chat"),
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
    "chat": "💬 Просто пообщаться",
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
REFS_PER_BOOST = 2

RANKS: list[dict[str, Any]] = [
    {"min_events": 0, "title": "Новичок", "icon": "🌱", "color": "#94A3B8", "desc": "Только залетел в движ"},
    {"min_events": 1, "title": "Свой в теме", "icon": "👟", "color": "#60A5FA", "desc": "Первая встреча позади"},
    {"min_events": 3, "title": "Завсегдатай", "icon": "🔥", "color": "#FB923C", "desc": "Знает, куда пойти вечером"},
    {"min_events": 6, "title": "Двигатель города", "icon": "⚡", "color": "#A855F7", "desc": "Собирает народ без проблем"},
    {"min_events": 10, "title": "Душа компании", "icon": "🚀", "color": "#E8488A", "desc": "С тобой любой вечер — огонь"},
    {"min_events": 20, "title": "Звезда района", "icon": "💎", "color": "#22D3EE", "desc": "Тебя уже знают по городу"},
    {"min_events": 35, "title": "Легенда движа", "icon": "👑", "color": "#FACC15", "desc": "Абсолютный авторитет тусовки"},
]


def get_rank_info(completed_events: Any) -> dict[str, Any]:
    count = max(0, int(completed_events or 0))
    idx = 0
    for i, r in enumerate(RANKS):
        if count >= r["min_events"]:
            idx = i
    current = RANKS[idx]
    is_max = idx == len(RANKS) - 1
    if is_max:
        return {
            "level": idx + 1,
            "title": current["title"],
            "icon": current["icon"],
            "color": current["color"],
            "desc": current["desc"],
            "completed": count,
            "min_events": current["min_events"],
            "next_title": None,
            "next_icon": None,
            "next_min": None,
            "remaining": 0,
            "progress_pct": 100,
            "is_max": True,
        }
    nxt = RANKS[idx + 1]
    span = max(1, nxt["min_events"] - current["min_events"])
    done_in_tier = count - current["min_events"]
    pct = max(0, min(100, round((done_in_tier / span) * 100)))
    return {
        "level": idx + 1,
        "title": current["title"],
        "icon": current["icon"],
        "color": current["color"],
        "desc": current["desc"],
        "completed": count,
        "min_events": current["min_events"],
        "next_title": nxt["title"],
        "next_icon": nxt["icon"],
        "next_min": nxt["min_events"],
        "remaining": max(0, nxt["min_events"] - count),
        "progress_pct": pct,
        "is_max": False,
    }

_AVATAR_CACHE: dict[int, tuple[bytes, float]] = {}
_AVATAR_TTL = 3600.0


def verify_init_data(init_data: str, bot_token: str) -> Optional[dict[str, Any]]:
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
        return json.loads(user_raw) if user_raw else None
    except Exception:
        return None


def format_time_left(expires_at: int) -> str:
    left = max(0, expires_at - int(time.time()))
    hours = left // 3600
    minutes = (left % 3600) // 60
    return f"{hours} ч {minutes} мин" if hours > 0 else f"{minutes} мин"


def _tg_user(request: web.Request) -> Optional[dict[str, Any]]:
    return verify_init_data(request.headers.get("X-Telegram-Init-Data", ""), request.app["bot_token"])


async def handle_index(request: web.Request) -> web.StreamResponse:
    index_path = os.path.join(WEBAPP_DIR, "index.html")
    if not os.path.exists(index_path):
        return web.Response(text="webapp/index.html не найден", status=404)
    return web.FileResponse(index_path, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


async def handle_me(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)

    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)

    tg_username = (tg_user.get("username") or "").strip()
    if tg_username:
        await db.sync_username(uid, tg_username)

    user = await db.get_user(uid)
    now = int(time.time())
    cities_raw = await db.get_active_cities(limit=12)
    bot_username = (await request.app["bot"].get_me()).username or ""
    refs = user.get("referrals_count", 0) if user else 0
    completed = int(user.get("completed_events") or 0) if user else 0

    return web.json_response({
        "registered": bool(user),
        "has_username": bool(tg_username),
        "tg_first_name": tg_user.get("first_name", ""),
        "bot_username": bot_username,
        "pay_details": request.app["pay_details"],
        "prices_rub": request.app["prices_rub"],
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "age": user["age"],
            "city": user["city"],
            "bio": user.get("bio", ""),
            "username": user["username"],
            "radar_enabled": bool(user["radar_enabled"]),
            "karma": user.get("karma", 0),
            "completed_events": completed,
            "rank": get_rank_info(completed),
            "referrals_count": refs,
            "free_boosts": user.get("free_boosts", 0),
            "refs_to_boost": REFS_PER_BOOST - (refs % REFS_PER_BOOST),
            "is_vip": user.get("vip_until", 0) > now,
            "has_daypass": user.get("day_pass_until", 0) > now,
            "can_free_super": await db.can_use_vip_free_super(uid),
            "has_photo": bool(user.get("photo_id")),
        } if user else None,
        "active_cities": [{"city": c, "count": cnt} for c, cnt in cities_raw],
        "categories": [{"label": lbl, "code": code} for lbl, code in CATEGORIES],
        "ranks": RANKS,
    })


async def handle_register(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    tg_username = (tg_user.get("username") or "").strip()
    if not tg_username:
        return web.json_response({"error": "Укажите @username в настройках Telegram."}, status=400)

    body = await request.json()
    name = str(body.get("name", "")).strip()
    city = str(body.get("city", "")).strip()
    bio = str(body.get("bio", "")).strip()
    try:
        age = int(body.get("age", 0))
    except (TypeError, ValueError):
        age = 0
    ref_id = int(body.get("referrer_id", 0) or 0)

    if not (2 <= len(name) <= 30):
        return web.json_response({"error": "Имя: от 2 до 30 символов."}, status=400)
    if not (16 <= age <= 80):
        return web.json_response({"error": "Возраст: от 16 до 80."}, status=400)
    if not (2 <= len(city) <= 40):
        return web.json_response({"error": "Город: от 2 до 40 символов."}, status=400)
    if not (5 <= len(bio) <= 200):
        return web.json_response({"error": "О себе: от 5 до 200 символов."}, status=400)

    existing = await db.get_user(uid)
    photo_id = existing.get("photo_id", "") if existing else ""
    await db.upsert_user(uid, tg_username, name, age, city, bio, photo_id=photo_id, referrer_id=ref_id)
    return web.json_response({"ok": True})


async def handle_feed(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    user = await db.get_user(uid)
    city = request.query.get("city", "").strip() or (user["city"] if user else "Воткинск")
    cat = request.query.get("cat", "all").strip() or "all"

    events = await db.get_feed_events(uid, city, category_code=cat)
    all_events = await db.get_feed_events(uid, city, category_code="all") if cat != "all" else events
    now = int(time.time())
    cat_counts: dict[str, int] = {"all": len(all_events)}
    for ev in all_events:
        c = ev.get("category_code", "other")
        cat_counts[c] = cat_counts.get(c, 0) + 1

    items = [{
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
        "author_vip": ev.get("vip_until", 0) > now,
        "author_karma": ev.get("karma", 0),
        "author_completed_events": int(ev.get("completed_events") or 0),
        "author_rank": get_rank_info(ev.get("completed_events")),
        "has_photo": bool(ev.get("photo_id")),
    } for ev in events]

    return web.json_response({"city": city.title(), "total_in_city": len(all_events), "cat_counts": cat_counts, "events": items})


async def handle_roulette(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    user = await db.get_user(uid)
    ev = await db.get_random_event(uid, city_query=user["city"] if user else None)
    if not ev:
        return web.json_response({"event": None})
    now = int(time.time())
    return web.json_response({
        "event": {
            "id": ev["id"],
            "author_id": ev["author_id"],
            "is_mine": ev["author_id"] == uid,
            "category": ev["category"],
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "city": ev["city"],
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "author_name": ev["name"],
            "author_age": ev["age"],
            "author_vip": ev.get("vip_until", 0) > now,
            "author_karma": ev.get("karma", 0),
            "author_completed_events": int(ev.get("completed_events") or 0),
            "author_rank": get_rank_info(ev.get("completed_events")),
            "has_photo": bool(ev.get("photo_id")),
        }
    })


async def handle_create_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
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
        return web.json_response({"error": f"Лимит активных движей: {limit}."}, status=400)

    body = await request.json()
    cat_code = str(body.get("category_code", "")).strip()
    time_code = str(body.get("time_code", "evening")).strip()
    fmt_code = str(body.get("format_code", "1on1")).strip()
    city = str(body.get("city", "")).strip() or user["city"]
    desc = str(body.get("description", "")).strip()

    if cat_code not in FULL_CATEGORY_MAP or time_code not in TIME_MAP or fmt_code not in FORMAT_MAP:
        return web.json_response({"error": "Некорректные параметры движа."}, status=400)
    if not (5 <= len(desc) <= 200):
        return web.json_response({"error": "Описание: от 5 до 200 символов."}, status=400)

    category_label = FULL_CATEGORY_MAP[cat_code]
    time_label, duration_hours = TIME_MAP[time_code]
    event_id = await db.create_event(uid, category_label, cat_code, time_label, duration_hours, FORMAT_MAP[fmt_code], city, desc)
    asyncio.create_task(request.app["notify_radar_fn"](request.app["bot"], city.title(), event_id, uid, category_label))
    return web.json_response({"ok": True, "event_id": event_id})


async def handle_respond(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    tg_username = (tg_user.get("username") or "").strip()
    if not tg_username:
        return web.json_response({"error": "Укажите @username в настройках Telegram."}, status=400)
    await db.sync_username(uid, tg_username)

    responder = await db.get_user(uid)
    if not responder:
        return web.json_response({"error": "Заполните профиль."}, status=400)

    event_id = int(request.match_info["event_id"])
    event = await db.get_event_by_id(event_id)
    if not event or not event["is_active"] or event["expires_at"] <= int(time.time()):
        return web.json_response({"error": "Движ уже закрыт."}, status=404)
    if event["author_id"] == uid:
        return web.json_response({"error": "Нельзя откликнуться на свой движ."}, status=400)

    body = await request.json() if request.content_length else {}
    custom_text = str(body.get("message", "")).strip()
    is_super = 1 if custom_text else 0

    if is_super:
        if await db.can_use_vip_free_super(uid):
            await db.mark_vip_free_super_used(uid)
        else:
            return web.json_response({"need_payment": "super", "amount_rub": request.app["prices_rub"]["super"]}, status=402)
    else:
        if not await db.has_unlimited_responses(uid):
            if await db.count_daily_responses(uid) >= FREE_DAILY_RESPONSES:
                return web.json_response({"error": f"Лимит {FREE_DAILY_RESPONSES} откликов/день исчерпан."}, status=429)

    resp_id = await db.add_response(event_id, uid, is_super=is_super, message_text=custom_text)
    if not resp_id:
        return web.json_response({"error": "Вы уже откликались на этот движ."}, status=400)

    await request.app["send_response_fn"](request.app["bot"], event, responder, resp_id, is_super=bool(is_super), custom_text=custom_text)
    return web.json_response({"ok": True})


async def handle_report(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    ev = await db.get_event_by_id(event_id)
    if not ev:
        return web.json_response({"error": "Движ не найден."}, status=404)
    total = await db.add_report(uid, ev["author_id"], event_id)
    asyncio.create_task(request.app["notify_report_fn"](request.app["bot"], uid, ev["author_id"], event_id, total))
    return web.json_response({"ok": True})


async def handle_my_events(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    events = await db.get_user_active_events(uid)
    now = int(time.time())
    return web.json_response({
        "events": [{
            "id": ev["id"],
            "category": ev["category"],
            "city": ev["city"],
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
        } for ev in events]
    })


async def handle_update_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    body = await request.json()
    desc = str(body.get("description", "")).strip()
    if not (5 <= len(desc) <= 200):
        return web.json_response({"error": "Описание: от 5 до 200 символов."}, status=400)
    ok = await db.update_event_description(event_id, uid, desc)
    if not ok:
        return web.json_response({"error": "Не удалось обновить."}, status=404)
    return web.json_response({"ok": True})


async def handle_finish_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    author_before = await db.get_user(uid)
    old_rank = get_rank_info(author_before.get("completed_events") if author_before else 0)

    ok, ev, participants = await db.finish_event(event_id, uid)
    if not ok:
        return web.json_response({"error": "Движ уже завершён."}, status=404)

    author_after = await db.get_user(uid)
    new_completed = int(author_after.get("completed_events") or 0) if author_after else old_rank["completed"]
    new_rank = get_rank_info(new_completed)
    leveled_up = new_rank["level"] > old_rank["level"]

    for p_uid in participants:
        p_user = await db.get_user(p_uid)
        p_rank_line = ""
        if p_user:
            p_completed = int(p_user.get("completed_events") or 0)
            p_rank = get_rank_info(p_completed)
            p_prev_rank = get_rank_info(max(0, p_completed - 1))
            if p_rank["level"] > p_prev_rank["level"]:
                p_rank_line = f"\n🎉 <b>Новое звание:</b> {p_rank['icon']} {html.escape(p_rank['title'])} ({p_completed} движ.)!"
            else:
                p_rank_line = f"\n🎖 Звание: {p_rank['icon']} {html.escape(p_rank['title'])} ({p_completed} движ.)"
        kb = InlineKeyboardBuilder()
        kb.button(text="👍 Респект (+1 карма)", callback_data=f"respect:{uid}")
        asyncio.create_task(request.app["send_expiring_fn"](
            request.app["bot"], p_uid,
            f"🏁 <b>Движ завершён!</b> <b>{html.escape(ev['category'])}</b> ({html.escape(ev['city'])}).{p_rank_line}",
            reply_markup=kb.as_markup(),
        ))

    return web.json_response({
        "ok": True,
        "counted": bool(participants),
        "completed_events": new_completed,
        "rank": new_rank,
        "leveled_up": leveled_up,
    })


async def handle_delete_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    if not await db.delete_event(event_id, uid):
        return web.json_response({"error": "Не найдено."}, status=404)
    return web.json_response({"ok": True})


async def handle_use_free_boost(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    if not await db.use_free_boost(uid, event_id, hours=24):
        return web.json_response({"error": "Нет бесплатных бустов."}, status=400)
    return web.json_response({"ok": True})


async def handle_sbp_request(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    body = await request.json()
    item_type = str(body.get("item_type", "")).strip()
    target_id = int(body.get("target_id", 0) or 0)
    extra_text = str(body.get("extra_text", "")).strip()[:120]
    prices = request.app["prices_rub"]
    if item_type not in prices:
        return web.json_response({"error": "Неизвестная услуга."}, status=400)
    amount = prices[item_type]
    pay_id = await db.create_payment_request(uid, item_type, target_id, amount, extra_text)
    asyncio.create_task(request.app["notify_payment_fn"](request.app["bot"], pay_id, uid, item_type, amount))
    return web.json_response({"ok": True, "payment_id": pay_id, "amount_rub": amount, "pay_details": request.app["pay_details"]})


async def handle_toggle_radar(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    new_val = await db.toggle_radar(uid)
    return web.json_response({"radar_enabled": bool(new_val)})



async def handle_users(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)

    if not hasattr(db, "get_all_users"):
        return web.json_response(
            {"error": "Добавьте функцию get_all_users() в database.py"},
            status=501,
        )

    city_filter = request.query.get("city", "").strip()
    search_q = request.query.get("q", "").strip().lower()
    all_users = await db.get_all_users()
    now = int(time.time())

    city_counts: dict[str, int] = {}
    normalized_users = []
    for u in all_users:
        if u.get("is_banned"):
            continue
        city_name = (u.get("city") or "Без города").strip().title()
        city_counts[city_name] = city_counts.get(city_name, 0) + 1
        normalized_users.append({
            "user_id": u["user_id"],
            "name": u["name"],
            "age": u["age"],
            "city": city_name,
            "bio": u.get("bio", ""),
            "karma": u.get("karma", 0),
            "completed_events": int(u.get("completed_events") or 0),
            "rank": get_rank_info(u.get("completed_events")),
            "is_vip": u.get("vip_until", 0) > now,
            "has_photo": bool(u.get("photo_id")),
            "is_me": u["user_id"] == uid,
        })

    # Города по убыванию числа пользователей
    cities_list = [
        {"city": c, "count": cnt}
        for c, cnt in sorted(city_counts.items(), key=lambda x: (-x[1], x[0]))
    ]

    filtered = normalized_users
    if city_filter and city_filter.lower() != "all":
        target_lower = city_filter.lower()
        filtered = [u for u in filtered if u["city"].lower() == target_lower]

    if search_q:
        filtered = [
            u for u in filtered
            if search_q in (u["name"] or "").lower()
            or search_q in (u["bio"] or "").lower()
            or search_q in (u["city"] or "").lower()
        ]

    # Сначала VIP, затем по карме, затем по имени
    filtered.sort(key=lambda u: (not u["is_vip"], -u["completed_events"], -u["karma"], (u["name"] or "").lower()))

    return web.json_response({
        "total": len(normalized_users),
        "cities": cities_list,
        "users": filtered,
    })


async def handle_user_profile(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)

    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)

    if await db.is_user_banned(target_uid):
        return web.json_response({"error": "Профиль недоступен"}, status=404)

    user = await db.get_user(target_uid)
    if not user:
        return web.json_response({"error": "Пользователь не найден"}, status=404)

    now = int(time.time())
    active_events = await db.get_user_active_events(target_uid)
    events_payload = [{
        "id": ev["id"],
        "category": ev["category"],
        "category_code": ev.get("category_code", ""),
        "city": ev["city"],
        "time_label": ev["time_label"],
        "time_left": format_time_left(ev["expires_at"]),
        "format_type": ev["format_type"],
        "description": ev["description"],
        "is_boosted": ev.get("boosted_until", 0) > now,
    } for ev in active_events]

    return web.json_response({
        "user": {
            "user_id": user["user_id"],
            "name": user["name"],
            "age": user["age"],
            "city": (user.get("city") or "Без города").strip().title(),
            "bio": user.get("bio", ""),
            "karma": user.get("karma", 0),
            "completed_events": int(user.get("completed_events") or 0),
            "rank": get_rank_info(user.get("completed_events")),
            "is_vip": user.get("vip_until", 0) > now,
            "has_photo": bool(user.get("photo_id")),
            "is_me": user["user_id"] == uid,
            "active_events": events_payload,
        }
    })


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
    pay_details: str,
    prices_rub: dict[str, int],
    notify_radar_fn: Callable,
    send_response_fn: Callable,
    send_expiring_fn: Callable,
    notify_payment_fn: Callable,
    notify_report_fn: Callable,
) -> web.AppRunner:
    app = web.Application()
    app["bot"] = bot
    app["bot_token"] = bot_token
    app["pay_details"] = pay_details
    app["prices_rub"] = prices_rub
    app["notify_radar_fn"] = notify_radar_fn
    app["send_response_fn"] = send_response_fn
    app["send_expiring_fn"] = send_expiring_fn
    app["notify_payment_fn"] = notify_payment_fn
    app["notify_report_fn"] = notify_report_fn

    os.makedirs(ICONS_DIR, exist_ok=True)

    app.router.add_get("/", handle_index)
    app.router.add_static("/icons", ICONS_DIR)
    app.router.add_get("/api/me", handle_me)
    app.router.add_post("/api/register", handle_register)
    app.router.add_get("/api/feed", handle_feed)
    app.router.add_get("/api/roulette", handle_roulette)
    app.router.add_post("/api/events", handle_create_event)
    app.router.add_post("/api/events/{event_id}/respond", handle_respond)
    app.router.add_post("/api/events/{event_id}/report", handle_report)
    app.router.add_get("/api/my-events", handle_my_events)
    app.router.add_patch("/api/events/{event_id}", handle_update_event)
    app.router.add_post("/api/events/{event_id}/finish", handle_finish_event)
    app.router.add_delete("/api/events/{event_id}", handle_delete_event)
    app.router.add_post("/api/events/{event_id}/free-boost", handle_use_free_boost)
    app.router.add_post("/api/sbp-request", handle_sbp_request)
    app.router.add_post("/api/radar", handle_toggle_radar)
    app.router.add_get("/api/users", handle_users)
    app.router.add_get("/api/users/{user_id}", handle_user_profile)
    app.router.add_get("/api/avatar/{user_id}", handle_avatar)

    port = int(os.getenv("WEBAPP_PORT", os.getenv("PORT", "8080")))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logging.info("Mini App сервер запущен на порту %s", port)
    return runner
