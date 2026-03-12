# -*- coding: utf-8 -*-

import os
from flask import Flask, request
import sqlite3
import time
import logging
from dotenv import load_dotenv
import requests
from datetime import datetime  # Новое

# Загрузка .env с переменными
load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID")  # Новое

DB_PATH = "/etc/wireguard/peers/vpn_users.db"
LOG_PATH = "yookassa_webhook.log"
PEERS_DIR = "/etc/wireguard/peers"

logging.basicConfig(
    filename=LOG_PATH,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt='%Y-%m-%d %H:%M:%S'
)

app = Flask(__name__)

def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS payments_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tg_id INTEGER,
        order_id TEXT,
        amount INTEGER,
        paid_at INTEGER
    )
    """)
    conn.commit()
    conn.close()

init_db()

def send_vpn_access_via_api(tg_id):
    tg_id = int(tg_id)
    config_path = os.path.join(PEERS_DIR, f"tg{tg_id}.conf")
    qr_path = os.path.join(PEERS_DIR, f"tg{tg_id}.png")

    # Проверяем наличие файлов перед отправкой
    if not os.path.isfile(config_path):
        logging.error(f"Конфиг-файл {config_path} не найден для пользователя {tg_id}")
        return False
    if not os.path.isfile(qr_path):
        logging.error(f"QR-код {qr_path} не найден для пользователя {tg_id}")
        return False

    # Отправляем файл конфига
    url_doc = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument"
    with open(config_path, "rb") as doc:
        resp = requests.post(url_doc, data={
            "chat_id": tg_id,
            "caption": "Ваш конфиг для VPN-доступа. Сохраните этот файл и импортируйте его в приложение WireGuard."
        }, files={"document": doc})
        logging.info(f"Отправка конфига пользователю {tg_id}: статус {resp.status_code}")

    # Отправляем QR-код
    url_photo = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    with open(qr_path, "rb") as photo:
        resp = requests.post(url_photo, data={
            "chat_id": tg_id,
            "caption": "Ваш QR-код для быстрой настройки WireGuard. Отсканируйте его в приложении."
        }, files={"photo": photo})
        logging.info(f"Отправка QR-кода пользователю {tg_id}: статус {resp.status_code}")

    return True

# --------- НОВОЕ: функция отправки уведомления админу -----------
def notify_admin_success_payment(tg_id, amount_value, order_id, days, paid_until):
    """
    Отправка уведомления админу о новой успешной оплате.
    """
    if not ADMIN_USER_ID or not TELEGRAM_BOT_TOKEN:
        logging.warning("Не задан ADMIN_USER_ID или BOT_TOKEN для уведомлений")
        return
    try:
        msg = (
            f"💸 <b>Успешная оплата!</b>\n"
            f"Пользователь <a href='tg://user?id={tg_id}'>{tg_id}</a>\n"
            f"Тариф: <b>{days} дней</b>\n"
            f"Сумма: <b>{amount_value}</b> руб.\n"
            f"order_id: <code>{order_id}</code>\n"
            f"Доступ продлён до: <b>{datetime.utcfromtimestamp(paid_until).strftime('%d.%m.%Y %H:%M')}</b>"
        )
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = {
            "chat_id": ADMIN_USER_ID,
            "text": msg,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        resp = requests.post(url, data=data, timeout=5)
        logging.info(f"Уведомление админу об оплате отправлено: статус {resp.status_code}")
    except Exception as e:
        logging.error(f"Ошибка при отправке уведомления админу: {e}")

# ---------------------------------------------------------------

@app.route('/pay_success')
def pay_success():
    return "Спасибо за оплату! Теперь Вы можете вернуться в Telegram-бот."

@app.route('/yookassa_webhook', methods=['POST'])
def yookassa_webhook():
    try:
        data = request.get_json()
        if not data or data.get("event") != "payment.succeeded":
            logging.warning(f"Invalid event or no data: {data}")
            return 'bad', 400

        payment_object = data.get("object", {})
        metadata = payment_object.get("metadata", {})
        order_id = metadata.get("order_id")
        tg_id = metadata.get("tg_id")
        amount_value = payment_object.get("amount", {}).get("value")

        if not order_id or not tg_id or not amount_value:
            logging.warning(f"No order_id, tg_id, or amount: {metadata}")
            return 'bad', 400

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT tg_id, days FROM orders WHERE order_id=?", (order_id,))
        row = cursor.fetchone()
        if not row:
            logging.warning(f"Order not found: {order_id}")
            conn.close()
            return 'bad', 400

        tg_id_db, days = row
        now = int(time.time())
        cursor.execute("SELECT paid_until FROM users WHERE tg_id=?", (tg_id_db,))
        urow = cursor.fetchone()
        paid_until = now + days*24*3600
        if urow and urow[0] and urow[0] > now:
            paid_until = urow[0] + days*24*3600
        cursor.execute("UPDATE users SET paid_until=? WHERE tg_id=?", (paid_until, tg_id_db))

        cursor.execute("""
            INSERT INTO payments_history (tg_id, order_id, amount, paid_at)
            VALUES (?, ?, ?, ?)
        """, (tg_id_db, order_id, int(float(amount_value)), now))
        conn.commit()
        conn.close()
        logging.info(f"Платёж подтвержден и доступ продлён для пользователя {tg_id_db} на {days} дней")

        # Сразу отправляем VPN-доступ пользователю!
        if send_vpn_access_via_api(tg_id_db):
            logging.info(f"Конфиг и QR успешно отправлены пользователю {tg_id_db}")
        else:
            logging.error(f"Не удалось отправить конфиг/QR пользователю {tg_id_db}")

        # --------- НОВОЕ: Уведомляем админа об успешной оплате ----------
        notify_admin_success_payment(
            tg_id=tg_id_db,
            amount_value=amount_value,
            order_id=order_id,
            days=days,
            paid_until=paid_until,
        )
        # ---------------------------------------------------------------

        return 'ok', 200

    except Exception as e:
        logging.error(f"Ошибка обработки webhook: {e}", exc_info=True)
        return 'bad', 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8989)
