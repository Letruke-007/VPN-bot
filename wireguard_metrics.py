from flask import Flask, Response
import sqlite3
import time

app = Flask(__name__)
DB_PATH = "etc/wireguard/peers/vpn_users.db"
TRIAL_PERIOD_SECONDS = 24 * 3600   # 24 ���� (��� ������� �� ���� ����)

def get_user_stats():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    now = int(time.time())

    # ��� ������������
    cur.execute("SELECT tg_id, trial_start, paid_until FROM users")
    users = cur.fetchall()
    all_tg_ids = set(u[0] for u in users)

    # ��� ������� ������ � �� ������� �����
    cur.execute("SELECT DISTINCT tg_id FROM payments_history")
    paid_tg_ids = set(row[0] for row in cur.fetchall())

    # ���-�� �������� �������� � ����� �����
    cur.execute("SELECT COUNT(*), SUM(amount) FROM payments_history")
    payment_stats = cur.fetchone()
    payment_count = payment_stats[0] or 0
    payment_sum = payment_stats[1] or 0

    total = len(users)
    paid_active = 0
    paid_expired = 0
    ever_paid = len(paid_tg_ids)
    never_paid = len(all_tg_ids - paid_tg_ids)
    trial_active = 0
    trial_expired = 0
    free = 0

    for tg_id, trial_start, paid_until in users:
        if paid_until and paid_until > now:
            paid_active += 1
        elif paid_until and paid_until <= now:
            paid_expired += 1

        # ������� ������ � free � ������ ��� ������� �� ���������
        if tg_id not in paid_tg_ids:
            if trial_start and (trial_start + TRIAL_PERIOD_SECONDS > now):
                trial_active += 1
            elif trial_start and (trial_start + TRIAL_PERIOD_SECONDS <= now):
                trial_expired += 1
            else:
                free += 1

    conn.close()
    return {
        "total": total,
        "paid_active": paid_active,
        "paid_expired": paid_expired,
        "ever_paid": ever_paid,
        "never_paid": never_paid,
        "trial_active": trial_active,
        "trial_expired": trial_expired,
        "free": free,
        "payment_count": payment_count,
        "payment_sum": payment_sum
    }

@app.route("/vpn_metrics")
def vpn_metrics():
    stats = get_user_stats()
    metrics = f"""
# HELP vpn_total_users Total number of users
# TYPE vpn_total_users gauge
vpn_total_users {stats['total']}
# HELP vpn_paid_active_users Users with active paid subscription
# TYPE vpn_paid_active_users gauge
vpn_paid_active_users {stats['paid_active']}
# HELP vpn_paid_expired_users Users with expired paid subscription
# TYPE vpn_paid_expired_users gauge
vpn_paid_expired_users {stats['paid_expired']}
# HELP vpn_ever_paid_users Users who ever paid (from payments_history)
# TYPE vpn_ever_paid_users gauge
vpn_ever_paid_users {stats['ever_paid']}
# HELP vpn_never_paid_users Users who never paid
# TYPE vpn_never_paid_users gauge
vpn_never_paid_users {stats['never_paid']}
# HELP vpn_trial_active_users Users with active (not expired) trial and never paid
# TYPE vpn_trial_active_users gauge
vpn_trial_active_users {stats['trial_active']}
# HELP vpn_trial_expired_users Users with expired trial and never paid
# TYPE vpn_trial_expired_users gauge
vpn_trial_expired_users {stats['trial_expired']}
# HELP vpn_free_users Users who never paid and never activated trial
# TYPE vpn_free_users gauge
vpn_free_users {stats['free']}
# HELP vpn_payments_total_count Total count of successful payments
# TYPE vpn_payments_total_count counter
vpn_payments_total_count {stats['payment_count']}
# HELP vpn_payments_total_sum Total sum of successful payments (in RUB)
# TYPE vpn_payments_total_sum counter
vpn_payments_total_sum {stats['payment_sum']}
"""
    return Response(metrics, mimetype="text/plain")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=9590)
