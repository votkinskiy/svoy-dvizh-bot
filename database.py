import os
import time
import aiosqlite
from typing import Any, Optional


def _resolve_db_path() -> str:
    env_db = os.getenv("DB_PATH", "").strip()
    if env_db:
        os.makedirs(os.path.dirname(env_db) or ".", exist_ok=True)
        return env_db

    data_dir = os.getenv("DATA_DIR", "").strip()
    if not data_dir and os.path.isdir("/app/data"):
        data_dir = "/app/data"

    if not data_dir:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        data_dir = os.path.join(base_dir, "data")

    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "company_bot.db")


DB_PATH = _resolve_db_path()


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                name TEXT NOT NULL,
                age INTEGER NOT NULL,
                city TEXT NOT NULL,
                city_lower TEXT NOT NULL,
                bio TEXT NOT NULL DEFAULT '',
                photo_id TEXT DEFAULT '',
                radar_enabled INTEGER DEFAULT 1,
                is_banned INTEGER DEFAULT 0,
                vip_until INTEGER DEFAULT 0,
                ui_msg_id INTEGER DEFAULT 0,
                on_main_menu INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL
            )
        """)
        for alter_sql in (
            "ALTER TABLE users ADD COLUMN bio TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN vip_until INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN ui_msg_id INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN on_main_menu INTEGER DEFAULT 0",
        ):
            try:
                await db.execute(alter_sql)
            except aiosqlite.OperationalError:
                pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                author_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                category_code TEXT NOT NULL DEFAULT 'other',
                time_label TEXT NOT NULL,
                format_type TEXT NOT NULL,
                city TEXT NOT NULL,
                city_lower TEXT NOT NULL,
                description TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                boosted_until INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                FOREIGN KEY (author_id) REFERENCES users (user_id)
            )
        """)
        for alter_sql in (
            "ALTER TABLE events ADD COLUMN category_code TEXT NOT NULL DEFAULT 'other'",
            "ALTER TABLE events ADD COLUMN boosted_until INTEGER DEFAULT 0",
        ):
            try:
                await db.execute(alter_sql)
            except aiosqlite.OperationalError:
                pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS responses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                responder_id INTEGER NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                UNIQUE(event_id, responder_id),
                FOREIGN KEY (event_id) REFERENCES events (id),
                FOREIGN KEY (responder_id) REFERENCES users (user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_id INTEGER NOT NULL,
                target_user_id INTEGER NOT NULL,
                event_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(reporter_id, event_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                city_lower TEXT NOT NULL,
                category_code TEXT NOT NULL,
                ad_text TEXT NOT NULL,
                is_active INTEGER DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                item_type TEXT NOT NULL,
                target_id INTEGER DEFAULT 0,
                amount_rub INTEGER NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at INTEGER NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                delete_at INTEGER NOT NULL,
                UNIQUE(chat_id, message_id)
            )
        """)
        await db.commit()


# ================== ПОЛЬЗОВАТЕЛИ И СОСТОЯНИЕ UI ==================
async def get_user(user_id: int) -> Optional[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def upsert_user(
    user_id: int,
    username: str,
    name: str,
    age: int,
    city: str,
    bio: str,
    photo_id: str = "",
) -> None:
    city_clean = city.strip().title()
    city_lower = city.strip().lower()
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users (user_id, username, name, age, city, city_lower, bio, photo_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                name = excluded.name,
                age = excluded.age,
                city = excluded.city,
                city_lower = excluded.city_lower,
                bio = excluded.bio,
                photo_id = excluded.photo_id
        """, (user_id, username, name, age, city_clean, city_lower, bio.strip(), photo_id, now))
        await db.commit()


async def set_user_ui(user_id: int, ui_msg_id: int, on_main_menu: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET ui_msg_id = ?, on_main_menu = ? WHERE user_id = ?",
            (ui_msg_id, on_main_menu, user_id),
        )
        await db.commit()


async def get_users_on_main_menu() -> list[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT user_id, ui_msg_id, city, city_lower, radar_enabled, vip_until
            FROM users
            WHERE is_banned = 0 AND on_main_menu = 1 AND ui_msg_id > 0
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def sync_username(user_id: int, username: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        await db.commit()


async def toggle_radar(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT radar_enabled FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            new_val = 0 if (row and row[0] == 1) else 1
        await db.execute("UPDATE users SET radar_enabled = ? WHERE user_id = ?", (new_val, user_id))
        await db.commit()
        return new_val


async def grant_vip(user_id: int, days: int = 30) -> int:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT vip_until FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            base = max(now, row[0] if row and row[0] else now)
        new_until = base + days * 86400
        await db.execute("UPDATE users SET vip_until = ? WHERE user_id = ?", (new_until, user_id))
        await db.commit()
        return new_until


async def is_user_vip(user_id: int) -> bool:
    user = await get_user(user_id)
    return bool(user and user.get("vip_until", 0) > int(time.time()))


async def set_ban(user_id: int, banned: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (banned, user_id))
        if banned:
            await db.execute("UPDATE events SET is_active = 0 WHERE author_id = ?", (user_id,))
        await db.commit()


# ================== ОТЛОЖЕННОЕ УДАЛЕНИЕ СООБЩЕНИЙ (24 ЧАСА) ==================
async def schedule_delete(chat_id: int, message_id: int, delay_seconds: int = 86400) -> None:
    delete_at = int(time.time()) + delay_seconds
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO scheduled_deletions (chat_id, message_id, delete_at)
            VALUES (?, ?, ?)
        """, (chat_id, message_id, delete_at))
        await db.commit()


async def get_due_deletions(limit: int = 100) -> list[dict[str, int]]:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT id, chat_id, message_id FROM scheduled_deletions WHERE delete_at <= ? LIMIT ?",
            (now, limit),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def remove_scheduled_deletions(row_ids: list[int]) -> None:
    if not row_ids:
        return
    placeholders = ",".join("?" for _ in row_ids)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"DELETE FROM scheduled_deletions WHERE id IN ({placeholders})", row_ids)
        await db.commit()


# ================== ДВИЖИ (СОБЫТИЯ) ==================
async def create_event(
    author_id: int,
    category: str,
    category_code: str,
    time_label: str,
    duration_hours: int,
    format_type: str,
    city: str,
    description: str,
) -> int:
    now = int(time.time())
    expires_at = now + duration_hours * 3600
    city_clean = city.strip().title()
    city_lower = city.strip().lower()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO events (
                author_id, category, category_code, time_label, format_type,
                city, city_lower, description, created_at, expires_at, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (
            author_id, category, category_code, time_label, format_type,
            city_clean, city_lower, description, now, expires_at,
        ))
        await db.commit()
        return cur.lastrowid


async def boost_event(event_id: int, hours: int = 24) -> None:
    now = int(time.time())
    boost_until = now + hours * 3600
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE events SET boosted_until = ?, expires_at = MAX(expires_at, ?) WHERE id = ?",
            (boost_until, boost_until, event_id),
        )
        await db.commit()


async def deactivate_expired_events() -> int:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "UPDATE events SET is_active = 0 WHERE is_active = 1 AND expires_at <= ?",
            (now,),
        )
        await db.commit()
        return cur.rowcount


async def get_feed_events(viewer_id: int, city_query: str) -> list[dict[str, Any]]:
    now = int(time.time())
    city_lower = city_query.strip().lower()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT e.*, u.name, u.age, u.bio, u.photo_id, u.username, u.vip_until
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.is_active = 1
              AND e.expires_at > ?
              AND u.is_banned = 0
              AND e.city_lower = ?
              AND e.id NOT IN (
                  SELECT event_id FROM responses WHERE responder_id = ?
              )
            ORDER BY (e.boosted_until > ?) DESC, e.created_at DESC
        """, (now, city_lower, viewer_id, now)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_active_cities(limit: int = 8) -> list[tuple[str, int]]:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT e.city, COUNT(*) as cnt
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.is_active = 1 AND e.expires_at > ? AND u.is_banned = 0
            GROUP BY e.city_lower
            ORDER BY cnt DESC
            LIMIT ?
        """, (now, limit)) as cur:
            return await cur.fetchall()


async def get_event_by_id(event_id: int) -> Optional[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT e.*, u.name, u.age, u.bio, u.photo_id, u.username
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.id = ?
        """, (event_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_user_active_events(user_id: int) -> list[dict[str, Any]]:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM events
            WHERE author_id = ? AND is_active = 1 AND expires_at > ?
            ORDER BY created_at DESC
        """, (user_id, now)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def finish_event(event_id: int, author_id: int) -> tuple[bool, Optional[dict[str, Any]], list[int]]:
    """Завершает движ (is_active = 0) и возвращает список принятых участников."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM events WHERE id = ? AND author_id = ? AND is_active = 1",
            (event_id, author_id),
        ) as cur:
            ev = await cur.fetchone()
            if not ev:
                return False, None, []
            ev_dict = dict(ev)

        async with db.execute(
            "SELECT responder_id FROM responses WHERE event_id = ? AND status = 'accepted'",
            (event_id,),
        ) as cur:
            participants = [r[0] for r in await cur.fetchall()]

        await db.execute("UPDATE events SET is_active = 0 WHERE id = ?", (event_id,))
        await db.commit()
        return True, ev_dict, participants


async def delete_event(event_id: int, author_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id FROM events WHERE id = ? AND author_id = ?",
            (event_id, author_id),
        ) as cur:
            if not await cur.fetchone():
                return False

        await db.execute("DELETE FROM responses WHERE event_id = ?", (event_id,))
        await db.execute("DELETE FROM reports WHERE event_id = ?", (event_id,))
        await db.execute("DELETE FROM events WHERE id = ? AND author_id = ?", (event_id, author_id))
        await db.commit()
        return True


# ================== ОТКЛИКИ И ЖАЛОБЫ ==================
async def count_daily_responses(user_id: int) -> int:
    since = int(time.time()) - 86400
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM responses WHERE responder_id = ? AND created_at > ?",
            (user_id, since),
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def add_response(event_id: int, responder_id: int) -> Optional[int]:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            cur = await db.execute("""
                INSERT INTO responses (event_id, responder_id, status, created_at)
                VALUES (?, ?, 'pending', ?)
            """, (event_id, responder_id, now))
            await db.commit()
            return cur.lastrowid
        except aiosqlite.IntegrityError:
            return None


async def get_response_details(response_id: int) -> Optional[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT r.*, e.author_id, e.category, e.category_code, e.city, e.city_lower, e.description
            FROM responses r
            JOIN events e ON r.event_id = e.id
            WHERE r.id = ?
        """, (response_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def update_response_status(response_id: int, status: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE responses SET status = ? WHERE id = ?", (status, response_id))
        await db.commit()


async def add_report(reporter_id: int, target_user_id: int, event_id: int) -> int:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute("""
                INSERT INTO reports (reporter_id, target_user_id, event_id, created_at)
                VALUES (?, ?, ?, ?)
            """, (reporter_id, target_user_id, event_id, now))
            await db.commit()
        except aiosqlite.IntegrityError:
            pass
        async with db.execute(
            "SELECT COUNT(*) FROM reports WHERE target_user_id = ?",
            (target_user_id,),
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


# ================== РЕКЛАМА ЗАВЕДЕНИЙ ==================
async def add_ad(city_lower: str, category_code: str, ad_text: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO ads (city_lower, category_code, ad_text, is_active) VALUES (?, ?, ?, 1)",
            (city_lower.strip().lower(), category_code.strip().lower(), ad_text.strip()),
        )
        await db.commit()
        return cur.lastrowid


async def get_all_ads() -> list[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM ads WHERE is_active = 1 ORDER BY id DESC") as cur:
            return [dict(r) for r in await cur.fetchall()]


async def delete_ad(ad_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM ads WHERE id = ?", (ad_id,))
        await db.commit()


async def get_matching_ad(city_lower: str, category_code: str) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT ad_text FROM ads
            WHERE is_active = 1
              AND (city_lower = ? OR city_lower = 'all')
              AND (category_code = ? OR category_code = 'all')
            ORDER BY (city_lower = ?) DESC, (category_code = ?) DESC, RANDOM()
            LIMIT 1
        """, (city_lower, category_code, city_lower, category_code)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None


# ================== ОПЛАТА В РУБЛЯХ (СБП) ==================
async def create_payment_request(
    user_id: int,
    item_type: str,
    target_id: int,
    amount_rub: int,
) -> int:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO payments (user_id, item_type, target_id, amount_rub, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
        """, (user_id, item_type, target_id, amount_rub, now))
        await db.commit()
        return cur.lastrowid


async def get_payment_request(payment_id: int) -> Optional[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT p.*, u.name, u.username
            FROM payments p
            LEFT JOIN users u ON p.user_id = u.user_id
            WHERE p.id = ?
        """, (payment_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def update_payment_status(payment_id: int, status: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE payments SET status = ? WHERE id = ?", (status, payment_id))
        await db.commit()


async def get_pending_payments() -> list[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT p.*, u.name, u.username
            FROM payments p
            LEFT JOIN users u ON p.user_id = u.user_id
            WHERE p.status = 'pending'
            ORDER BY p.created_at DESC
            LIMIT 15
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ================== РАДАР И СТАТИСТИКА ==================
async def get_radar_subscribers(city_lower: str, exclude_user_id: int) -> list[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT user_id FROM users
            WHERE city_lower = ? AND radar_enabled = 1 AND is_banned = 0 AND user_id != ?
        """, (city_lower, exclude_user_id)) as cur:
            return [row[0] for row in await cur.fetchall()]


async def get_stats(city_lower: Optional[str] = None) -> dict[str, int]:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users WHERE is_banned = 0") as cur:
            total_users = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM events WHERE is_active = 1 AND expires_at > ?",
            (now,),
        ) as cur:
            total_events = (await cur.fetchone())[0]

        city_events = 0
        city_users = 0
        if city_lower:
            async with db.execute(
                "SELECT COUNT(*) FROM events WHERE is_active = 1 AND expires_at > ? AND city_lower = ?",
                (now, city_lower),
            ) as cur:
                city_events = (await cur.fetchone())[0]
            async with db.execute(
                "SELECT COUNT(*) FROM users WHERE is_banned = 0 AND city_lower = ?",
                (city_lower,),
            ) as cur:
                city_users = (await cur.fetchone())[0]

        return {
            "total_users": total_users,
            "total_events": total_events,
            "city_events": city_events,
            "city_users": city_users,
        }


async def get_all_user_ids(city_lower: Optional[str] = None) -> list[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        if city_lower:
            async with db.execute(
                "SELECT user_id FROM users WHERE is_banned = 0 AND city_lower = ?",
                (city_lower,),
            ) as cur:
                return [r[0] for r in await cur.fetchall()]
        async with db.execute("SELECT user_id FROM users WHERE is_banned = 0") as cur:
            return [r[0] for r in await cur.fetchall()]