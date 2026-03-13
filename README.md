# VPN-bot

Telegram-бот для выдачи VPN-доступа, оплаты через YooKassa и простых метрик по пользователям.

## Состав

- `vpn_tg_bot.py`: основной Telegram-бот
- `yookassa_webhook.py`: webhook для подтверждения платежей
- `gen_wg_peer.py`: генерация WireGuard-профиля пользователя
- `wireguard_metrics.py`: HTTP-метрики для Prometheus
- `vpn-tg-bot.service`: systemd unit бота
- `yookassa_webhook.service`: systemd unit webhook
- `wireguard-exporter.service`: systemd unit метрик

## Требования

- Ubuntu/Linux с `systemd`
- Python 3.12+
- `wireguard-tools`
- доступ `root`

## Переменные окружения

Используются файлы:

- `.env`
- `vpn_tg_bot.env`

Ключи:

```env
BOT_TOKEN=
YOOKASSA_SHOP_ID=
YOOKASSA_SECRET_KEY=
YOOKASSA_REDIRECT_URL=
SUPPORT_USER_ID=
ADMIN_USER_ID=
WG_ENDPOINT_HOST=
WG_ENDPOINT_PORT=
WG_DNS=77.88.8.8,77.88.8.1
HYSTERIA_SERVER_HOST=
HYSTERIA_SERVER_PORT=
HYSTERIA_PASSWORD=
DATABASE_PATH=/etc/wireguard/peers/vpn_users.db
```

## Локальный git

```bash
git status
git add .
git commit -m "Your message"
git push origin main
```

## Деплой на сервер

Текущий рабочий путь на сервере:

```bash
/etc/wireguard/peers
```

Скопировать файлы:

```bash
scp *.py *.service requirements.txt root@SERVER:/etc/wireguard/peers/
```

Установить зависимости:

```bash
apt-get update
apt-get install -y python3-pip python3-venv wireguard-tools
python3 -m pip install --break-system-packages --ignore-installed -r /etc/wireguard/peers/requirements.txt
```

Разложить systemd units:

```bash
install -m 644 /etc/wireguard/peers/vpn-tg-bot.service /etc/systemd/system/vpn-tg-bot.service
install -m 644 /etc/wireguard/peers/yookassa_webhook.service /etc/systemd/system/yookassa_webhook.service
install -m 644 /etc/wireguard/peers/wireguard-exporter.service /etc/systemd/system/wireguard-exporter.service
systemctl daemon-reload
```

Запуск:

```bash
install -m 600 /etc/wireguard/peers/wg0.conf /etc/wireguard/wg0.conf
chmod 700 /etc/wireguard/gen_wg_peer.py
systemctl enable wg-quick@wg0.service vpn-tg-bot.service yookassa_webhook.service wireguard-exporter.service
systemctl restart wg-quick@wg0.service vpn-tg-bot.service yookassa_webhook.service wireguard-exporter.service
```

## Проверка сервисов

```bash
systemctl status vpn-tg-bot.service
systemctl status yookassa_webhook.service
systemctl status wireguard-exporter.service
systemctl status wg-quick@wg0.service
```

Логи:

```bash
journalctl -u vpn-tg-bot.service -n 100 --no-pager
journalctl -u yookassa_webhook.service -n 100 --no-pager
journalctl -u wireguard-exporter.service -n 100 --no-pager
```

## Метрики

Сервис метрик слушает порт `9590`.

Проверка:

```bash
curl http://127.0.0.1:9590/metrics
curl http://127.0.0.1:9590/healthz
```

Основные метрики:

- `vpn_total_users`
- `vpn_paid_active_users`
- `vpn_paid_expired_users`
- `vpn_ever_paid_users`
- `vpn_never_paid_users`
- `vpn_trial_active_users`
- `vpn_trial_expired_users`
- `vpn_free_users`
- `vpn_payments_total_count`
- `vpn_payments_total_sum`

## Генерация peer вручную

```bash
python3 /etc/wireguard/gen_wg_peer.py 123456789
```

Будут созданы:

- `/etc/wireguard/peers/tg123456789.conf`
- `/etc/wireguard/peers/tg123456789.png`

## Известные замечания

- `BOT_TOKEN` должен быть действующим, иначе бот падает с `TelegramUnauthorizedError`
- `WG_ENDPOINT_HOST` и `WG_ENDPOINT_PORT` должны быть заполнены, иначе клиентский конфиг будет без `Endpoint`
- `WG_DNS` лучше держать заполненным, иначе часть сайтов может не резолвиться через VPN
- при первом деплое удобнее держать `.env` и `vpn_tg_bot.env` синхронными
