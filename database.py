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
DB_TIMEOUT = 15.0


def _connect() -> aiosqlite.Connection:
    return aiosqlite.connect(DB_PATH, timeout=DB_TIMEOUT)


async def init_db() -> None:
    async with _connect() as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
        await db.execute("PRAGMA temp_store=MEMORY;")
        await db.execute("PRAGMA cache_size=-8000;")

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
                day_pass_until INTEGER DEFAULT 0,
                last_free_super_at INTEGER DEFAULT 0,
                karma INTEGER DEFAULT 0,
                completed_events INTEGER DEFAULT 0,
                ui_msg_id INTEGER DEFAULT 0,
                on_main_menu INTEGER DEFAULT 0,
                referrer_id INTEGER DEFAULT 0,
                referrals_count INTEGER DEFAULT 0,
                radar_cats TEXT NOT NULL DEFAULT '',
                free_until INTEGER DEFAULT 0,
                free_mood TEXT NOT NULL DEFAULT '',
                last_seen_at INTEGER DEFAULT 0,
                last_digest_at INTEGER DEFAULT 0,
                free_boosts INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL
            )
        """)
        for alter_sql in (
            "ALTER TABLE users ADD COLUMN bio TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN vip_until INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN day_pass_until INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_free_super_at INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN karma INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN ui_msg_id INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN on_main_menu INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN referrer_id INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN referrals_count INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN free_boosts INTEGER DEFAULT 0",
        ):
            try:
                await db.execute(alter_sql)
            except aiosqlite.OperationalError:
                pass

        completed_col_added = False
        try:
            await db.execute("ALTER TABLE users ADD COLUMN completed_events INTEGER DEFAULT 0")
            completed_col_added = True
        except aiosqlite.OperationalError:
            pass

        for alter_sql in (
            "ALTER TABLE users ADD COLUMN radar_cats TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN free_until INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN free_mood TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE users ADD COLUMN last_seen_at INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_digest_at INTEGER DEFAULT 0",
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
                spot TEXT NOT NULL DEFAULT '',
                reminded_2h INTEGER DEFAULT 0,
                boosted_until INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                FOREIGN KEY (author_id) REFERENCES users (user_id)
            )
        """)
        for alter_sql in (
            "ALTER TABLE events ADD COLUMN category_code TEXT NOT NULL DEFAULT 'other'",
            "ALTER TABLE events ADD COLUMN boosted_until INTEGER DEFAULT 0",
            "ALTER TABLE events ADD COLUMN spot TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE events ADD COLUMN reminded_2h INTEGER DEFAULT 0",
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
                is_super INTEGER DEFAULT 0,
                message_text TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                UNIQUE(event_id, responder_id),
                FOREIGN KEY (event_id) REFERENCES events (id),
                FOREIGN KEY (responder_id) REFERENCES users (user_id)
            )
        """)
        for alter_sql in (
            "ALTER TABLE responses ADD COLUMN is_super INTEGER DEFAULT 0",
            "ALTER TABLE responses ADD COLUMN message_text TEXT DEFAULT ''",
        ):
            try:
                await db.execute(alter_sql)
            except aiosqlite.OperationalError:
                pass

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
                extra_text TEXT DEFAULT '',
                status TEXT DEFAULT 'pending',
                created_at INTEGER NOT NULL
            )
        """)
        try:
            await db.execute("ALTER TABLE payments ADD COLUMN extra_text TEXT DEFAULT ''")
        except aiosqlite.OperationalError:
            pass

        if completed_col_added:
            await db.execute("""
                UPDATE users
                SET completed_events = (
                    SELECT COUNT(*) FROM (
                        SELECT e.id AS event_id
                        FROM events e
                        WHERE e.author_id = users.user_id
                          AND e.is_active = 0
                          AND EXISTS (
                              SELECT 1 FROM responses r
                              WHERE r.event_id = e.id AND r.status = 'accepted'
                          )
                        UNION
                        SELECT e.id AS event_id
                        FROM events e
                        JOIN responses r ON r.event_id = e.id
                        WHERE r.responder_id = users.user_id
                          AND r.status = 'accepted'
                          AND e.is_active = 0
                    )
                )
            """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS hidden_users (
                user_id INTEGER NOT NULL,
                hidden_user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (user_id, hidden_user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                subscriber_id INTEGER NOT NULL,
                target_user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (subscriber_id, target_user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS user_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_user_id INTEGER NOT NULL,
                to_user_id INTEGER NOT NULL,
                event_id INTEGER DEFAULT 0,
                tag_code TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(from_user_id, to_user_id, event_id, tag_code)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS event_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                question_text TEXT NOT NULL,
                answer_text TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                answered_at INTEGER DEFAULT 0,
                FOREIGN KEY (event_id) REFERENCES events (id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS profile_views (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                viewer_id INTEGER NOT NULL,
                target_user_id INTEGER NOT NULL,
                view_day TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(viewer_id, target_user_id, view_day)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS city_posters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                city TEXT NOT NULL,
                city_lower TEXT NOT NULL,
                title TEXT NOT NULL,
                category_code TEXT NOT NULL DEFAULT 'walk',
                when_text TEXT NOT NULL,
                spot TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                is_active INTEGER DEFAULT 1,
                created_at INTEGER NOT NULL
            )
        """)
        async with db.execute("SELECT COUNT(*) FROM city_posters") as cur:
            poster_cnt = (await cur.fetchone())[0]
        if poster_cnt == 0:
            now_ts = int(time.time())
            seed_posters = [
                ("Воткинск", "воткинск", "🎄 Новогодняя ёлка и прогулка по центру", "walk", "Сегодня и завтра вечером", "Центральная площадь", "Собраться компанией на горячий кофе и прогулку под огнями", now_ts),
                ("Воткинск", "воткинск", "🎬 Новогодние кинопремьеры", "cinema", "На этих выходных", "Кинотеатр", "Пойти на вечерний сеанс вместе — веселее, чем одному", now_ts),
                ("Все города", "all", "🎲 Открытый вечер настолок и общения", "game", "Пт–Вс, 19:00", "Антикафе / кофейня", "Ищем компанию на Мафию, Бункер или просто поболтать за кофе", now_ts),
            ]
            await db.executemany("""
                INSERT INTO city_posters (city, city_lower, title, category_code, when_text, spot, description, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            """, seed_posters)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                delete_at INTEGER NOT NULL,
                UNIQUE(chat_id, message_id)
            )
        """)
        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_events_feed ON events(city_lower, is_active, expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_events_author ON events(author_id, is_active, expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_responses_event_status ON responses(event_id, status)",
            "CREATE INDEX IF NOT EXISTS idx_responses_responder ON responses(responder_id, created_at)",
            "CREATE INDEX IF NOT EXISTS idx_users_city_banned ON users(city_lower, is_banned)",
            "CREATE INDEX IF NOT EXISTS idx_users_free ON users(city_lower, free_until)",
            "CREATE INDEX IF NOT EXISTS idx_questions_event ON event_questions(event_id)",
            "CREATE INDEX IF NOT EXISTS idx_hidden_user ON hidden_users(user_id)",
            "CREATE INDEX IF NOT EXISTS idx_subs_target ON subscriptions(target_user_id)",
            "CREATE INDEX IF NOT EXISTS idx_tags_to ON user_tags(to_user_id)",
            "CREATE INDEX IF NOT EXISTS idx_views_target_day ON profile_views(target_user_id, view_day)",
        ):
            await db.execute(idx_sql)
        await db.commit()


# ================== ПОЛЬЗОВАТЕЛИ, БАНЫ, VIP И КАРМА ==================
async def get_user(user_id: int) -> Optional[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_all_users() -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT user_id, name, age, city, bio, karma,
                   COALESCE(completed_events, 0) AS completed_events,
                   COALESCE(referrals_count, 0) AS referrals_count,
                   vip_until, photo_id, is_banned
            FROM users
            WHERE COALESCE(is_banned, 0) = 0
            ORDER BY completed_events DESC, karma DESC, created_at DESC
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def is_user_banned(user_id: int) -> bool:
    async with _connect() as db:
        async with db.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return bool(row and row[0] == 1)


async def upsert_user(
    user_id: int,
    username: str,
    name: str,
    age: int,
    city: str,
    bio: str,
    photo_id: str = "",
    referrer_id: int = 0,
) -> dict[str, Any]:
    city_clean = city.strip().title()
    city_lower = city.strip().lower()
    now = int(time.time())
    result: dict[str, Any] = {
        "credited": False,
        "referrer_id": 0,
        "new_count": 0,
        "earned_boost": False,
        "auto_boosted_event": None,
    }

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)) as cur:
            is_existing = await cur.fetchone() is not None

        valid_ref = 0
        if not is_existing and referrer_id and referrer_id != user_id:
            async with db.execute(
                "SELECT user_id FROM users WHERE user_id = ? AND is_banned = 0",
                (referrer_id,),
            ) as cur:
                if await cur.fetchone():
                    valid_ref = referrer_id

        await db.execute("""
            INSERT INTO users (
                user_id, username, name, age, city, city_lower,
                bio, photo_id, referrer_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                name = excluded.name,
                age = excluded.age,
                city = excluded.city,
                city_lower = excluded.city_lower,
                bio = excluded.bio,
                photo_id = excluded.photo_id
        """, (user_id, username, name, age, city_clean, city_lower, bio.strip(), photo_id, valid_ref, now))

        if valid_ref:
            await db.execute(
                "UPDATE users SET referrals_count = referrals_count + 1, karma = karma + 2 WHERE user_id = ?",
                (valid_ref,),
            )
            async with db.execute(
                "SELECT referrals_count FROM users WHERE user_id = ?",
                (valid_ref,),
            ) as cur:
                row = await cur.fetchone()
                new_count = row["referrals_count"] if row else 1

            result["credited"] = True
            result["referrer_id"] = valid_ref
            result["new_count"] = new_count

            if new_count % 2 == 0:
                result["earned_boost"] = True
                async with db.execute("""
                    SELECT id, category FROM events
                    WHERE author_id = ? AND is_active = 1 AND expires_at > ? AND boosted_until <= ?
                    ORDER BY created_at DESC
                    LIMIT 1
                """, (valid_ref, now, now)) as cur:
                    ev_row = await cur.fetchone()

                if ev_row:
                    boost_until = now + 86400
                    await db.execute(
                        "UPDATE events SET boosted_until = ?, expires_at = MAX(expires_at, ?) WHERE id = ?",
                        (boost_until, boost_until, ev_row["id"]),
                    )
                    result["auto_boosted_event"] = ev_row["category"]
                else:
                    await db.execute(
                        "UPDATE users SET free_boosts = free_boosts + 1 WHERE user_id = ?",
                        (valid_ref,),
                    )

        await db.commit()
    return result


async def use_free_boost(user_id: int, event_id: int, hours: int = 24) -> bool:
    now = int(time.time())
    boost_until = now + hours * 3600
    async with _connect() as db:
        async with db.execute("SELECT free_boosts FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if not row or row[0] <= 0:
                return False

        async with db.execute(
            "SELECT id FROM events WHERE id = ? AND author_id = ? AND is_active = 1 AND expires_at > ?",
            (event_id, user_id, now),
        ) as cur:
            if not await cur.fetchone():
                return False

        await db.execute("UPDATE users SET free_boosts = free_boosts - 1 WHERE user_id = ?", (user_id,))
        await db.execute(
            "UPDATE events SET boosted_until = ?, expires_at = MAX(expires_at, ?) WHERE id = ?",
            (boost_until, boost_until, event_id),
        )
        await db.commit()
        return True


async def set_user_ui(user_id: int, ui_msg_id: int, on_main_menu: int) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE users SET ui_msg_id = ?, on_main_menu = ? WHERE user_id = ?",
            (ui_msg_id, on_main_menu, user_id),
        )
        await db.commit()


async def get_users_on_main_menu() -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT user_id, ui_msg_id, city, city_lower, radar_enabled, vip_until, day_pass_until, karma
            FROM users
            WHERE is_banned = 0 AND on_main_menu = 1 AND ui_msg_id > 0
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def sync_username(user_id: int, username: str) -> None:
    async with _connect() as db:
        await db.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        await db.commit()


async def toggle_radar(user_id: int) -> int:
    async with _connect() as db:
        async with db.execute("SELECT radar_enabled FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            new_val = 0 if (row and row[0] == 1) else 1
        await db.execute("UPDATE users SET radar_enabled = ? WHERE user_id = ?", (new_val, user_id))
        await db.commit()
        return new_val


async def set_radar_settings(
    user_id: int,
    radar_enabled: Optional[int],
    cats: Optional[list[str]],
) -> tuple[int, list[str]]:
    async with _connect() as db:
        async with db.execute(
            "SELECT radar_enabled, COALESCE(radar_cats, '') FROM users WHERE user_id = ?",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            cur_enabled = int(row[0]) if row and row[0] is not None else 1
            cur_cats_raw = row[1] if row and row[1] else ""

        new_enabled = cur_enabled if radar_enabled is None else (1 if radar_enabled else 0)
        if cats is None:
            saved_cats = [c.strip() for c in cur_cats_raw.split(",") if c.strip() and c.strip() != "all"]
        else:
            saved_cats = list(dict.fromkeys(str(c).strip().lower() for c in cats if str(c).strip() and str(c).strip().lower() != "all"))

        await db.execute(
            "UPDATE users SET radar_enabled = ?, radar_cats = ? WHERE user_id = ?",
            (new_enabled, ",".join(saved_cats), user_id),
        )
        await db.commit()
        return new_enabled, saved_cats


async def hide_user(user_id: int, hidden_user_id: int) -> bool:
    if user_id == hidden_user_id:
        return False
    now = int(time.time())
    async with _connect() as db:
        await db.execute("""
            INSERT OR IGNORE INTO hidden_users (user_id, hidden_user_id, created_at)
            VALUES (?, ?, ?)
        """, (user_id, hidden_user_id, now))
        await db.commit()
        return True


async def unhide_user(user_id: int, hidden_user_id: int) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM hidden_users WHERE user_id = ? AND hidden_user_id = ?",
            (user_id, hidden_user_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_hidden_user_ids(user_id: int) -> list[int]:
    async with _connect() as db:
        async with db.execute(
            "SELECT hidden_user_id FROM hidden_users WHERE user_id = ?",
            (user_id,),
        ) as cur:
            return [int(r[0]) for r in await cur.fetchall()]


async def get_hidden_users(user_id: int) -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT u.user_id, u.name, u.age, u.city, u.photo_id,
                   COALESCE(u.karma, 0) AS karma,
                   COALESCE(u.completed_events, 0) AS completed_events,
                   u.vip_until, h.created_at AS hidden_at
            FROM hidden_users h
            JOIN users u ON u.user_id = h.hidden_user_id
            WHERE h.user_id = ?
            ORDER BY h.created_at DESC
        """, (user_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def grant_vip(user_id: int, days: int = 30) -> int:
    now = int(time.time())
    async with _connect() as db:
        async with db.execute("SELECT vip_until FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            base = max(now, row[0] if row and row[0] else now)
        new_until = base + days * 86400
        await db.execute("UPDATE users SET vip_until = ? WHERE user_id = ?", (new_until, user_id))
        await db.commit()
        return new_until


async def grant_day_pass(user_id: int, hours: int = 24) -> int:
    now = int(time.time())
    async with _connect() as db:
        async with db.execute("SELECT day_pass_until FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            base = max(now, row[0] if row and row[0] else now)
        new_until = base + hours * 3600
        await db.execute("UPDATE users SET day_pass_until = ? WHERE user_id = ?", (new_until, user_id))
        await db.commit()
        return new_until


async def is_user_vip(user_id: int) -> bool:
    user = await get_user(user_id)
    return bool(user and user.get("vip_until", 0) > int(time.time()))


async def has_unlimited_responses(user_id: int) -> bool:
    user = await get_user(user_id)
    if not user:
        return False
    now = int(time.time())
    return (user.get("vip_until", 0) > now) or (user.get("day_pass_until", 0) > now)


async def can_use_vip_free_super(user_id: int) -> bool:
    user = await get_user(user_id)
    if not user:
        return False
    now = int(time.time())
    if user.get("vip_until", 0) <= now:
        return False
    return (now - user.get("last_free_super_at", 0)) >= 86400


async def mark_vip_free_super_used(user_id: int) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE users SET last_free_super_at = ? WHERE user_id = ?",
            (int(time.time()), user_id),
        )
        await db.commit()


async def add_karma(user_id: int, points: int = 1) -> None:
    async with _connect() as db:
        await db.execute("UPDATE users SET karma = karma + ? WHERE user_id = ?", (points, user_id))
        await db.commit()


async def set_ban(user_id: int, banned: int) -> None:
    async with _connect() as db:
        await db.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (banned, user_id))
        if banned:
            await db.execute("UPDATE events SET is_active = 0 WHERE author_id = ?", (user_id,))
        await db.commit()


# ================== ОТЛОЖЕННОЕ УДАЛЕНИЕ СООБЩЕНИЙ (24 ЧАСА) ==================
async def schedule_delete(chat_id: int, message_id: int, delay_seconds: int = 86400) -> None:
    delete_at = int(time.time()) + delay_seconds
    async with _connect() as db:
        await db.execute("""
            INSERT OR REPLACE INTO scheduled_deletions (chat_id, message_id, delete_at)
            VALUES (?, ?, ?)
        """, (chat_id, message_id, delete_at))
        await db.commit()


async def get_due_deletions(limit: int = 100) -> list[dict[str, int]]:
    now = int(time.time())
    async with _connect() as db:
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
    async with _connect() as db:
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
    spot: str = "",
) -> int:
    now = int(time.time())
    expires_at = now + duration_hours * 3600
    city_clean = city.strip().title()
    city_lower = city.strip().lower()
    spot_clean = (spot or "").strip()[:60]
    async with _connect() as db:
        cur = await db.execute("""
            INSERT INTO events (
                author_id, category, category_code, time_label, format_type,
                city, city_lower, description, spot, created_at, expires_at, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (
            author_id, category, category_code, time_label, format_type,
            city_clean, city_lower, description, spot_clean, now, expires_at,
        ))
        await db.commit()
        return cur.lastrowid


async def update_event_description(event_id: int, author_id: int, new_desc: str) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE events SET description = ? WHERE id = ? AND author_id = ? AND is_active = 1",
            (new_desc.strip(), event_id, author_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def update_event_details(
    event_id: int,
    author_id: int,
    new_desc: str,
    new_spot: Optional[str] = None,
) -> bool:
    async with _connect() as db:
        if new_spot is None:
            cur = await db.execute(
                "UPDATE events SET description = ? WHERE id = ? AND author_id = ? AND is_active = 1",
                (new_desc.strip(), event_id, author_id),
            )
        else:
            cur = await db.execute(
                "UPDATE events SET description = ?, spot = ? WHERE id = ? AND author_id = ? AND is_active = 1",
                (new_desc.strip(), new_spot.strip()[:60], event_id, author_id),
            )
        await db.commit()
        return cur.rowcount > 0


async def boost_event(event_id: int, hours: int = 24) -> None:
    now = int(time.time())
    boost_until = now + hours * 3600
    async with _connect() as db:
        await db.execute(
            "UPDATE events SET boosted_until = ?, expires_at = MAX(expires_at, ?) WHERE id = ?",
            (boost_until, boost_until, event_id),
        )
        await db.commit()


async def deactivate_expired_events() -> int:
    now = int(time.time())
    async with _connect() as db:
        cur = await db.execute(
            "UPDATE events SET is_active = 0 WHERE is_active = 1 AND expires_at <= ?",
            (now,),
        )
        await db.commit()
        return cur.rowcount


async def get_feed_events(
    viewer_id: int,
    city_query: str,
    category_code: str = "all",
) -> list[dict[str, Any]]:
    now = int(time.time())
    city_lower = city_query.strip().lower()
    params: list[Any] = [now, city_lower, viewer_id, viewer_id, viewer_id]
    cat_clause = ""
    if category_code and category_code != "all":
        cat_clause = "AND e.category_code = ?"
        params.append(category_code)
    params.append(now)

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(f"""
            SELECT e.*,
                   u.name, u.age, u.bio, u.photo_id, u.username, u.vip_until, u.karma,
                   COALESCE(u.completed_events, 0) AS completed_events,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'pending'), 0) AS pending_count,
                   COALESCE((SELECT COUNT(*) FROM event_questions q WHERE q.event_id = e.id), 0) AS questions_count
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.is_active = 1
              AND e.expires_at > ?
              AND u.is_banned = 0
              AND e.city_lower = ?
              AND e.id NOT IN (SELECT event_id FROM responses WHERE responder_id = ?)
              AND e.id NOT IN (SELECT event_id FROM reports WHERE reporter_id = ?)
              AND e.author_id NOT IN (SELECT hidden_user_id FROM hidden_users WHERE user_id = ?)
              {cat_clause}
            ORDER BY (e.boosted_until > ?) DESC, e.created_at DESC
        """, params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_random_event(viewer_id: int, city_query: Optional[str] = None) -> Optional[dict[str, Any]]:
    now = int(time.time())
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if city_query:
            async with db.execute("""
                SELECT e.*,
                       u.name, u.age, u.bio, u.photo_id, u.username, u.vip_until, u.karma,
                       COALESCE(u.completed_events, 0) AS completed_events,
                       COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count,
                       COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'pending'), 0) AS pending_count,
                       COALESCE((SELECT COUNT(*) FROM event_questions q WHERE q.event_id = e.id), 0) AS questions_count
                FROM events e
                JOIN users u ON e.author_id = u.user_id
                WHERE e.is_active = 1
                  AND e.expires_at > ?
                  AND u.is_banned = 0
                  AND e.author_id != ?
                  AND e.city_lower = ?
                  AND e.id NOT IN (SELECT event_id FROM responses WHERE responder_id = ?)
                  AND e.id NOT IN (SELECT event_id FROM reports WHERE reporter_id = ?)
                  AND e.author_id NOT IN (SELECT hidden_user_id FROM hidden_users WHERE user_id = ?)
                ORDER BY RANDOM()
                LIMIT 1
            """, (now, viewer_id, city_query.strip().lower(), viewer_id, viewer_id, viewer_id)) as cur:
                row = await cur.fetchone()
                if row:
                    return dict(row)

        async with db.execute("""
            SELECT e.*,
                   u.name, u.age, u.bio, u.photo_id, u.username, u.vip_until, u.karma,
                   COALESCE(u.completed_events, 0) AS completed_events,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'pending'), 0) AS pending_count,
                   COALESCE((SELECT COUNT(*) FROM event_questions q WHERE q.event_id = e.id), 0) AS questions_count
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.is_active = 1
              AND e.expires_at > ?
              AND u.is_banned = 0
              AND e.author_id != ?
              AND e.id NOT IN (SELECT event_id FROM responses WHERE responder_id = ?)
              AND e.id NOT IN (SELECT event_id FROM reports WHERE reporter_id = ?)
              AND e.author_id NOT IN (SELECT hidden_user_id FROM hidden_users WHERE user_id = ?)
            ORDER BY RANDOM()
            LIMIT 1
        """, (now, viewer_id, viewer_id, viewer_id, viewer_id)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_active_cities(limit: int = 8) -> list[tuple[str, int]]:
    now = int(time.time())
    async with _connect() as db:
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
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT e.*,
                   u.name, u.age, u.bio, u.photo_id, u.username, u.vip_until, u.karma,
                   COALESCE(u.completed_events, 0) AS completed_events,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'pending'), 0) AS pending_count,
                   COALESCE((SELECT COUNT(*) FROM event_questions q WHERE q.event_id = e.id), 0) AS questions_count
            FROM events e
            JOIN users u ON e.author_id = u.user_id
            WHERE e.id = ?
        """, (event_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_user_active_events(user_id: int) -> list[dict[str, Any]]:
    now = int(time.time())
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT e.*,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'pending'), 0) AS pending_count,
                   COALESCE((SELECT COUNT(*) FROM event_questions q WHERE q.event_id = e.id), 0) AS questions_count
            FROM events e
            WHERE e.author_id = ? AND e.is_active = 1 AND e.expires_at > ?
            ORDER BY e.created_at DESC
        """, (user_id, now)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_user_past_events(user_id: int, limit: int = 8) -> list[dict[str, Any]]:
    now = int(time.time())
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT e.*,
                   COALESCE((SELECT COUNT(*) FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted'), 0) AS accepted_count
            FROM events e
            WHERE e.author_id = ? AND (e.is_active = 0 OR e.expires_at <= ?)
            ORDER BY e.created_at DESC
            LIMIT ?
        """, (user_id, now, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def finish_event(event_id: int, author_id: int) -> tuple[bool, Optional[dict[str, Any]], list[int]]:
    async with _connect() as db:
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
        if participants:
            await db.execute(
                "UPDATE users SET karma = karma + 1, completed_events = COALESCE(completed_events, 0) + 1 WHERE user_id = ?",
                (author_id,),
            )
            unique_participants = list(dict.fromkeys(p for p in participants if p != author_id))
            if unique_participants:
                placeholders = ",".join("?" for _ in unique_participants)
                await db.execute(
                    f"UPDATE users SET completed_events = COALESCE(completed_events, 0) + 1 WHERE user_id IN ({placeholders})",
                    unique_participants,
                )
        await db.commit()
        return True, ev_dict, participants


async def delete_event(event_id: int, author_id: int) -> bool:
    async with _connect() as db:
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
    async with _connect() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM responses WHERE responder_id = ? AND created_at > ?",
            (user_id, since),
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def add_response(
    event_id: int,
    responder_id: int,
    is_super: int = 0,
    message_text: str = "",
) -> Optional[int]:
    now = int(time.time())
    async with _connect() as db:
        try:
            cur = await db.execute("""
                INSERT INTO responses (event_id, responder_id, status, is_super, message_text, created_at)
                VALUES (?, ?, 'pending', ?, ?, ?)
            """, (event_id, responder_id, is_super, message_text.strip(), now))
            await db.commit()
            return cur.lastrowid
        except aiosqlite.IntegrityError:
            return None


async def has_responded(event_id: int, responder_id: int) -> bool:
    async with _connect() as db:
        async with db.execute(
            "SELECT 1 FROM responses WHERE event_id = ? AND responder_id = ?",
            (event_id, responder_id),
        ) as cur:
            return await cur.fetchone() is not None


async def get_response_details(response_id: int) -> Optional[dict[str, Any]]:
    async with _connect() as db:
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
    async with _connect() as db:
        await db.execute("UPDATE responses SET status = ? WHERE id = ?", (status, response_id))
        await db.commit()


async def get_event_responses(event_id: int) -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT r.id, r.event_id, r.responder_id, r.status, r.is_super, r.message_text, r.created_at,
                   u.name, u.age, u.city, u.bio, u.username, u.photo_id, u.vip_until,
                   COALESCE(u.karma, 0) AS karma,
                   COALESCE(u.completed_events, 0) AS completed_events
            FROM responses r
            JOIN users u ON u.user_id = r.responder_id
            WHERE r.event_id = ? AND r.status IN ('pending', 'accepted') AND COALESCE(u.is_banned, 0) = 0
            ORDER BY (r.status = 'pending') DESC, r.is_super DESC, r.created_at DESC
        """, (event_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def add_report(reporter_id: int, target_user_id: int, event_id: int) -> int:
    now = int(time.time())
    async with _connect() as db:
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
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO ads (city_lower, category_code, ad_text, is_active) VALUES (?, ?, ?, 1)",
            (city_lower.strip().lower(), category_code.strip().lower(), ad_text.strip()),
        )
        await db.commit()
        return cur.lastrowid


async def get_all_ads() -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM ads WHERE is_active = 1 ORDER BY id DESC") as cur:
            return [dict(r) for r in await cur.fetchall()]


async def delete_ad(ad_id: int) -> None:
    async with _connect() as db:
        await db.execute("DELETE FROM ads WHERE id = ?", (ad_id,))
        await db.commit()


async def get_matching_ad(city_lower: str, category_code: str) -> Optional[str]:
    async with _connect() as db:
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
    extra_text: str = "",
) -> int:
    now = int(time.time())
    async with _connect() as db:
        cur = await db.execute("""
            INSERT INTO payments (user_id, item_type, target_id, amount_rub, extra_text, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """, (user_id, item_type, target_id, amount_rub, extra_text.strip(), now))
        await db.commit()
        return cur.lastrowid


async def get_payment_request(payment_id: int) -> Optional[dict[str, Any]]:
    async with _connect() as db:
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
    async with _connect() as db:
        await db.execute("UPDATE payments SET status = ? WHERE id = ?", (status, payment_id))
        await db.commit()


async def get_pending_payments() -> list[dict[str, Any]]:
    async with _connect() as db:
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


# ================== РАДАР, МЕГАФОН И СТАТИСТИКА ==================
async def get_radar_subscribers(
    city_lower: str,
    exclude_user_id: int,
    category_code: str = "all",
) -> list[int]:
    cat_clean = (category_code or "all").strip().lower()
    async with _connect() as db:
        async with db.execute("""
            SELECT user_id, COALESCE(radar_cats, '') FROM users
            WHERE city_lower = ?
              AND radar_enabled = 1
              AND is_banned = 0
              AND user_id != ?
              AND user_id NOT IN (SELECT user_id FROM hidden_users WHERE hidden_user_id = ?)
        """, (city_lower, exclude_user_id, exclude_user_id)) as cur:
            rows = await cur.fetchall()

    result: list[int] = []
    for uid, cats_raw in rows:
        if cat_clean == "all" or not cats_raw.strip():
            result.append(int(uid))
        else:
            allowed = {c.strip().lower() for c in cats_raw.split(",") if c.strip()}
            if "all" in allowed or cat_clean in allowed:
                result.append(int(uid))
    return result


async def get_city_users_for_megaphone(city_lower: str, exclude_user_id: int) -> list[int]:
    async with _connect() as db:
        async with db.execute("""
            SELECT user_id FROM users
            WHERE city_lower = ? AND is_banned = 0 AND user_id != ?
        """, (city_lower, exclude_user_id)) as cur:
            return [row[0] for row in await cur.fetchall()]


async def get_stats(city_lower: Optional[str] = None) -> dict[str, int]:
    now = int(time.time())
    async with _connect() as db:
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
    async with _connect() as db:
        if city_lower:
            async with db.execute(
                "SELECT user_id FROM users WHERE is_banned = 0 AND city_lower = ?",
                (city_lower,),
            ) as cur:
                return [r[0] for r in await cur.fetchall()]
        async with db.execute("SELECT user_id FROM users WHERE is_banned = 0") as cur:
            return [r[0] for r in await cur.fetchall()]


# ================== СТАТУС «СВОБОДЕН СЕГОДНЯ» ==================
async def set_free_status(user_id: int, hours: int, mood: str = "") -> tuple[int, str]:
    now = int(time.time())
    if hours <= 0:
        free_until = 0
        mood_clean = ""
    else:
        free_until = now + min(max(1, int(hours)), 12) * 3600
        mood_clean = (mood or "Готов выбраться").strip()[:50]
    async with _connect() as db:
        await db.execute(
            "UPDATE users SET free_until = ?, free_mood = ? WHERE user_id = ?",
            (free_until, mood_clean, user_id),
        )
        await db.commit()
    return free_until, mood_clean


async def get_free_users(viewer_id: int, city_query: str) -> list[dict[str, Any]]:
    now = int(time.time())
    city_lower = (city_query or "").strip().lower()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT user_id, name, age, city, bio, karma,
                   COALESCE(completed_events, 0) AS completed_events,
                   vip_until, photo_id, free_until, COALESCE(free_mood, '') AS free_mood
            FROM users
            WHERE COALESCE(is_banned, 0) = 0
              AND COALESCE(free_until, 0) > ?
              AND city_lower = ?
              AND user_id NOT IN (SELECT hidden_user_id FROM hidden_users WHERE user_id = ?)
            ORDER BY (user_id = ?) DESC, free_until DESC
            LIMIT 25
        """, (now, city_lower, viewer_id, viewer_id)) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ================== МИНИ-АФИША ГОРОДА ==================
async def get_city_posters(city_query: str, limit: int = 6) -> list[dict[str, Any]]:
    city_lower = (city_query or "").strip().lower()
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM city_posters
            WHERE is_active = 1 AND (city_lower = ? OR city_lower = 'all')
            ORDER BY (city_lower = ?) DESC, id DESC
            LIMIT ?
        """, (city_lower, city_lower, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def add_poster(
    city: str,
    title: str,
    category_code: str,
    when_text: str,
    spot: str = "",
    description: str = "",
) -> int:
    now = int(time.time())
    city_clean = city.strip().title() if city.strip().lower() != "all" else "Все города"
    city_lower = city.strip().lower()
    async with _connect() as db:
        cur = await db.execute("""
            INSERT INTO city_posters (city, city_lower, title, category_code, when_text, spot, description, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
        """, (city_clean, city_lower, title.strip(), category_code.strip().lower(), when_text.strip(), spot.strip(), description.strip(), now))
        await db.commit()
        return cur.lastrowid


# ================== «СВОИ ЛЮДИ» (ПОДПИСКИ) ==================
async def subscribe_user(subscriber_id: int, target_user_id: int) -> bool:
    if subscriber_id == target_user_id:
        return False
    now = int(time.time())
    async with _connect() as db:
        await db.execute("""
            INSERT OR IGNORE INTO subscriptions (subscriber_id, target_user_id, created_at)
            VALUES (?, ?, ?)
        """, (subscriber_id, target_user_id, now))
        await db.commit()
        return True


async def unsubscribe_user(subscriber_id: int, target_user_id: int) -> bool:
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM subscriptions WHERE subscriber_id = ? AND target_user_id = ?",
            (subscriber_id, target_user_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def is_subscribed(subscriber_id: int, target_user_id: int) -> bool:
    async with _connect() as db:
        async with db.execute(
            "SELECT 1 FROM subscriptions WHERE subscriber_id = ? AND target_user_id = ?",
            (subscriber_id, target_user_id),
        ) as cur:
            return await cur.fetchone() is not None


async def get_subscribers(target_user_id: int) -> list[int]:
    async with _connect() as db:
        async with db.execute("""
            SELECT s.subscriber_id
            FROM subscriptions s
            JOIN users u ON u.user_id = s.subscriber_id
            WHERE s.target_user_id = ?
              AND COALESCE(u.is_banned, 0) = 0
              AND s.subscriber_id NOT IN (SELECT user_id FROM hidden_users WHERE hidden_user_id = ?)
        """, (target_user_id, target_user_id)) as cur:
            return [int(r[0]) for r in await cur.fetchall()]


async def get_subscribers_count(target_user_id: int) -> int:
    async with _connect() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE target_user_id = ?",
            (target_user_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


# ================== ТЕГИ-ВПЕЧАТЛЕНИЯ И АЧИВКИ ==================
async def add_user_tags(from_user_id: int, to_user_id: int, tag_codes: list[str], event_id: int = 0) -> int:
    if from_user_id == to_user_id:
        return 0
    now = int(time.time())
    added = 0
    async with _connect() as db:
        for code in tag_codes[:2]:
            c = str(code).strip().lower()
            if not c:
                continue
            try:
                await db.execute("""
                    INSERT INTO user_tags (from_user_id, to_user_id, event_id, tag_code, created_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (from_user_id, to_user_id, int(event_id or 0), c, now))
                added += 1
            except aiosqlite.IntegrityError:
                pass
        await db.commit()
    return added


async def get_user_tags_summary(user_id: int) -> list[dict[str, Any]]:
    async with _connect() as db:
        async with db.execute("""
            SELECT tag_code, COUNT(*) AS cnt
            FROM user_tags
            WHERE to_user_id = ?
            GROUP BY tag_code
            ORDER BY cnt DESC, tag_code ASC
        """, (user_id,)) as cur:
            return [{"code": r[0], "count": int(r[1])} for r in await cur.fetchall()]


async def get_user_achievement_stats(user_id: int) -> dict[str, Any]:
    async with _connect() as db:
        async with db.execute("SELECT created_at FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            created_at = int(row[0]) if row and row[0] else int(time.time())

        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE created_at <= ?",
            (created_at,),
        ) as cur:
            user_order = int((await cur.fetchone())[0])

        async with db.execute("""
            SELECT category_code, COUNT(*) AS cnt FROM (
                SELECT e.id, e.category_code
                FROM events e
                WHERE e.author_id = ? AND e.is_active = 0
                  AND EXISTS (SELECT 1 FROM responses r WHERE r.event_id = e.id AND r.status = 'accepted')
                UNION
                SELECT e.id, e.category_code
                FROM events e
                JOIN responses r ON r.event_id = e.id
                WHERE r.responder_id = ? AND r.status = 'accepted' AND e.is_active = 0
            )
            GROUP BY category_code
        """, (user_id, user_id)) as cur:
            cat_counts = {str(r[0]): int(r[1]) for r in await cur.fetchall()}

        async with db.execute("SELECT COUNT(*) FROM user_tags WHERE to_user_id = ?", (user_id,)) as cur:
            total_tags = int((await cur.fetchone())[0])

        async with db.execute("SELECT COUNT(*) FROM subscriptions WHERE target_user_id = ?", (user_id,)) as cur:
            subs_count = int((await cur.fetchone())[0])

    return {
        "user_order": user_order,
        "category_counts": cat_counts,
        "total_tags": total_tags,
        "subscribers_count": subs_count,
    }


# ================== ИСХОДЯЩИЕ ОТКЛИКИ («КУДА Я ИДУ») ==================
async def get_user_outgoing_responses(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT r.id AS response_id, r.status, r.is_super, r.message_text, r.created_at AS responded_at,
                   e.id AS event_id, e.author_id, e.category, e.category_code, e.city, e.spot,
                   e.time_label, e.format_type, e.description, e.expires_at, e.is_active,
                   u.name AS author_name, u.age AS author_age, u.username AS author_username,
                   u.photo_id AS author_photo_id, u.vip_until AS author_vip_until,
                   COALESCE(u.karma, 0) AS author_karma,
                   COALESCE(u.completed_events, 0) AS author_completed_events
            FROM responses r
            JOIN events e ON e.id = r.event_id
            JOIN users u ON u.user_id = e.author_id
            WHERE r.responder_id = ?
            ORDER BY (r.status = 'accepted' AND e.is_active = 1) DESC, (r.status = 'pending') DESC, r.created_at DESC
            LIMIT ?
        """, (user_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ================== ВОПРОСЫ ПОД КАРТОЧКОЙ ДВИЖА (Q&A) ==================
async def add_event_question(event_id: int, author_id: int, question_text: str) -> int:
    now = int(time.time())
    async with _connect() as db:
        cur = await db.execute("""
            INSERT INTO event_questions (event_id, author_id, question_text, answer_text, created_at, answered_at)
            VALUES (?, ?, ?, '', ?, 0)
        """, (event_id, author_id, question_text.strip()[:160], now))
        await db.commit()
        return cur.lastrowid


async def get_event_questions(event_id: int, limit: int = 20) -> list[dict[str, Any]]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT q.*, u.name AS author_name, u.age AS author_age, u.photo_id, u.vip_until
            FROM event_questions q
            JOIN users u ON u.user_id = q.author_id
            WHERE q.event_id = ? AND COALESCE(u.is_banned, 0) = 0
            ORDER BY q.created_at DESC
            LIMIT ?
        """, (event_id, limit)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def answer_event_question(question_id: int, event_author_id: int, answer_text: str) -> Optional[dict[str, Any]]:
    now = int(time.time())
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT q.*, e.author_id AS event_author_id, e.category, e.city
            FROM event_questions q
            JOIN events e ON e.id = q.event_id
            WHERE q.id = ?
        """, (question_id,)) as cur:
            row = await cur.fetchone()
            if not row or int(row["event_author_id"]) != int(event_author_id):
                return None
            q_dict = dict(row)
        await db.execute(
            "UPDATE event_questions SET answer_text = ?, answered_at = ? WHERE id = ?",
            (answer_text.strip()[:200], now, question_id),
        )
        await db.commit()
        return q_dict


# ================== ПРОСМОТРЫ ПРОФИЛЯ, АКТИВНОСТЬ И ДАЙДЖЕСТ ==================
async def touch_user_seen(user_id: int) -> None:
    now = int(time.time())
    async with _connect() as db:
        await db.execute("UPDATE users SET last_seen_at = ? WHERE user_id = ?", (now, user_id))
        await db.commit()


async def record_profile_view(viewer_id: int, target_user_id: int) -> bool:
    if viewer_id == target_user_id:
        return False
    now = int(time.time())
    day_str = time.strftime("%Y-%m-%d", time.localtime(now))
    async with _connect() as db:
        try:
            await db.execute("""
                INSERT INTO profile_views (viewer_id, target_user_id, view_day, created_at)
                VALUES (?, ?, ?, ?)
            """, (viewer_id, target_user_id, day_str, now))
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False


async def count_today_profile_views(user_id: int) -> int:
    day_str = time.strftime("%Y-%m-%d", time.localtime(time.time()))
    async with _connect() as db:
        async with db.execute(
            "SELECT COUNT(*) FROM profile_views WHERE target_user_id = ? AND view_day = ?",
            (user_id, day_str),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def get_events_expiring_soon(within_seconds: int = 7200) -> list[dict[str, Any]]:
    now = int(time.time())
    limit_ts = now + within_seconds
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT id, author_id, category, city, expires_at
            FROM events
            WHERE is_active = 1
              AND COALESCE(reminded_2h, 0) = 0
              AND expires_at > ?
              AND expires_at <= ?
        """, (now, limit_ts)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def mark_event_reminded_2h(event_id: int) -> None:
    async with _connect() as db:
        await db.execute("UPDATE events SET reminded_2h = 1 WHERE id = ?", (event_id,))
        await db.commit()


async def get_inactive_users_for_digest(inactive_days: int = 3, cooldown_days: int = 5) -> list[dict[str, Any]]:
    now = int(time.time())
    seen_before = now - inactive_days * 86400
    digest_before = now - cooldown_days * 86400
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT u.user_id, u.name, u.city, u.city_lower,
                   (SELECT COUNT(*) FROM events e
                    WHERE e.is_active = 1 AND e.expires_at > ? AND e.city_lower = u.city_lower) AS city_events
            FROM users u
            WHERE COALESCE(u.is_banned, 0) = 0
              AND COALESCE(u.last_seen_at, u.created_at) < ?
              AND COALESCE(u.last_digest_at, 0) < ?
              AND (SELECT COUNT(*) FROM events e
                   WHERE e.is_active = 1 AND e.expires_at > ? AND e.city_lower = u.city_lower) > 0
            LIMIT 40
        """, (now, seen_before, digest_before, now)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def mark_user_digest_sent(user_id: int) -> None:
    async with _connect() as db:
        await db.execute("UPDATE users SET last_digest_at = ? WHERE user_id = ?", (int(time.time()), user_id))
        await db.commit()
