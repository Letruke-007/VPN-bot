# -*- coding: utf-8 -*-

import os
import time
import sqlite3
import logging
import asyncio
import subprocess
import threading
import secrets
import re    
import qrcode 
import textwrap

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from yookassa import Payment, Configuration
import uuid
from dotenv import load_dotenv

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from datetime import datetime
from zoneinfo import ZoneInfo

try:
    from sdnotify import SystemdNotifier
except ImportError:
    SystemdNotifier = None

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
YOOKASSA_SHOP_ID = os.getenv("YOOKASSA_SHOP_ID")
YOOKASSA_SECRET_KEY = os.getenv("YOOKASSA_SECRET_KEY")
YOOKASSA_REDIRECT_URL = os.getenv("YOOKASSA_REDIRECT_URL")
SUPPORT_USER_ID = int(os.getenv("SUPPORT_USER_ID") or 123456789)
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID"))

# --- новые настройки для Endpoint WireGuard ---
WG_ENDPOINT_HOST = os.getenv("WG_ENDPOINT_HOST")  # например, домен или IP
WG_ENDPOINT_PORT = os.getenv("WG_ENDPOINT_PORT")  # строка, например "443"
WG_DNS = os.getenv("WG_DNS", "77.88.8.8, 77.88.8.1")

HYSTERIA_SERVER_HOST = os.getenv("HYSTERIA_SERVER_HOST", "fastrussianvpn.duckdns.org")
HYSTERIA_SERVER_PORT = os.getenv("HYSTERIA_SERVER_PORT", "443")
HYSTERIA_PASSWORD = os.getenv("HYSTERIA_PASSWORD", "Letruke27051!")

Configuration.account_id = YOOKASSA_SHOP_ID
Configuration.secret_key = YOOKASSA_SECRET_KEY

GEN_PEER_SCRIPT = "/etc/wireguard/gen_wg_peer.py"
PEERS_DIR = "/etc/wireguard/peers"


# ======== ТРИАЛ: 30 суток =========
TRIAL_DAYS = 30
TRIAL_SECONDS = TRIAL_DAYS * 24 * 3600
DB_PATH = "/etc/wireguard/peers/vpn_users.db"

TARIFFS = [
    ("Неделя", 69, 7),
    ("2 недели", 99, 14),
    ("Месяц", 199, 30),
    ("3 месяца", 549, 90),
    ("6 месяцев", 999, 180),
    ("1 год", 1599, 365),
]

# ---------- Systemd watchdog ----------
 
if SystemdNotifier:
    NOTIFY = SystemdNotifier()
    NOTIFY.notify("READY=1")

def _systemd_watchdog():
    try:
        NOTIFY.notify("READY=1")
        while True:
            NOTIFY.notify("WATCHDOG=1")
            time.sleep(10)
    except Exception:
        pass

threading.Thread(target=_systemd_watchdog, daemon=True).start()

logging.basicConfig(
    filename="vpn_tg_bot.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt='%Y-%m-%d %H:%M:%S'
)

logging.info("Запуск бота.")

# ---------- База данных и миграция ----------
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()
cursor.execute("""
CREATE TABLE IF NOT EXISTS users (
    tg_id INTEGER PRIMARY KEY,
    trial_start INTEGER,
    paid_until INTEGER
)
""")
cursor.execute("""
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    tg_id INTEGER,
    days INTEGER,
    price INTEGER,
    created_at INTEGER
)
""")
conn.commit()

def _column_exists(table: str, col: str) -> bool:
    cursor.execute(f"PRAGMA table_info('{table}')")
    cols = [r[1] for r in cursor.fetchall()]
    return col in cols

def migrate_db():
    # --- прежние тех. колонки
    try:
        if not _column_exists("users", "last_monthly_bonus_ym"):
            cursor.execute("ALTER TABLE users ADD COLUMN last_monthly_bonus_ym TEXT")
            logging.info("DB migrate: добавлен users.last_monthly_bonus_ym")
    except Exception as e:
        logging.warning(f"DB migrate: last_monthly_bonus_ym: {e}")

    try:
        if not _column_exists("users", "created_at"):
            cursor.execute("ALTER TABLE users ADD COLUMN created_at INTEGER")
            cursor.execute("UPDATE users SET created_at=CAST(strftime('%s','now') AS INTEGER) WHERE created_at IS NULL")
            logging.info("DB migrate: добавлен users.created_at и заполнен")
    except Exception as e:
        logging.warning(f"DB migrate: created_at: {e}")

    try:
        if not _column_exists("users", "updated_at"):
            cursor.execute("ALTER TABLE users ADD COLUMN updated_at INTEGER")
            logging.info("DB migrate: добавлен users.updated_at")
    except Exception as e:
        logging.warning(f"DB migrate: updated_at: {e}")

    # --- новые колонки под механику «уведомление → кнопка»
    try:
        if not _column_exists("users", "last_monthly_bonus_notice_ym"):
            cursor.execute("ALTER TABLE users ADD COLUMN last_monthly_bonus_notice_ym TEXT")
            logging.info("DB migrate: добавлен users.last_monthly_bonus_notice_ym")
    except Exception as e:
        logging.warning(f"DB migrate: last_monthly_bonus_notice_ym: {e}")

    try:
        if not _column_exists("users", "bonus_token"):
            cursor.execute("ALTER TABLE users ADD COLUMN bonus_token TEXT")
            logging.info("DB migrate: добавлен users.bonus_token")
    except Exception as e:
        logging.warning(f"DB migrate: bonus_token: {e}")

    try:
        if not _column_exists("users", "bonus_token_ym"):
            cursor.execute("ALTER TABLE users ADD COLUMN bonus_token_ym TEXT")
            logging.info("DB migrate: добавлен users.bonus_token_ym")
    except Exception as e:
        logging.warning(f"DB migrate: bonus_token_ym: {e}")

    conn.commit()

migrate_db()

# ---------- Вспомогательные функции времени ----------
TZ_MOSCOW = ZoneInfo("Europe/Moscow")

def ts_now() -> int:
    return int(time.time())

def human_dt_msk(ts: int | None) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts), TZ_MOSCOW).strftime("%d.%m.%Y %H:%M (Мск)")
    except Exception:
        return str(ts)

def current_ym() -> str:
    return datetime.now(TZ_MOSCOW).strftime("%Y-%m")

# ---------- Статусы доступа ----------
def is_trial_active(tg_id: int) -> bool:
    cursor.execute("SELECT trial_start FROM users WHERE tg_id=?", (tg_id,))
    row = cursor.fetchone()
    if row and row[0]:
        return (ts_now() - int(row[0])) < TRIAL_SECONDS
    return False

def is_paid_active(tg_id: int) -> bool:
    cursor.execute("SELECT paid_until FROM users WHERE tg_id=?", (tg_id,))
    row = cursor.fetchone()
    if row and row[0]:
        return ts_now() < int(row[0])
    return False

def get_paid_until(tg_id: int) -> int:
    cursor.execute("SELECT paid_until FROM users WHERE tg_id=?", (tg_id,))
    row = cursor.fetchone()
    return int(row[0]) if row and row[0] else 0

def set_paid_until(tg_id: int, until_ts: int) -> None:
    cursor.execute(
        "UPDATE users SET paid_until=?, updated_at=? WHERE tg_id=?",
        (int(until_ts), ts_now(), tg_id)
    )
    conn.commit()

def bump_paid_until(tg_id: int, seconds: int) -> int:
    """
    Увеличивает срок оплаченного доступа.
    base = max(now, paid_until or 0); new = base + seconds; записывает и возвращает new.
    """
    now = ts_now()
    current = get_paid_until(tg_id)
    base = max(now, current or 0)
    new_until = base + int(seconds)
    set_paid_until(tg_id, new_until)
    return new_until

# ---------- Клавиатуры ----------
def get_tariffs_keyboard():
    keyboard = []
    for title, price, days in TARIFFS:
        keyboard.append([
            InlineKeyboardButton(
                text=f"{title} — {price} руб.",
                callback_data=f"pay_{days}_{price}"
            )
        ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_renew_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Продлить доступ", callback_data="renew_access")]
        ]
    )

def get_bonus_keyboard(ym: str, token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Получить 1 день", callback_data=f"claim_bonus:{ym}:{token}")]
        ]
    )

# ---------- YooKassa ----------
def create_yookassa_payment(order_id, amount, tg_id):
    amount = "{:.2f}".format(float(amount))
    try:
        payment = Payment.create({
            "amount": {
                "value": str(amount),
                "currency": "RUB"
            },
            "confirmation": {
                "type": "redirect",
                    "return_url": YOOKASSA_REDIRECT_URL
            },
            "capture": True,
            "description": f"VPN оплата для Telegram ID {tg_id}, order {order_id}",
            "metadata": {"order_id": order_id, "tg_id": tg_id},
            "receipt": {
                "customer": {
                    "full_name": "Telegram User",
                    "email": f"{tg_id}@telegram.local"
                },
                "items": [{
                    "description": "Доступ к VPN",
                    "quantity": "1.00",
                    "amount": {"value": str(amount), "currency": "RUB"},
                    "vat_code": 1
                }]
            }
        })
        logging.info(f"Платёж создан: order_id={order_id}, amount={amount}, tg_id={tg_id}")
        return payment.confirmation.confirmation_url
    except Exception as e:
        logging.error("Ошибка создания платежа YooKassa: %s", e, exc_info=True)
        asyncio.create_task(notify_admin(
            f"❌ <b>Не удалось создать платёж YooKassa</b>\n"
            f"Пользователь: <a href='tg://user?id={tg_id}'>{tg_id}</a>\n"
            f"Сумма: {amount} руб."
        ))
        return None

# ---------- Отправка VPN-конфига ----------
async def send_vpn_config(message: types.Message, tg_id: int | None = None):
    # Определяем ID пользователя
    if tg_id is None:
        if message.chat:
            # В приватном чате chat.id == user_id
            tg_id = message.chat.id
        elif message.from_user:
            tg_id = message.from_user.id
        else:
            logging.error("Не удалось определить tg_id в send_vpn_config")
            await message.answer(
                "Не удалось определить ваш Telegram ID. Попробуйте ещё раз или напишите в поддержку."
            )
            return

    base_qr_path = f"{PEERS_DIR}/tg{tg_id}.png"
    base_conf_path = f"{PEERS_DIR}/tg{tg_id}.conf"

    # Пути для "клиентской" версии (с пропатченным Endpoint)
    client_conf_path = f"{PEERS_DIR}/tg{tg_id}_client.conf"
    client_qr_path = f"{PEERS_DIR}/tg{tg_id}_client.png"

    # 1. Если базовые файлы ещё не существуют — генерируем через внешний скрипт
    if not (os.path.exists(base_qr_path) and os.path.exists(base_conf_path)):
        logging.info(f"Генерация профиля WireGuard для пользователя {tg_id}")
        await message.answer("🛠 Генерируем ваш VPN-профиль, подождите несколько секунд...")
        try:
            cmd = ["python3", GEN_PEER_SCRIPT, str(tg_id)]
            if os.geteuid() != 0:
                cmd.insert(0, "sudo")

            result = subprocess.run(
                cmd,
                capture_output=True
            )
            code = result.returncode
        except Exception as e:
            logging.error(f"Ошибка запуска генерации профиля: {e}", exc_info=True)
            await message.answer("Ошибка генерации профиля. Попробуйте позже или напишите админу.")
            return

        if code != 0 or not (os.path.exists(base_qr_path) and os.path.exists(base_conf_path)):
            stderr = ""
            if result.stderr:
                stderr = result.stderr.decode("utf-8", errors="ignore").strip()
            logging.error(f"Не удалось сгенерировать профиль для {tg_id}, код возврата: {code}")
            if stderr:
                logging.error(f"stderr генератора профиля для {tg_id}: {stderr}")
            await message.answer("Ошибка генерации профиля. Попробуйте позже или напишите админу.")
            return

    # 2. Читаем базовый конфиг
    try:
        with open(base_conf_path, "r", encoding="utf-8") as f:
            conf_text = f.read()
    except Exception as e:
        logging.error(f"Не удалось прочитать конфиг WireGuard для {tg_id}: {e}", exc_info=True)
        await message.answer("Ошибка чтения конфигурации. Попробуйте позже или напишите админу.")
        return

    patched_text = conf_text

    if WG_DNS:
        dns_line = f"DNS = {WG_DNS}"
        logging.info(f"Патчим DNS для пользователя {tg_id}: {dns_line}")

        if re.search(r"^DNS\s*=.*$", patched_text, flags=re.MULTILINE):
            patched_text = re.sub(
                r"^DNS\s*=.*$",
                dns_line,
                patched_text,
                flags=re.MULTILINE
            )
        elif "[Interface]" in patched_text:
            patched_text = patched_text.replace("[Interface]", "[Interface]\n" + dns_line, 1)
        else:
            patched_text = "[Interface]\n" + dns_line + "\n\n" + patched_text.lstrip()

    # Если заданы WG_ENDPOINT_HOST и WG_ENDPOINT_PORT — переписываем/добавляем Endpoint
    if WG_ENDPOINT_HOST and WG_ENDPOINT_PORT:
        endpoint_line = f"Endpoint = {WG_ENDPOINT_HOST}:{WG_ENDPOINT_PORT}"
        logging.info(f"Патчим Endpoint для пользователя {tg_id}: {endpoint_line}")

        if re.search(r"^Endpoint\s*=.*$", patched_text, flags=re.MULTILINE):
            patched_text = re.sub(
                r"^Endpoint\s*=.*$",
                endpoint_line,
                patched_text,
                flags=re.MULTILINE
            )
        else:
            if "[Peer]" in patched_text:
                patched_text = patched_text.replace("[Peer]", "[Peer]\n" + endpoint_line + "\n", 1)
            else:
                patched_text = patched_text.rstrip() + "\n\n" + endpoint_line + "\n"

    # 3. Сохраняем клиентский конфиг
    try:
        with open(client_conf_path, "w", encoding="utf-8") as f:
            f.write(patched_text)
    except Exception as e:
        logging.error(f"Не удалось записать клиентский конфиг WireGuard для {tg_id}: {e}", exc_info=True)
        await message.answer("Ошибка подготовки конфигурации. Попробуйте позже или напишите админу.")
        return

    # 4. Генерируем QR-код из патченного текста
    try:
        qr_img = qrcode.make(patched_text)
        qr_img.save(client_qr_path)
    except Exception as e:
        logging.error(f"Не удалось сгенерировать QR-код для {tg_id}: {e}", exc_info=True)
        await message.answer("Ошибка генерации QR-кода. Попробуйте позже или напишите админу.")
        return

    # 5. Отправляем пользователю уже клиентскую версию
    logging.info(f"Отправка клиентского VPN-конфига и QR-кода для пользователя {tg_id}")
    await message.reply_photo(
        types.FSInputFile(client_qr_path),
        caption="Ваш VPN QR-код для WireGuard"
    )
    await message.reply_document(
        types.FSInputFile(client_conf_path),
        caption="Ваш файл конфигурации для WireGuard (.conf)"
    )

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# ---------- Отправка Hysteria2-конфига ----------
async def send_hysteria_config(message: types.Message):
    tg_id = message.from_user.id

    if not (HYSTERIA_SERVER_HOST and HYSTERIA_SERVER_PORT and HYSTERIA_PASSWORD):
        logging.error("Hysteria2 не настроена: не заданы HOST/PORT/PASSWORD")
        await message.answer(
            "⚠️ На сервере пока не настроен Hysteria2.\n"
            "Сообщите админу, чтобы он проверил конфигурацию."
        )
        return

    # Папка для файлов Hysteria2
    hy_dir = os.path.join(PEERS_DIR, "hysteria")
    os.makedirs(hy_dir, exist_ok=True)

    client_yaml_path = os.path.join(hy_dir, f"tg{tg_id}_hysteria.yaml")
    client_qr_path = os.path.join(hy_dir, f"tg{tg_id}_hysteria.png")

    # Минимальный рабочий client.yaml для Hysteria2
    # Документация: server + auth + tls.sni + локальные прокси socks5/http :contentReference[oaicite:0]{index=0}
    client_yaml_text = textwrap.dedent(f"""\
        server: {HYSTERIA_SERVER_HOST}:{HYSTERIA_SERVER_PORT}
        auth: {HYSTERIA_PASSWORD}

        tls:
          sni: {HYSTERIA_SERVER_HOST}
          insecure: false

        bandwidth:
          up: 100 mbps
          down: 100 mbps

        socks5:
          listen: 127.0.0.1:1080

        http:
          listen: 127.0.0.1:10809
    """)

    try:
        with open(client_yaml_path, "w", encoding="utf-8") as f:
            f.write(client_yaml_text)
    except Exception as e:
        logging.error(f"Не удалось записать Hysteria2 client.yaml для {tg_id}: {e}", exc_info=True)
        await message.answer("Ошибка подготовки Hysteria-конфига. Попробуйте позже или напишите админу.")
        return

    # QR-код с содержимым client.yaml (удобно для мобильных клиентов)
    try:
        qr_img = qrcode.make(client_yaml_text)
        qr_img.save(client_qr_path)
    except Exception as e:
        logging.error(f"Не удалось сгенерировать QR для Hysteria2 {tg_id}: {e}", exc_info=True)
        await message.answer("Ошибка генерации QR-кода для Hysteria2. Попробуйте позже или напишите админу.")
        return

    logging.info(f"Отправка Hysteria2 client.yaml и QR-кода для пользователя {tg_id}")

    await message.reply_photo(
        types.FSInputFile(client_qr_path),
        caption=(
            "📡 Hysteria2-профиль.\n\n"
            "1️⃣ Скачай официальный клиент Hysteria2 или приложение, которое его поддерживает (Clash, Sing-box и т.п.).\n"
            "2️⃣ Импортируй этот QR-код или файл client.yaml.\n"
            "3️⃣ Включи VPN через Hysteria2-туннель."
        )
    )

    await message.reply_document(
        types.FSInputFile(client_yaml_path),
        caption="Файл конфигурации для Hysteria2 (client.yaml)"
    )

# ---------- Уведомления админу ----------
async def notify_admin(text):
    try:
        await bot.send_message(ADMIN_USER_ID, text, parse_mode="HTML", disable_web_page_preview=True)
    except Exception as e:
        logging.warning(f"Не удалось отправить уведомление админу: {e}")

# ---------- Проверка окончаний доступа (ежедневно) ----------
async def check_access_periods():
    now = ts_now()
    cursor.execute("SELECT tg_id, trial_start, paid_until FROM users")
    users = cursor.fetchall()
    for tg_id, trial_start, paid_until in users:
        # Окончание триала (окно ~1 час): уведомление админу
        if trial_start and (now - int(trial_start)) > TRIAL_SECONDS and (now - int(trial_start)) < TRIAL_SECONDS + 3600:
            await notify_admin(
                f"⏳ <b>Триал завершён</b> у пользователя <a href='tg://user?id={tg_id}'>{tg_id}</a>."
            )
        # Окончание платного доступа (окно ~1 час)
        if paid_until and now > int(paid_until) and now - int(paid_until) < 3600:
            await notify_admin(
                f"⛔️ <b>Платный доступ завершён</b> у пользователя <a href='tg://user?id={tg_id}'>{tg_id}</a>."
            )

# ---------- /start ----------
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    tg_id = message.from_user.id
    try:
        await notify_admin(
            f"👋 <b>Пользователь {tg_id} запустил бота (/start)</b>\n"
            f"<a href='tg://user?id={tg_id}'>Открыть профиль</a>"
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить уведомление админу о /start: {e}")

    logging.info(f"/start от пользователя {tg_id}")
    ikb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Попробовать бесплатно (30 дней)", callback_data="get_trial")],
            [InlineKeyboardButton(text="💸 Тарифы и оплата", callback_data="show_tariffs")],
            [InlineKeyboardButton(text="❓ Поддержка", callback_data="support")]
        ]
    )
    text = (
        "👋 Добро пожаловать в FastRussianVPN!\n\n"
        "🛡️ Этот бот поможет подключиться к безопасному VPN с российским IP-адресом.\n\n"
        f"🎁 <b>Бесплатный тестовый период — {TRIAL_DAYS} дней.</b>\n"
        "➕ <b>Каждый календарный месяц доступен 1 бесплатный день</b> — вы сами выбираете момент в этом месяце, когда его активировать.\n\n"
        "📘 <b>Как начать:</b>\n"
        "1️⃣ Триал или тарифы — кнопки ниже.\n"
        "2️⃣ Получите конфиг и QR для WireGuard.\n"
        "3️⃣ Импортируйте и включите VPN.\n\n"
        "Если возникнут вопросы — напишите в поддержку."
    )
    await message.answer(text, reply_markup=ikb, disable_web_page_preview=True, parse_mode="HTML")

# ---------- Активация триала ----------
@dp.callback_query(F.data == "get_trial")
async def process_get_trial(call: types.CallbackQuery):
    tg_id = call.from_user.id
    logging.info(f"Запрос триала пользователем {tg_id}")
    cursor.execute("SELECT tg_id, trial_start, paid_until FROM users WHERE tg_id=?", (tg_id,))
    user = cursor.fetchone()
    if user:
        if is_trial_active(tg_id):
            await call.message.answer("⏳ У вас уже активен бесплатный тест на 30 дней. Можете пользоваться!")
            await send_vpn_config(call.message, tg_id=tg_id)
        elif is_paid_active(tg_id):
            await call.message.answer("✅ У вас уже активен платный доступ.")
            await send_vpn_config(call.message, tg_id=tg_id)
        else:
            await call.message.answer(
                "Ваш тестовый период уже завершён. Чтобы продолжить, выберите тариф:",
                reply_markup=get_tariffs_keyboard()
            )
    else:
        cursor.execute("INSERT INTO users (tg_id, trial_start, paid_until, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                       (tg_id, ts_now(), 0, ts_now(), ts_now()))
        conn.commit()
        await call.message.answer(f"🎁 Бесплатный тестовый доступ на {TRIAL_DAYS} дней активирован!\nВот ваш VPN-профиль:")
        await notify_admin(f"🎁 <b>Начало триала</b> у пользователя <a href='tg://user?id={tg_id}'>{tg_id}</a>.")
        await send_vpn_config(call.message, tg_id=tg_id)
    await call.answer()

# ---------- Тарифы ----------
@dp.callback_query(F.data == "show_tariffs")
async def process_show_tariffs(call: types.CallbackQuery):
    tg_id = call.from_user.id
    cursor.execute("SELECT paid_until FROM users WHERE tg_id=?", (tg_id,))
    row = cursor.fetchone()
    now = ts_now()
    if row and row[0] and int(row[0]) > now:
        days_left = (int(row[0]) - now) // (24*3600)
        text = (
            f"У вас активен оплаченный доступ ещё на <b>{days_left}</b> дн.\n\n"
            "При оплате новые дни <b>прибавятся</b> к текущему сроку.\n\n"
            "💸 Выберите тариф:"
        )
    else:
        text = (
            "💸 Выберите тариф для оплаты доступа "
            f"(тест — {TRIAL_DAYS} дней бесплатно; оплата во время триала суммируется с остатком).\n\n"
            "Ещё: 1 бесплатный день каждый месяц — вы сами решаете, когда его активировать."
        )
    await call.message.edit_text(text, reply_markup=get_tariffs_keyboard(), parse_mode="HTML")
    await call.answer()

# ---------- Выдача VPN профиля ----------
@dp.message(Command("vpn"))
async def cmd_vpn(message: types.Message):
    tg_id = message.from_user.id
    cursor.execute("SELECT tg_id, trial_start, paid_until FROM users WHERE tg_id=?", (tg_id,))
    user = cursor.fetchone()
    if not user:
        cursor.execute("INSERT INTO users (tg_id, trial_start, paid_until, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                       (tg_id, ts_now(), 0, ts_now(), ts_now()))
        conn.commit()
        await message.answer(f"Вам предоставлен бесплатный тестовый период на {TRIAL_DAYS} дней 🎁")
        await notify_admin(f"🎁 <b>Начало триала</b> у пользователя <a href='tg://user?id={tg_id}'>{tg_id}</a> (через /vpn).")
        await send_vpn_config(message)
        return
    if is_trial_active(tg_id) or is_paid_active(tg_id):
        await send_vpn_config(message, tg_id=tg_id)
    else:
        await message.answer(
            "⏰ Тестовый период завершён.\n\nДля продления выберите тариф:",
            reply_markup=get_tariffs_keyboard()
        )

# ---------- Выдача профиля Hysteria2 ----------
@dp.message(Command("hysteria"))
async def cmd_hysteria(message: types.Message):
    tg_id = message.from_user.id
    cursor.execute("SELECT tg_id, trial_start, paid_until FROM users WHERE tg_id=?", (tg_id,))
    user = cursor.fetchone()

    # Если пользователя ещё нет в БД — создаём запись
    if not user:
        cursor.execute(
            "INSERT OR IGNORE INTO users (tg_id, created_at) VALUES (?, ?)",
            (tg_id, ts_now())
        )
        conn.commit()

    # Доступ есть -> отдаём конфиг Hysteria2
    if is_trial_active(tg_id) or is_paid_active(tg_id):
        await send_hysteria_config(message)
    else:
        # Триал закончился и оплаты нет — предлагаем тарифы
        await message.answer(
            "⏰ Тестовый период завершён.\n\nДля продления выберите тариф:",
            reply_markup=get_tariffs_keyboard()
        )

# ---------- Команда /status ----------
@dp.message(Command("status"))
async def cmd_status(message: types.Message):
    tg_id = message.from_user.id
    cursor.execute("SELECT trial_start, paid_until, last_monthly_bonus_ym, last_monthly_bonus_notice_ym FROM users WHERE tg_id=?", (tg_id,))
    row = cursor.fetchone()
    now = ts_now()

    active = False
    access_until_ts = 0

    last_bonus_ym = None
    last_notice_ym = None

    if row:
        trial_start = int(row[0]) if row[0] else 0
        paid_until = int(row[1]) if row[1] else 0
        last_bonus_ym = row[2]
        last_notice_ym = row[3]

        if paid_until and paid_until > now:
            active = True
            access_until_ts = paid_until
        elif trial_start and (now - trial_start) < TRIAL_SECONDS:
            active = True
            access_until_ts = trial_start + TRIAL_SECONDS
        else:
            access_until_ts = max(paid_until, trial_start + TRIAL_SECONDS if trial_start else 0)

    status_text = "✅ Активен" if active else "⛔️ Истёк"
    until_text = human_dt_msk(access_until_ts) if access_until_ts else "—"

    note = (
        "Примечание: 1 бесплатный день доступен каждый календарный месяц. "
        "Уведомление с кнопкой приходит только когда доступ истёк."
    )
    await message.answer(
        f"<b>Статус:</b> {status_text}\n<b>Доступ до:</b> {until_text}\n\n{note}",
        parse_mode="HTML"
    )

# ---------- Платёж / Продление ----------
@dp.callback_query(F.data.startswith("pay_"))
async def process_pay_query(call: types.CallbackQuery):
    _, days, price = call.data.split("_")
    days, price = int(days), int(price)
    order_id = f"{call.from_user.id}_{ts_now()}_{uuid.uuid4().hex[:8]}"

    # Информируем об остатке
    cursor.execute("SELECT paid_until FROM users WHERE tg_id=?", (call.from_user.id,))
    row = cursor.fetchone()
    now = ts_now()
    if row and row[0] and int(row[0]) > now:
        days_left = (int(row[0]) - now) // (24 * 3600)
        await call.message.answer(
            f"⚡️ Осталось оплаченных дней: {days_left} дн.\n"
            "При оплате новые дни прибавятся к сроку."
        )
    elif row and row[0]:
        await call.message.answer("⏰ Ваш оплаченный период закончился. При оплате доступ возобновится.")
    else:
        await call.message.answer("После оплаты доступ будет выдан автоматически.")

    await notify_admin(
        f"💸 <b>Пользователь <a href='tg://user?id={call.from_user.id}'>{call.from_user.id}</a> запросил платную подписку</b>:\n"
        f"{days} дн. за {price} руб.\norder_id: <code>{order_id}</code>"
    )

    cursor.execute(
        "INSERT OR IGNORE INTO orders (order_id, tg_id, days, price, created_at) VALUES (?, ?, ?, ?, ?)",
        (order_id, call.from_user.id, days, price, ts_now())
    )
    conn.commit()

    pay_url = create_yookassa_payment(order_id, price, call.from_user.id)
    if pay_url:
        await call.message.answer(
            f"Для оплаты тарифа перейдите по ссылке:\n{pay_url}\n\nПосле оплаты доступ будет выдан автоматически."
        )
    else:
        await call.message.answer("Ошибка создания ссылки на оплату. Попробуйте позже или обратитесь в поддержку.")
    await call.answer()

# ---------- Поддержка ----------
support_waiting = set()

@dp.callback_query(F.data == "support")
async def process_support_callback(call: types.CallbackQuery):
    await call.message.answer("Напишите свой вопрос одним сообщением. Я передам его в поддержку.")
    support_waiting.add(call.from_user.id)
    await call.answer()

@dp.message()
async def support_handler(message: types.Message):
    tg_id = message.from_user.id
    if tg_id in support_waiting:
        try:
            await bot.send_message(
                SUPPORT_USER_ID,
                f"🆘 <b>Обращение в поддержку</b>\nПользователь: <a href='tg://user?id={tg_id}'>{tg_id}</a>\n\n{message.text}",
                parse_mode="HTML"
            )
            await message.answer("Ваше сообщение передано в поддержку! Мы ответим как можно скорее.")
            await notify_admin(f"🆘 <b>Обращение в поддержку</b> от <a href='tg://user?id={tg_id}'>{tg_id}</a>:\n\n{message.text}")
        except Exception as e:
            logging.error(f"Ошибка при отправке в поддержку: {e}")
            await message.answer("Произошла ошибка при отправке. Попробуйте позже.")
        support_waiting.remove(tg_id)
        return

@dp.message()
async def admin_reply_handler(message: types.Message):
    if message.from_user.id == SUPPORT_USER_ID and message.reply_to_message:
        try:
            original_text = message.reply_to_message.text
            user_id = int(original_text.split("Пользователь: <a href='tg://user?id=")[1].split("'")[0])
            await bot.send_message(user_id, f"Ответ поддержки:\n{message.text}")
            await message.answer("Ответ отправлен пользователю.")
        except Exception as e:
            await message.answer("Не удалось отправить ответ. Проверьте формат.")
            logging.error(f"Ошибка отправки ответа поддержки: {e}")

# ---------- Уведомления об окончании платного доступа ----------
async def notify_expiring_users():
    try:
        now = ts_now()
        for days_left in range(7, 0, -1):
            day_start = now + days_left * 24 * 3600
            day_end = now + (days_left - 1) * 24 * 3600
            cursor.execute(
                "SELECT tg_id, paid_until FROM users WHERE paid_until>=? AND paid_until<?",
                (day_end, day_start)
            )
            users = cursor.fetchall()
            for tg_id, paid_until in users:
                try:
                    await bot.send_message(
                        tg_id,
                        f"⏰ Оплаченный период закончится через {days_left} дн.\n"
                        "Чтобы не потерять доступ, продлите его прямо сейчас!",
                        reply_markup=get_renew_keyboard()
                    )
                except Exception as msg_e:
                    logging.warning(f"Не удалось отправить уведомление пользователю {tg_id}: {msg_e}")
    except Exception as e:
        logging.error(f"Ошибка рассылки уведомлений об окончании платного доступа: {e}", exc_info=True)

# ---------- Уведомления о скором окончании ТРИАЛА + «день 0» ----------
async def notify_trial_expiring_users():
    try:
        now = ts_now()

        # 7..1 дней ДО окончания триала
        for days_left in range(7, 0, -1):
            day_start = now + days_left * 24 * 3600
            day_end = now + (days_left - 1) * 24 * 3600
            s_from = day_end - TRIAL_SECONDS
            s_to = day_start - TRIAL_SECONDS
            cursor.execute(
                "SELECT tg_id, trial_start FROM users "
                "WHERE trial_start IS NOT NULL AND trial_start>=? AND trial_start<?",
                (s_from, s_to)
            )
            users = cursor.fetchall()
            for tg_id, trial_start in users:
                if is_paid_active(int(tg_id)):
                    continue
                try:
                    await bot.send_message(
                        int(tg_id),
                        f"⏰ Ваш бесплатный тестовый период закончится через {days_left} дн.\n"
                        "Чтобы не потерять доступ, вы можете оплатить тариф уже сейчас.",
                        reply_markup=get_tariffs_keyboard()
                    )
                except Exception as msg_e:
                    logging.warning(f"Не удалось отправить trial-уведомление {tg_id}: {msg_e}")

        # «ДЕНЬ 0»: триал истёк за последние 24 часа
        end_from = now - 24 * 3600
        end_to = now
        s_from = end_from - TRIAL_SECONDS
        s_to = end_to - TRIAL_SECONDS
        cursor.execute(
            "SELECT tg_id, trial_start FROM users "
            "WHERE trial_start IS NOT NULL AND trial_start>=? AND trial_start<?",
            (s_from, s_to)
        )
        expired = cursor.fetchall()
        for tg_id, trial_start in expired:
            if is_paid_active(int(tg_id)):
                continue
            try:
                await bot.send_message(
                    int(tg_id),
                    "⛔️ Ваш бесплатный тестовый период истёк.\n\n"
                    "Продолжить можно:\n"
                    "• оплатив доступ (кнопка ниже),\n"
                    "• или дождаться уведомления о бесплатном дне в текущем месяце (кнопка для активации будет в уведомлении).",
                    reply_markup=get_tariffs_keyboard()
                )
            except Exception as msg_e:
                logging.warning(f"Не удалось отправить уведомление об истечении триала {tg_id}: {msg_e}")
    except Exception as e:
        logging.error(f"Ошибка notify_trial_expiring_users: {e}", exc_info=True)

# ---------- Новая логика: уведомление о бонусном дне (без автоматического начисления) ----------
async def daily_bonus_notifier():
    """
    Раз в день:
    - Если текущий месяц ещё НЕ получен (last_monthly_bonus_ym != YM),
    - И уведомление в этом месяце ещё НЕ слали (last_monthly_bonus_notice_ym != YM),
    - И доступ не активен (нет оплаты и триал истёк),
    → Сгенерировать одноразовый токен, сохранить, отправить уведомление с кнопкой "Получить 1 день".
    """
    try:
        ym = current_ym()
        now = ts_now()
        cursor.execute("SELECT tg_id, trial_start, paid_until, last_monthly_bonus_ym, last_monthly_bonus_notice_ym, bonus_token, bonus_token_ym FROM users")
        users = cursor.fetchall()
        for tg_id, trial_start, paid_until, got_ym, notice_ym, token, token_ym in users:
            try:
                # уже получен в этом месяце
                if got_ym == ym:
                    continue
                # уведомление уже слали в этом месяце
                if notice_ym == ym:
                    continue

                # активен ли доступ?
                active_paid = paid_until and int(paid_until) > now
                active_trial = trial_start and (now - int(trial_start)) < TRIAL_SECONDS
                if active_paid or active_trial:
                    # доступ ещё активен — уведомление пришлём позже, когда истечёт
                    continue

                # готовим одноразовый токен под эту раздачу, только если ещё не создан на этот месяц
                if not token or token_ym != ym:
                    token = secrets.token_urlsafe(16)
                    cursor.execute(
                        "UPDATE users SET bonus_token=?, bonus_token_ym=?, updated_at=? WHERE tg_id=?",
                        (token, ym, now, int(tg_id))
                    )
                    conn.commit()

                kb = get_bonus_keyboard(ym, token)
                try:
                    await bot.send_message(
                        int(tg_id),
                        "🎁 Доступен бесплатный день в этом месяце.\n\n"
                        "Нажмите кнопку ниже, чтобы активировать +1 сутки доступа. "
                        "Кнопка работает только из этого уведомления и только один раз в месяц.",
                        reply_markup=kb
                    )
                    # отметим, что отправили уведомление в этом месяце
                    cursor.execute(
                        "UPDATE users SET last_monthly_bonus_notice_ym=?, updated_at=? WHERE tg_id=?",
                        (ym, now, int(tg_id))
                    )
                    conn.commit()
                    await notify_admin(
                        f"📣 <b>Отправлено уведомление о бонусном дне</b> пользователю "
                        f"<a href='tg://user?id={tg_id}'>{tg_id}</a> (месяц {ym})."
                    )
                except Exception as send_e:
                    logging.warning(f"Не удалось отправить уведомление о бонусе {tg_id}: {send_e}")
            except Exception as user_e:
                logging.error(f"Ошибка обработки бонуса для {tg_id}: {user_e}", exc_info=True)
    except Exception as e:
        logging.error(f"Ошибка daily_bonus_notifier: {e}", exc_info=True)

# ---------- Обработчик кнопки «Получить 1 день» ----------
@dp.callback_query(F.data.startswith("claim_bonus:"))
async def claim_bonus_handler(call: types.CallbackQuery):
    try:
        _, ym, token = call.data.split(":", 2)
    except Exception:
        await call.answer("Некорректная ссылка.", show_alert=True)
        return

    tg_id = call.from_user.id
    now = ts_now()
    # Проверим токен и месяц
    cursor.execute(
        "SELECT bonus_token, bonus_token_ym, last_monthly_bonus_ym FROM users WHERE tg_id=?",
        (tg_id,)
    )
    row = cursor.fetchone()
    if not row:
        await call.answer("Пользователь не найден.", show_alert=True)
        return

    stored_token, stored_ym, got_ym = row

    # Уже использовал в этом месяце
    if got_ym == ym:
        await call.answer("Бонус на этот месяц уже активирован.", show_alert=True)
        return

    # Токен должен совпадать и относиться к этому же месяцу
    if not stored_token or not stored_ym or stored_token != token or stored_ym != ym:
        await call.answer("Эта кнопка недействительна. Откройте актуальное уведомление.", show_alert=True)
        return

    # Всё ок: выдаём +1 день
    try:
        new_until = bump_paid_until(tg_id, 24 * 3600)
        # Сбросить токен, зафиксировать месяц
        cursor.execute(
            "UPDATE users SET last_monthly_bonus_ym=?, bonus_token=NULL, bonus_token_ym=NULL, updated_at=? WHERE tg_id=?",
            (ym, now, tg_id)
        )
        conn.commit()

        await call.message.answer(
            f"✅ Бонус активирован! Доступ продлён на 1 сутки.\n"
            f"Новый срок: {human_dt_msk(new_until)}\n\nОтправляю конфиг и QR 👇"
        )
        # отправим конфиг и QR
        await send_vpn_config(call.message, tg_id=tg_id)
        await call.answer()
        await notify_admin(
            f"🎁 <b>Бонусный день активирован</b> пользователем <a href='tg://user?id={tg_id}'>{tg_id}</a> (месяц {ym}). "
            f"Новый срок: {human_dt_msk(new_until)}"
        )
    except Exception as e:
        logging.error(f"Ошибка активации бонуса tg_id={tg_id}: {e}", exc_info=True)
        await call.answer("Не удалось активировать бонус. Попробуйте позже.", show_alert=True)

# ---------- Планировщик ----------
def run_scheduler():
    scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
    # существующие задачи
    scheduler.add_job(notify_expiring_users, 'cron', hour=9)             # платный доступ
    scheduler.add_job(check_access_periods, 'cron', hour=0, minute=15)   # тех. проверки/админ
    scheduler.add_job(notify_trial_expiring_users, 'cron', hour=8)       # напоминания по триалу
    # новая задача: уведомление о бонусе (без авто-начисления)
    scheduler.add_job(daily_bonus_notifier, 'cron', hour=9, minute=30)   # когда доступ истёк → шлём уведомление
    scheduler.start()
    logging.info("Планировщик задач запущен.")

# ---------- Точка входа ----------
async def main():
    run_scheduler()
    logging.info("Старт polling aiogram.")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
