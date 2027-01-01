import asyncio
import gzip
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




IMPRESSION_TAGS: list[dict[str, str]] = [
    {"code": "ontime", "label": "⏱ Пришёл вовремя"},
    {"code": "easy", "label": "😊 Лёгкий в общении"},
    {"code": "music", "label": "🎵 Классная музыка"},
    {"code": "leader", "label": "🔥 Заводила"},
    {"code": "vibe", "label": "✨ Отличный вайб"},
]
IMPRESSION_TAG_MAP: dict[str, str] = {t["code"]: t["label"] for t in IMPRESSION_TAGS}


def format_tags_payload(summary: list[dict[str, Any]]) -> list[dict[str, Any]]:
    res = []
    for item in summary:
        code = item.get("code", "")
        if code in IMPRESSION_TAG_MAP:
            res.append({"code": code, "label": IMPRESSION_TAG_MAP[code], "count": int(item.get("count") or 0)})
    return res


def compute_achievements(stats: dict[str, Any]) -> list[dict[str, Any]]:
    cats = stats.get("category_counts") or {}
    order = int(stats.get("user_order") or 9999)
    total_tags = int(stats.get("total_tags") or 0)
    subs = int(stats.get("subscribers_count") or 0)

    ach: list[dict[str, Any]] = []
    if order <= 100:
        ach.append({"code": "pioneer", "icon": "🚀", "title": "Первопроходец", "desc": "В числе первых 100 участников"})
    if cats.get("coffee", 0) >= 3:
        ach.append({"code": "coffee_lover", "icon": "☕", "title": "Кофеман", "desc": "3+ встреч на кофе"})
    if cats.get("car", 0) >= 3:
        ach.append({"code": "night_driver", "icon": "🚗", "title": "Ночной драйвер", "desc": "3+ вечерних покатушек"})
    if (cats.get("chat", 0) + cats.get("walk", 0)) >= 3:
        ach.append({"code": "social_soul", "icon": "💬", "title": "Свой в доску", "desc": "3+ прогулок и бесед"})
    if cats.get("cinema", 0) >= 2:
        ach.append({"code": "cinema_fan", "icon": "🎬", "title": "Киноман", "desc": "2+ походов в кино"})
    if subs >= 3 or total_tags >= 5:
        ach.append({"code": "popular", "icon": "⭐", "title": "Свой человек", "desc": "3+ подписчиков или 5+ впечатлений"})
    return ach


def get_max_participants(format_type: str) -> int:
    ft = str(format_type or "").lower()
    if "компания" in ft or "group" in ft or "2–4" in ft or "2-4" in ft:
        return 4
    return 1


def parse_radar_cats(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = str(raw).split(",")
    cleaned: list[str] = []
    for item in items:
        code = str(item).strip().lower()
        if code and code != "all" and code in FULL_CATEGORY_MAP and code not in cleaned:
            cleaned.append(code)
    return cleaned


async def _get_cached_ad(cache: dict[tuple[str, str], str], city: str, category_code: str) -> str:
    key = ((city or "").strip().lower(), (category_code or "all").strip().lower())
    if key not in cache:
        ad_text = await db.get_matching_ad(key[0], key[1])
        cache[key] = ad_text or ""
    return cache[key]

_AVATAR_CACHE: dict[int, tuple[bytes, str, float]] = {}
_AVATAR_TTL = 3600.0
_INDEX_CACHE: dict[str, Any] = {"mtime": 0.0, "raw": b"", "gz": b""}
_ICON_CACHE: dict[str, tuple[bytes, str]] = {}


@web.middleware
async def gzip_middleware(request: web.Request, handler: Callable) -> web.StreamResponse:
    resp = await handler(request)
    if (
        isinstance(resp, web.Response)
        and resp.body
        and len(resp.body) >= 1024
        and "gzip" in request.headers.get("Accept-Encoding", "").lower()
        and "Content-Encoding" not in resp.headers
        and (resp.content_type or "").startswith(("application/json", "text/"))
    ):
        body_bytes = bytes(resp.body) if isinstance(resp.body, (bytes, bytearray, memoryview)) else str(resp.body).encode("utf-8")
        resp.body = gzip.compress(body_bytes, compresslevel=6)
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
    return resp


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


async def _get_bot_username(app: web.Application) -> str:
    cached = app.get("bot_username")
    if cached is not None:
        return cached
    try:
        un = (await app["bot"].get_me()).username or ""
    except Exception:
        un = ""
    app["bot_username"] = un
    return un


async def handle_icon(request: web.Request) -> web.Response:
    name = os.path.basename(request.match_info.get("name", ""))
    if not name or "/" in name or "\\" in name or ".." in name:
        return web.Response(status=404)

    cached = _ICON_CACHE.get(name)
    if cached:
        body, ctype = cached
        return web.Response(
            body=body,
            content_type=ctype,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    path = os.path.join(ICONS_DIR, name)
    if not os.path.isfile(path):
        return web.Response(status=404)

    ctype = "image/png"
    if name.lower().endswith((".jpg", ".jpeg")):
        ctype = "image/jpeg"
    elif name.lower().endswith(".webp"):
        ctype = "image/webp"
    elif name.lower().endswith(".svg"):
        ctype = "image/svg+xml"

    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        if len(raw) > 80_000 and name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            try:
                from PIL import Image as _PILImage
                im = _PILImage.open(io.BytesIO(raw))
                max_side = 192 if "logo" in name.lower() else 128
                if max(im.size) > max_side:
                    im.thumbnail((max_side, max_side), _PILImage.Resampling.LANCZOS)
                buf = io.BytesIO()
                if im.mode in ("RGBA", "LA", "P"):
                    im.convert("RGBA").save(buf, format="WEBP", quality=85, method=4)
                else:
                    im.convert("RGB").save(buf, format="WEBP", quality=85, method=4)
                raw = buf.getvalue()
                ctype = "image/webp"
            except Exception as exc:
                logging.debug("Icon optimize skipped for %s: %s", name, exc)

        _ICON_CACHE[name] = (raw, ctype)
        return web.Response(
            body=raw,
            content_type=ctype,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )
    except Exception:
        return web.Response(status=404)


async def handle_index(request: web.Request) -> web.StreamResponse:
    index_path = os.path.join(WEBAPP_DIR, "index.html")
    if not os.path.exists(index_path):
        return web.Response(text="webapp/index.html не найден", status=404)
    mtime = os.path.getmtime(index_path)
    if _INDEX_CACHE["mtime"] != mtime or not _INDEX_CACHE["raw"]:
        with open(index_path, "rb") as fh:
            raw = fh.read()
        _INDEX_CACHE["mtime"] = mtime
        _INDEX_CACHE["raw"] = raw
        _INDEX_CACHE["gz"] = gzip.compress(raw, compresslevel=6)
    headers = {"Cache-Control": "no-cache, must-revalidate", "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("Accept-Encoding", "").lower():
        headers["Content-Encoding"] = "gzip"
        return web.Response(body=_INDEX_CACHE["gz"], content_type="text/html", charset="utf-8", headers=headers)
    return web.Response(body=_INDEX_CACHE["raw"], content_type="text/html", charset="utf-8", headers=headers)


async def _build_feed_payload(uid: int, city: str, cat: str = "all") -> dict[str, Any]:
    events = await db.get_feed_events(uid, city, category_code=cat)
    all_events = await db.get_feed_events(uid, city, category_code="all") if cat != "all" else events
    now = int(time.time())
    cat_counts: dict[str, int] = {"all": len(all_events)}
    for ev in all_events:
        c = ev.get("category_code", "other")
        cat_counts[c] = cat_counts.get(c, 0) + 1

    ad_cache: dict[tuple[str, str], str] = {}
    items = []
    for ev in events:
        partner_ad = await _get_cached_ad(ad_cache, ev["city"], ev.get("category_code", "all"))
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
            "spot": ev.get("spot", ""),
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "accepted_count": int(ev.get("accepted_count") or 0),
            "pending_count": int(ev.get("pending_count") or 0),
            "questions_count": int(ev.get("questions_count") or 0),
            "max_participants": get_max_participants(ev["format_type"]),
            "partner_ad": partner_ad,
            "author_name": ev["name"],
            "author_age": ev["age"],
            "author_vip": ev.get("vip_until", 0) > now,
            "author_karma": ev.get("karma", 0),
            "author_completed_events": int(ev.get("completed_events") or 0),
            "author_rank": get_rank_info(ev.get("completed_events")),
            "has_photo": bool(ev.get("photo_id")),
        })

    free_raw = await db.get_free_users(uid, city)
    free_users = [{
        "user_id": fu["user_id"],
        "name": fu["name"],
        "age": fu["age"],
        "city": fu["city"],
        "mood": fu.get("free_mood", "") or "Свободен сегодня",
        "time_left": format_time_left(int(fu["free_until"])),
        "is_vip": (fu.get("vip_until") or 0) > now,
        "has_photo": bool(fu.get("photo_id")),
        "is_me": fu["user_id"] == uid,
    } for fu in free_raw]
    posters_raw = await db.get_city_posters(city, limit=5)
    posters = [{
        "id": p["id"],
        "city": p["city"],
        "title": p["title"],
        "category_code": p["category_code"],
        "when_text": p["when_text"],
        "spot": p.get("spot", ""),
        "description": p.get("description", ""),
    } for p in posters_raw]
    return {
        "city": city.title(),
        "total_in_city": len(all_events),
        "cat_counts": cat_counts,
        "events": items,
        "free_users": free_users,
        "posters": posters,
    }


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
    if user:
        await db.touch_user_seen(uid)
    now = int(time.time())
    cities_raw = await db.get_active_cities(limit=12)
    bot_username = await _get_bot_username(request.app)
    refs = user.get("referrals_count", 0) if user else 0
    completed = int(user.get("completed_events") or 0) if user else 0
    hidden_count = len(await db.get_hidden_user_ids(uid)) if user else 0
    my_active_for_badge = await db.get_user_active_events(uid) if user else []
    pending_incoming = sum(int(ev.get("pending_count") or 0) for ev in my_active_for_badge)
    my_tags = format_tags_payload(await db.get_user_tags_summary(uid)) if user else []
    my_ach = compute_achievements(await db.get_user_achievement_stats(uid)) if user else []
    views_today = await db.count_today_profile_views(uid) if user else 0
    subs_count = await db.get_subscribers_count(uid) if user else 0
    free_until = int(user.get("free_until") or 0) if user else 0
    is_free_now = free_until > now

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
            "radar_cats": parse_radar_cats(user.get("radar_cats", "")),
            "hidden_count": hidden_count,
            "pending_incoming": pending_incoming,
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
            "is_free_now": is_free_now,
            "free_until": free_until if is_free_now else 0,
            "free_time_left": format_time_left(free_until) if is_free_now else "",
            "free_mood": user.get("free_mood", "") if is_free_now else "",
            "tags": my_tags,
            "achievements": my_ach,
            "views_today": views_today,
            "subscribers_count": subs_count,
        } if user else None,
        "active_cities": [{"city": c, "count": cnt} for c, cnt in cities_raw],
        "categories": [{"label": lbl, "code": code} for lbl, code in CATEGORIES],
        "ranks": RANKS,
        "impression_tags": IMPRESSION_TAGS,
        "initial_feed": (await _build_feed_payload(uid, user["city"], "all")) if user else None,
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




async def handle_update_profile(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)

    existing = await db.get_user(uid)
    if not existing:
        return web.json_response({"error": "Профиль не найден"}, status=404)

    body = await request.json()
    name = str(body.get("name", "")).strip()
    city = str(body.get("city", "")).strip()
    bio = str(body.get("bio", "")).strip()
    try:
        age = int(body.get("age", 0))
    except (TypeError, ValueError):
        age = 0

    if not (2 <= len(name) <= 30):
        return web.json_response({"error": "Имя: от 2 до 30 символов."}, status=400)
    if not (16 <= age <= 80):
        return web.json_response({"error": "Возраст: от 16 до 80."}, status=400)
    if not (2 <= len(city) <= 40):
        return web.json_response({"error": "Город: от 2 до 40 символов."}, status=400)
    if not (5 <= len(bio) <= 200):
        return web.json_response({"error": "О себе: от 5 до 200 символов."}, status=400)

    tg_username = (tg_user.get("username") or "").strip() or existing["username"]
    photo_id = existing.get("photo_id", "")
    await db.upsert_user(uid, tg_username, name, age, city, bio, photo_id=photo_id, referrer_id=0)
    updated = await db.get_user(uid)
    now = int(time.time())
    completed = int(updated.get("completed_events") or 0)
    return web.json_response({
        "ok": True,
        "user": {
            "user_id": updated["user_id"],
            "name": updated["name"],
            "age": updated["age"],
            "city": updated["city"],
            "bio": updated.get("bio", ""),
            "username": updated["username"],
            "radar_enabled": bool(updated["radar_enabled"]),
            "radar_cats": parse_radar_cats(updated.get("radar_cats", "")),
            "karma": updated.get("karma", 0),
            "completed_events": completed,
            "rank": get_rank_info(completed),
            "referrals_count": updated.get("referrals_count", 0),
            "free_boosts": updated.get("free_boosts", 0),
            "refs_to_boost": REFS_PER_BOOST - (updated.get("referrals_count", 0) % REFS_PER_BOOST),
            "is_vip": updated.get("vip_until", 0) > now,
            "has_daypass": updated.get("day_pass_until", 0) > now,
            "can_free_super": await db.can_use_vip_free_super(uid),
            "has_photo": bool(updated.get("photo_id")),
            "hidden_count": len(await db.get_hidden_user_ids(uid)),
        },
    })


async def handle_feed(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    user = await db.get_user(uid)
    city = request.query.get("city", "").strip() or (user["city"] if user else "Воткинск")
    cat = request.query.get("cat", "all").strip() or "all"
    payload = await _build_feed_payload(uid, city, cat)
    return web.json_response(payload)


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
    partner_ad = await db.get_matching_ad(ev["city"].strip().lower(), ev.get("category_code", "all"))
    return web.json_response({
        "event": {
            "id": ev["id"],
            "author_id": ev["author_id"],
            "is_mine": ev["author_id"] == uid,
            "category": ev["category"],
            "category_code": ev.get("category_code", "other"),
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "city": ev["city"],
            "spot": ev.get("spot", ""),
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "accepted_count": int(ev.get("accepted_count") or 0),
            "pending_count": int(ev.get("pending_count") or 0),
            "questions_count": int(ev.get("questions_count") or 0),
            "max_participants": get_max_participants(ev["format_type"]),
            "partner_ad": partner_ad or "",
            "author_name": ev["name"],
            "author_age": ev["age"],
            "author_vip": ev.get("vip_until", 0) > now,
            "author_karma": ev.get("karma", 0),
            "author_completed_events": int(ev.get("completed_events") or 0),
            "author_rank": get_rank_info(ev.get("completed_events")),
            "has_photo": bool(ev.get("photo_id")),
        }
    })




async def handle_get_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)
    try:
        event_id = int(request.match_info["event_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID движа."}, status=400)

    ev = await db.get_event_by_id(event_id)
    if not ev:
        return web.json_response({"error": "Движ не найден."}, status=404)

    now = int(time.time())
    is_active = bool(ev.get("is_active")) and int(ev.get("expires_at") or 0) > now
    partner_ad = await db.get_matching_ad(ev["city"].strip().lower(), ev.get("category_code", "all"))
    already = await db.has_responded(event_id, uid) if ev["author_id"] != uid else False
    return web.json_response({
        "event": {
            "id": ev["id"],
            "author_id": ev["author_id"],
            "is_mine": ev["author_id"] == uid,
            "is_active": is_active,
            "already_responded": already,
            "category": ev["category"],
            "category_code": ev.get("category_code", "other"),
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "city": ev["city"],
            "spot": ev.get("spot", ""),
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "accepted_count": int(ev.get("accepted_count") or 0),
            "pending_count": int(ev.get("pending_count") or 0),
            "questions_count": int(ev.get("questions_count") or 0),
            "max_participants": get_max_participants(ev["format_type"]),
            "partner_ad": partner_ad or "",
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
    spot = str(body.get("spot", "")).strip()[:60]
    desc = str(body.get("description", "")).strip()

    if cat_code not in FULL_CATEGORY_MAP or time_code not in TIME_MAP or fmt_code not in FORMAT_MAP:
        return web.json_response({"error": "Некорректные параметры движа."}, status=400)
    if not (5 <= len(desc) <= 200):
        return web.json_response({"error": "Описание: от 5 до 200 символов."}, status=400)

    category_label = FULL_CATEGORY_MAP[cat_code]
    time_label, duration_hours = TIME_MAP[time_code]
    event_id = await db.create_event(uid, category_label, cat_code, time_label, duration_hours, FORMAT_MAP[fmt_code], city, desc, spot=spot)
    asyncio.create_task(request.app["notify_radar_fn"](request.app["bot"], city.title(), event_id, uid, category_label))
    asyncio.create_task(_notify_event_subscribers(request.app, uid, user["name"], event_id, city.title(), category_label, desc))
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
    max_p = get_max_participants(event["format_type"])
    if int(event.get("accepted_count") or 0) >= max_p:
        return web.json_response({"error": "Все места на этот движ уже заняты."}, status=400)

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
    past = await db.get_user_past_events(uid, limit=6)
    now = int(time.time())

    payload_events = []
    for ev in events:
        raw_resps = await db.get_event_responses(ev["id"])
        pending_list = []
        accepted_list = []
        for r in raw_resps:
            item = {
                "id": r["id"],
                "responder_id": r["responder_id"],
                "name": r["name"],
                "age": r["age"],
                "city": r["city"],
                "bio": r.get("bio", ""),
                "is_super": bool(r.get("is_super")),
                "message_text": r.get("message_text", ""),
                "karma": r.get("karma", 0),
                "completed_events": int(r.get("completed_events") or 0),
                "rank": get_rank_info(r.get("completed_events")),
                "is_vip": r.get("vip_until", 0) > now,
                "has_photo": bool(r.get("photo_id")),
            }
            if r["status"] == "pending":
                pending_list.append(item)
            elif r["status"] == "accepted":
                item["username"] = r.get("username", "")
                accepted_list.append(item)

        payload_events.append({
            "id": ev["id"],
            "category": ev["category"],
            "category_code": ev.get("category_code", "other"),
            "city": ev["city"],
            "spot": ev.get("spot", ""),
            "time_label": ev["time_label"],
            "time_left": format_time_left(ev["expires_at"]),
            "format_type": ev["format_type"],
            "description": ev["description"],
            "is_boosted": ev.get("boosted_until", 0) > now,
            "accepted_count": len(accepted_list),
            "pending_count": len(pending_list),
            "questions_count": int(ev.get("questions_count") or 0),
            "max_participants": get_max_participants(ev["format_type"]),
            "pending_responses": pending_list,
            "accepted_participants": accepted_list,
        })

    past_payload = [{
        "id": ev["id"],
        "category": ev["category"],
        "category_code": ev.get("category_code", "other"),
        "city": ev["city"],
        "spot": ev.get("spot", ""),
        "format_type": ev["format_type"],
        "time_label": ev["time_label"],
        "description": ev["description"],
        "accepted_count": int(ev.get("accepted_count") or 0),
    } for ev in past]

    outgoing_raw = await db.get_user_outgoing_responses(uid, limit=20)
    outgoing_payload = []
    for o in outgoing_raw:
        ev_active = bool(o.get("is_active")) and int(o.get("expires_at") or 0) > now
        item = {
            "response_id": o["response_id"],
            "status": o["status"],
            "is_super": bool(o.get("is_super")),
            "message_text": o.get("message_text", ""),
            "event_id": o["event_id"],
            "author_id": o["author_id"],
            "category": o["category"],
            "category_code": o.get("category_code", "other"),
            "city": o["city"],
            "spot": o.get("spot", ""),
            "time_label": o["time_label"],
            "time_left": format_time_left(int(o["expires_at"])) if ev_active else "Завершён",
            "is_active": ev_active,
            "format_type": o["format_type"],
            "description": o["description"],
            "author_name": o["author_name"],
            "author_age": o["author_age"],
            "author_vip": (o.get("author_vip_until") or 0) > now,
            "author_has_photo": bool(o.get("author_photo_id")),
            "author_rank": get_rank_info(o.get("author_completed_events")),
            "author_username": o["author_username"] if o["status"] == "accepted" else "",
        }
        outgoing_payload.append(item)

    return web.json_response({
        "events": payload_events,
        "past_events": past_payload,
        "outgoing_responses": outgoing_payload,
    })




async def handle_response_action(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        resp_id = int(request.match_info["response_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID отклика."}, status=400)

    body = await request.json()
    action = str(body.get("action", "")).strip().lower()
    if action not in ("accept", "reject"):
        return web.json_response({"error": "Неизвестное действие."}, status=400)

    details = await db.get_response_details(resp_id)
    if not details:
        return web.json_response({"error": "Отклик не найден."}, status=404)
    if int(details["author_id"]) != uid:
        return web.json_response({"error": "Нет доступа к этому отклику."}, status=403)
    if details["status"] != "pending":
        return web.json_response({"error": "На этот отклик уже ответили."}, status=400)

    ev = await db.get_event_by_id(int(details["event_id"]))
    responder = await db.get_user(int(details["responder_id"]))
    author = await db.get_user(uid)
    if not ev or not responder or not author:
        return web.json_response({"error": "Данные движа не найдены."}, status=404)

    if action == "accept":
        max_p = get_max_participants(ev["format_type"])
        if int(ev.get("accepted_count") or 0) >= max_p:
            return web.json_response(
                {"error": f"Уже набрано максимум участников ({max_p}/{max_p})."},
                status=400,
            )
        await db.update_response_status(resp_id, "accepted")
        ad_text = await db.get_matching_ad(ev["city_lower"], ev.get("category_code", "all"))
        spot_line = f"\n📍 Ориентир: <b>{html.escape(ev['spot'])}</b>" if ev.get("spot") else ""
        ad_line = f"\n\n🎁 <i>Бонус от партнёра:</i> {html.escape(ad_text)}" if ad_text else ""
        author_un = f"@{html.escape(author['username'])}" if author.get("username") else html.escape(author["name"])
        asyncio.create_task(request.app["send_expiring_fn"](
            request.app["bot"],
            responder["user_id"],
            f"🎉 <b>Твой отклик приняли!</b>\n"
            f"Движ: <b>{html.escape(ev['category'])}</b> ({html.escape(ev['city'])}){spot_line}\n"
            f"Контакт автора: {author_un}{ad_line}",
        ))
        return web.json_response({
            "ok": True,
            "status": "accepted",
            "responder_username": responder.get("username", ""),
            "responder_name": responder.get("name", ""),
            "partner_ad": ad_text or "",
        })

    await db.update_response_status(resp_id, "rejected")
    asyncio.create_task(request.app["send_expiring_fn"](
        request.app["bot"],
        responder["user_id"],
        f"😔 В этот раз автор движа <b>{html.escape(ev['category'])}</b> ({html.escape(ev['city'])}) выбрал другой вариант. Попробуй откликнуться на другие движи!",
    ))
    return web.json_response({"ok": True, "status": "rejected"})


async def handle_update_event(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    event_id = int(request.match_info["event_id"])
    body = await request.json()
    desc = str(body.get("description", "")).strip()
    spot = str(body.get("spot", "")).strip()[:60] if "spot" in body else None
    if not (5 <= len(desc) <= 200):
        return web.json_response({"error": "Описание: от 5 до 200 символов."}, status=400)
    ok = await db.update_event_details(event_id, uid, desc, new_spot=spot)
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





async def handle_radar_settings(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    body = await request.json()
    raw_enabled = body.get("radar_enabled", None)
    raw_cats = body.get("radar_cats", None)
    valid_cats = parse_radar_cats(raw_cats) if raw_cats is not None else None
    enabled_int = None if raw_enabled is None else (1 if raw_enabled else 0)
    new_en, saved_cats = await db.set_radar_settings(uid, enabled_int, valid_cats)
    return web.json_response({"ok": True, "radar_enabled": bool(new_en), "radar_cats": saved_cats})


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
    hidden_ids = set(await db.get_hidden_user_ids(uid))
    now = int(time.time())

    city_counts: dict[str, int] = {}
    normalized_users = []
    for u in all_users:
        if u.get("is_banned") or int(u["user_id"]) in hidden_ids:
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
    if target_uid != uid:
        await db.record_profile_view(uid, target_uid)
    hidden_ids = set(await db.get_hidden_user_ids(uid))
    is_sub = await db.is_subscribed(uid, target_uid) if target_uid != uid else False
    subs_count = await db.get_subscribers_count(target_uid)
    u_tags = format_tags_payload(await db.get_user_tags_summary(target_uid))
    u_ach = compute_achievements(await db.get_user_achievement_stats(target_uid))
    u_free_until = int(user.get("free_until") or 0)
    u_is_free = u_free_until > now
    active_events = await db.get_user_active_events(target_uid)
    events_payload = [{
        "id": ev["id"],
        "category": ev["category"],
        "category_code": ev.get("category_code", ""),
        "city": ev["city"],
        "spot": ev.get("spot", ""),
        "time_label": ev["time_label"],
        "time_left": format_time_left(ev["expires_at"]),
        "format_type": ev["format_type"],
        "description": ev["description"],
        "is_boosted": ev.get("boosted_until", 0) > now,
        "accepted_count": int(ev.get("accepted_count") or 0),
        "max_participants": get_max_participants(ev["format_type"]),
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
            "is_hidden": int(user["user_id"]) in hidden_ids,
            "is_subscribed": is_sub,
            "subscribers_count": subs_count,
            "tags": u_tags,
            "achievements": u_ach,
            "is_free_now": u_is_free,
            "free_mood": user.get("free_mood", "") if u_is_free else "",
            "free_time_left": format_time_left(u_free_until) if u_is_free else "",
            "active_events": events_payload,
        }
    })




async def handle_leaderboard(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    if await db.is_user_banned(uid):
        return web.json_response({"error": "Аккаунт заблокирован"}, status=403)

    city_filter = request.query.get("city", "all").strip()
    all_users = await db.get_all_users()
    hidden_ids = set(await db.get_hidden_user_ids(uid))
    now = int(time.time())

    city_counts: dict[str, int] = {}
    items = []
    for u in all_users:
        if u.get("is_banned") or int(u["user_id"]) in hidden_ids:
            continue
        city_name = (u.get("city") or "Без города").strip().title()
        city_counts[city_name] = city_counts.get(city_name, 0) + 1
        comp = int(u.get("completed_events") or 0)
        items.append({
            "user_id": u["user_id"],
            "name": u["name"],
            "age": u["age"],
            "city": city_name,
            "karma": int(u.get("karma") or 0),
            "completed_events": comp,
            "referrals_count": int(u.get("referrals_count") or 0),
            "rank": get_rank_info(comp),
            "is_vip": u.get("vip_until", 0) > now,
            "has_photo": bool(u.get("photo_id")),
            "is_me": u["user_id"] == uid,
        })

    cities_list = [
        {"city": c, "count": cnt}
        for c, cnt in sorted(city_counts.items(), key=lambda x: (-x[1], x[0]))
    ]

    filtered = items
    if city_filter and city_filter.lower() != "all":
        target_lower = city_filter.lower()
        filtered = [u for u in filtered if u["city"].lower() == target_lower]

    filtered.sort(key=lambda u: (-u["completed_events"], -u["karma"], -u["referrals_count"], (u["name"] or "").lower()))

    my_position = None
    for idx, u in enumerate(filtered, start=1):
        u["position"] = idx
        if u["is_me"]:
            my_position = idx

    return web.json_response({
        "total": len(items),
        "filtered_total": len(filtered),
        "my_position": my_position,
        "cities": cities_list,
        "top": filtered[:50],
    })


async def handle_hidden_users(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    rows = await db.get_hidden_users(uid)
    now = int(time.time())
    return web.json_response({
        "users": [{
            "user_id": r["user_id"],
            "name": r["name"],
            "age": r["age"],
            "city": (r.get("city") or "Без города").strip().title(),
            "karma": int(r.get("karma") or 0),
            "completed_events": int(r.get("completed_events") or 0),
            "rank": get_rank_info(r.get("completed_events")),
            "is_vip": (r.get("vip_until") or 0) > now,
            "has_photo": bool(r.get("photo_id")),
        } for r in rows]
    })


async def handle_hide_user(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    if target_uid == uid:
        return web.json_response({"error": "Нельзя скрыть самого себя."}, status=400)
    await db.hide_user(uid, target_uid)
    return web.json_response({"ok": True, "hidden_count": len(await db.get_hidden_user_ids(uid))})


async def handle_unhide_user(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    await db.unhide_user(uid, target_uid)
    return web.json_response({"ok": True, "hidden_count": len(await db.get_hidden_user_ids(uid))})



async def _notify_event_subscribers(
    app: web.Application,
    author_id: int,
    author_name: str,
    event_id: int,
    city: str,
    category_label: str,
    desc: str,
) -> None:
    try:
        subs = await db.get_subscribers(author_id)
        if not subs:
            return
        bot: Bot = app["bot"]
        bot_un = (await bot.get_me()).username or ""
        short_desc = html.escape(desc[:100])
        kb = InlineKeyboardBuilder()
        if bot_un:
            kb.button(text="🔥 Открыть движ", url=f"https://t.me/{bot_un}?startapp=ev_{event_id}")
        markup = kb.as_markup() if bot_un else None
        text = (
            f"⭐ <b>{html.escape(author_name)}</b> (из «Своих людей») создал новый движ!\n"
            f"<b>{html.escape(category_label)}</b> • 📍 {html.escape(city)}\n"
            f"<i>{short_desc}</i>"
        )
        for sub_uid in subs:
            try:
                await app["send_expiring_fn"](bot, sub_uid, text, reply_markup=markup)
            except Exception:
                pass
    except Exception as exc:
        logging.warning("Ошибка уведомления подписчиков: %s", exc)


async def handle_set_free_status(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    body = await request.json()
    active = bool(body.get("active", True))
    hours = int(body.get("hours", 5) or 5) if active else 0
    mood = str(body.get("mood", "")).strip() if active else ""
    free_until, mood_clean = await db.set_free_status(uid, hours, mood)
    is_free = free_until > int(time.time())
    return web.json_response({
        "ok": True,
        "is_free_now": is_free,
        "free_until": free_until,
        "free_mood": mood_clean,
        "free_time_left": format_time_left(free_until) if is_free else "",
    })


async def handle_invite_free_user(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    if target_uid == uid:
        return web.json_response({"error": "Нельзя позвать самого себя."}, status=400)

    body = await request.json()
    event_id = int(body.get("event_id", 0) or 0)
    inviter = await db.get_user(uid)
    target = await db.get_user(target_uid)
    if not inviter or not target:
        return web.json_response({"error": "Пользователь не найден."}, status=404)

    my_events = await db.get_user_active_events(uid)
    ev = None
    if event_id:
        ev = next((e for e in my_events if int(e["id"]) == event_id), None)
    elif my_events:
        ev = my_events[0]

    bot: Bot = request.app["bot"]
    bot_un = (await bot.get_me()).username or ""
    kb = InlineKeyboardBuilder()
    if ev:
        if bot_un:
            kb.button(text="🔥 Посмотреть движ", url=f"https://t.me/{bot_un}?startapp=ev_{ev['id']}")
        text = (
            f"👋 <b>{html.escape(inviter['name'])}</b> зовёт тебя в свой движ!\n"
            f"<b>{html.escape(ev['category'])}</b> • 📍 {html.escape(ev['city'])}\n"
            f"<i>{html.escape(ev['description'][:120])}</i>"
        )
    else:
        un_txt = f"@{html.escape(inviter['username'])}" if inviter.get("username") else html.escape(inviter["name"])
        text = (
            f"👋 <b>{html.escape(inviter['name'])}</b> ({un_txt}) увидел(а), что ты свободен(а) сегодня, и зовёт списаться на движ!"
        )

    await request.app["send_expiring_fn"](
        bot, target_uid, text, reply_markup=kb.as_markup() if (ev and bot_un) else None
    )
    return web.json_response({"ok": True})


async def handle_subscribe(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    if target_uid == uid:
        return web.json_response({"error": "Нельзя подписаться на себя."}, status=400)
    await db.subscribe_user(uid, target_uid)
    cnt = await db.get_subscribers_count(target_uid)
    return web.json_response({"ok": True, "is_subscribed": True, "subscribers_count": cnt})


async def handle_unsubscribe(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    await db.unsubscribe_user(uid, target_uid)
    cnt = await db.get_subscribers_count(target_uid)
    return web.json_response({"ok": True, "is_subscribed": False, "subscribers_count": cnt})


async def handle_add_user_tags(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    if target_uid == uid:
        return web.json_response({"error": "Нельзя оценить самого себя."}, status=400)

    body = await request.json()
    raw_tags = body.get("tags") or []
    event_id = int(body.get("event_id", 0) or 0)
    valid = [str(t).strip().lower() for t in raw_tags if str(t).strip().lower() in IMPRESSION_TAG_MAP][:2]
    if not valid:
        return web.json_response({"error": "Выберите хотя бы 1 тег."}, status=400)

    added = await db.add_user_tags(uid, target_uid, valid, event_id=event_id)
    summary = format_tags_payload(await db.get_user_tags_summary(target_uid))
    if added > 0:
        sender = await db.get_user(uid)
        labels = ", ".join(IMPRESSION_TAG_MAP[c] for c in valid)
        asyncio.create_task(request.app["send_expiring_fn"](
            request.app["bot"],
            target_uid,
            f"🏷 <b>{html.escape(sender['name'] if sender else 'Участник')}</b> оставил(а) впечатление в твоём профиле: {html.escape(labels)}",
        ))
    return web.json_response({"ok": True, "added": added, "tags": summary})


async def handle_get_questions(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        event_id = int(request.match_info["event_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    ev = await db.get_event_by_id(event_id)
    if not ev:
        return web.json_response({"error": "Движ не найден"}, status=404)
    rows = await db.get_event_questions(event_id)
    now = int(time.time())
    return web.json_response({
        "is_event_author": int(ev["author_id"]) == uid,
        "questions": [{
            "id": q["id"],
            "author_id": q["author_id"],
            "author_name": q["author_name"],
            "author_age": q["author_age"],
            "has_photo": bool(q.get("photo_id")),
            "is_vip": (q.get("vip_until") or 0) > now,
            "question_text": q["question_text"],
            "answer_text": q.get("answer_text", ""),
        } for q in rows],
    })


async def handle_ask_question(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        event_id = int(request.match_info["event_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    ev = await db.get_event_by_id(event_id)
    if not ev or not ev.get("is_active"):
        return web.json_response({"error": "Движ уже закрыт."}, status=404)
    if int(ev["author_id"]) == uid:
        return web.json_response({"error": "Нельзя задать вопрос самому себе."}, status=400)

    body = await request.json()
    text = str(body.get("question", "")).strip()
    if not (3 <= len(text) <= 160):
        return web.json_response({"error": "Вопрос: от 3 до 160 символов."}, status=400)

    q_id = await db.add_event_question(event_id, uid, text)
    asker = await db.get_user(uid)
    asyncio.create_task(request.app["send_expiring_fn"](
        request.app["bot"],
        ev["author_id"],
        f"❓ <b>Новый вопрос по движу «{html.escape(ev['category'])}»</b> от {html.escape(asker['name'] if asker else 'участника')}:\n"
        f"<i>«{html.escape(text)}»</i>\nОтветить можно прямо в Mini App во вкладке «Движи».",
    ))
    return web.json_response({"ok": True, "question_id": q_id})


async def handle_answer_question(request: web.Request) -> web.Response:
    tg_user = _tg_user(request)
    if not tg_user:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(tg_user["id"])
    try:
        q_id = int(request.match_info["question_id"])
    except ValueError:
        return web.json_response({"error": "Некорректный ID"}, status=400)
    body = await request.json()
    answer = str(body.get("answer", "")).strip()
    if not (1 <= len(answer) <= 200):
        return web.json_response({"error": "Ответ: от 1 до 200 символов."}, status=400)

    q = await db.answer_event_question(q_id, uid, answer)
    if not q:
        return web.json_response({"error": "Нет доступа или вопрос не найден."}, status=403)

    asyncio.create_task(request.app["send_expiring_fn"](
        request.app["bot"],
        q["author_id"],
        f"💬 <b>Ответ автора по движу «{html.escape(q['category'])}»:</b>\n<i>«{html.escape(answer)}»</i>",
    ))
    return web.json_response({"ok": True})


async def _retention_worker(app: web.Application) -> None:
    """Фоновый цикл мягких возвратов: напоминание за 2ч до конца движа и пятничный/субботний дайджест."""
    await asyncio.sleep(25)
    while True:
        try:
            bot: Bot = app["bot"]
            # 1. Напоминание автору за 2 часа до закрытия движа
            expiring = await db.get_events_expiring_soon(within_seconds=7200)
            for ev in expiring:
                await db.mark_event_reminded_2h(int(ev["id"]))
                try:
                    await app["send_expiring_fn"](
                        bot,
                        ev["author_id"],
                        f"⏳ До конца твоего движа <b>{html.escape(ev['category'])}</b> ({html.escape(ev['city'])}) осталось меньше 2 часов. "
                        f"Не забудь нажать «Закончить», если встреча состоялась — это пойдёт в звание!",
                    )
                except Exception:
                    pass

            # 2. Пятничный / субботний дайджест для неактивных 3+ дня (16:00–19:00)
            lt = time.localtime()
            if lt.tm_wday in (4, 5) and 16 <= lt.tm_hour <= 19:
                inactive = await db.get_inactive_users_for_digest(inactive_days=3, cooldown_days=5)
                bot_un = (await bot.get_me()).username or ""
                for u in inactive:
                    await db.mark_user_digest_sent(int(u["user_id"]))
                    kb = InlineKeyboardBuilder()
                    if bot_un:
                        kb.button(text="🔥 Открыть Свой Движ", url=f"https://t.me/{bot_un}?startapp=feed")
                    try:
                        await app["send_expiring_fn"](
                            bot,
                            u["user_id"],
                            f"🔥 В городе <b>{html.escape(u['city'])}</b> уже <b>{u['city_events']}</b> активных движей на вечер — загляни, пока есть места!",
                            reply_markup=kb.as_markup() if bot_un else None,
                        )
                    except Exception:
                        pass
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logging.warning("Retention worker error: %s", exc)
        await asyncio.sleep(900)


async def handle_avatar(request: web.Request) -> web.Response:
    try:
        target_uid = int(request.match_info["user_id"])
    except ValueError:
        return web.Response(status=404)
    now = time.monotonic()
    cached = _AVATAR_CACHE.get(target_uid)
    if cached and (now - cached[2] < _AVATAR_TTL):
        return web.Response(body=cached[0], content_type=cached[1], headers={"Cache-Control": "public, max-age=3600"})
    user = await db.get_user(target_uid)
    if not user or not user.get("photo_id"):
        return web.Response(status=404)
    try:
        bot: Bot = request.app["bot"]
        tg_file = await bot.get_file(user["photo_id"])
        buf = io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=buf)
        img_bytes = buf.getvalue()
        ctype = "image/jpeg"
        try:
            from PIL import Image as _PILImage
            im = _PILImage.open(io.BytesIO(img_bytes))
            im.thumbnail((160, 160), _PILImage.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            im.convert("RGB").save(out_buf, format="WEBP", quality=80, method=4)
            img_bytes = out_buf.getvalue()
            ctype = "image/webp"
        except Exception:
            pass
        if len(_AVATAR_CACHE) > 250:
            _AVATAR_CACHE.clear()
        _AVATAR_CACHE[target_uid] = (img_bytes, ctype, now)
        return web.Response(body=img_bytes, content_type=ctype, headers={"Cache-Control": "public, max-age=3600"})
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
    app = web.Application(middlewares=[gzip_middleware])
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
    app.router.add_get("/icons/{name}", handle_icon)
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
    app.router.add_post("/api/profile", handle_update_profile)
    app.router.add_patch("/api/profile", handle_update_profile)
    app.router.add_get("/api/events/{event_id}", handle_get_event)
    app.router.add_post("/api/responses/{response_id}/action", handle_response_action)
    app.router.add_post("/api/radar/settings", handle_radar_settings)
    app.router.add_get("/api/leaderboard", handle_leaderboard)
    app.router.add_get("/api/hidden-users", handle_hidden_users)
    app.router.add_post("/api/users/{user_id}/hide", handle_hide_user)
    app.router.add_delete("/api/users/{user_id}/hide", handle_unhide_user)
    app.router.add_post("/api/free-status", handle_set_free_status)
    app.router.add_post("/api/free-users/{user_id}/invite", handle_invite_free_user)
    app.router.add_post("/api/users/{user_id}/subscribe", handle_subscribe)
    app.router.add_delete("/api/users/{user_id}/subscribe", handle_unsubscribe)
    app.router.add_post("/api/users/{user_id}/tags", handle_add_user_tags)
    app.router.add_get("/api/events/{event_id}/questions", handle_get_questions)
    app.router.add_post("/api/events/{event_id}/questions", handle_ask_question)
    app.router.add_post("/api/questions/{question_id}/answer", handle_answer_question)
    app.router.add_get("/api/avatar/{user_id}", handle_avatar)

    port = int(os.getenv("WEBAPP_PORT", os.getenv("PORT", "8080")))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    asyncio.create_task(_retention_worker(app))
    logging.info("Mini App сервер запущен на порту %s", port)
    return runner
