from datetime import datetime, timezone, timedelta
import sqlite3, os

TRIAL_DAYS = 30                     # бесплатный пробный период
MONTHLY_BONUS_DAYS = 1              # ежемесячный бесплатный день
MONTHLY_BONUS_HOUR_UTC = 6          # во сколько UTC проверяем/начисляем

DB_PATH = os.getenv("DATABASE_PATH", "bot.db")

def now_utc():
    return datetime.now(timezone.utc)

def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def parse_iso(s: str | None) -> datetime | None:
    if not s: return None
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)

def with_conn():
    return sqlite3.connect(DB_PATH, timeout=30)

def get_user(cur, tg_id: int):
    cur.execute("SELECT id, tg_id, username, access_until, is_trial_used, last_monthly_bonus_ym FROM users WHERE tg_id=?", (tg_id,))
    row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0], "tg_id": row[1], "username": row[2],
        "access_until": row[3], "is_trial_used": int(row[4] or 0),
        "last_monthly_bonus_ym": row[5]
    }

def ensure_user(cur, tg_id: int, username: str | None):
    cur.execute("SELECT id FROM users WHERE tg_id=?", (tg_id,))
    r = cur.fetchone()
    if r:
        cur.execute("UPDATE users SET username=?, updated_at=datetime('now') WHERE id=?", (username, r[0]))
        return r[0]
    cur.execute("INSERT INTO users(tg_id, username, is_trial_used, created_at, updated_at) VALUES(?, ?, 0, datetime('now'), datetime('now'))", (tg_id, username))
    return cur.lastrowid

def set_access_until(cur, user_id: int, dt_until: datetime):
    cur.execute("UPDATE users SET access_until=?, updated_at=datetime('now') WHERE id=?", (to_iso(dt_until), user_id))

def bump_access(cur, user_id: int, days: int):
    cur.execute("SELECT access_until FROM users WHERE id=?", (user_id,))
    row = cur.fetchone()
    now = now_utc()
    base = parse_iso(row[0]) if row and row[0] else None
    start = base if (base and base > now) else now
    new_until = start + timedelta(days=days)
    set_access_until(cur, user_id, new_until)
    return new_until

def mark_trial_used(cur, user_id: int):
    cur.execute("UPDATE users SET is_trial_used=1, updated_at=datetime('now') WHERE id=?", (user_id,))

def set_last_bonus_month(cur, user_id: int, ym: str):
    cur.execute("UPDATE users SET last_monthly_bonus_ym=?, updated_at=datetime('now') WHERE id=?", (ym, user_id))

def is_active(access_until: str | None) -> bool:
    if not access_until: return False
    return parse_iso(access_until) > now_utc()
