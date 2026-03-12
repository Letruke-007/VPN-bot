#!/usr/bin/env python3
import os
import sqlite3
import time
from contextlib import closing

from flask import Flask, Response, jsonify


app = Flask(__name__)

DB_PATH = os.getenv("DATABASE_PATH", "/etc/wireguard/peers/vpn_users.db")
METRICS_PATH = os.getenv("METRICS_PATH", "/metrics")
PORT = int(os.getenv("METRICS_PORT", "9590"))
TRIAL_PERIOD_SECONDS = int(os.getenv("TRIAL_PERIOD_SECONDS", str(30 * 24 * 3600)))


def table_exists(cursor: sqlite3.Cursor, table_name: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table_name,),
    )
    return cursor.fetchone() is not None


def get_user_stats() -> dict[str, int]:
    now = int(time.time())

    with closing(sqlite3.connect(DB_PATH)) as conn:
        cursor = conn.cursor()

        users: list[tuple[int, int | None, int | None]] = []
        if table_exists(cursor, "users"):
            cursor.execute("SELECT tg_id, trial_start, paid_until FROM users")
            users = cursor.fetchall()

        paid_tg_ids: set[int] = set()
        payment_count = 0
        payment_sum = 0
        if table_exists(cursor, "payments_history"):
            cursor.execute("SELECT DISTINCT tg_id FROM payments_history")
            paid_tg_ids = {row[0] for row in cursor.fetchall()}

            cursor.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payments_history")
            row = cursor.fetchone()
            payment_count = int(row[0] or 0)
            payment_sum = int(row[1] or 0)

    total = len(users)
    paid_active = 0
    paid_expired = 0
    trial_active = 0
    trial_expired = 0
    free = 0

    all_tg_ids = {row[0] for row in users}

    for tg_id, trial_start, paid_until in users:
        if paid_until and paid_until > now:
            paid_active += 1
        elif paid_until and paid_until <= now:
            paid_expired += 1

        if tg_id in paid_tg_ids:
            continue

        if trial_start and trial_start + TRIAL_PERIOD_SECONDS > now:
            trial_active += 1
        elif trial_start and trial_start + TRIAL_PERIOD_SECONDS <= now:
            trial_expired += 1
        else:
            free += 1

    return {
        "vpn_total_users": total,
        "vpn_paid_active_users": paid_active,
        "vpn_paid_expired_users": paid_expired,
        "vpn_ever_paid_users": len(paid_tg_ids),
        "vpn_never_paid_users": len(all_tg_ids - paid_tg_ids),
        "vpn_trial_active_users": trial_active,
        "vpn_trial_expired_users": trial_expired,
        "vpn_free_users": free,
        "vpn_payments_total_count": payment_count,
        "vpn_payments_total_sum": payment_sum,
    }


def render_metrics(stats: dict[str, int]) -> str:
    metric_meta = {
        "vpn_total_users": ("gauge", "Total number of users"),
        "vpn_paid_active_users": ("gauge", "Users with active paid subscription"),
        "vpn_paid_expired_users": ("gauge", "Users with expired paid subscription"),
        "vpn_ever_paid_users": ("gauge", "Users who ever paid"),
        "vpn_never_paid_users": ("gauge", "Users who never paid"),
        "vpn_trial_active_users": ("gauge", "Users with active trial and no payments"),
        "vpn_trial_expired_users": ("gauge", "Users with expired trial and no payments"),
        "vpn_free_users": ("gauge", "Users without payments and without active trial"),
        "vpn_payments_total_count": ("counter", "Total count of successful payments"),
        "vpn_payments_total_sum": ("counter", "Total sum of successful payments in RUB"),
    }

    lines: list[str] = []
    for metric_name, value in stats.items():
        metric_type, help_text = metric_meta[metric_name]
        lines.append(f"# HELP {metric_name} {help_text}")
        lines.append(f"# TYPE {metric_name} {metric_type}")
        lines.append(f"{metric_name} {value}")
    lines.append("")
    return "\n".join(lines)


@app.get("/healthz")
def healthcheck():
    return jsonify({"status": "ok"})


@app.get("/metrics")
@app.get(METRICS_PATH)
def metrics():
    stats = get_user_stats()
    return Response(render_metrics(stats), mimetype="text/plain; version=0.0.4")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
