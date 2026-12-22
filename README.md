# Zabbix Dashboard & Telegram Alerts

Веб-панель мониторинга Zabbix с фоновым движком Telegram-алертов, SQLite-хранилищем настроек и разделом **«Настройки»**.

## Возможности
- **Дашборд:** список хостов, статус доступности (`UP`/`DOWN`), прогресс-бары CPU / RAM / дисков, активные триггеры Zabbix.
- **SQLite-хранилище** (`/app/data/dashboard.db`, монтируется через `./data:/app/data`): настройки Zabbix и Telegram, правила алертов, индивидуальные переопределения по хостам, состояние дедупликации/cooldown, журнал доставок и активные mute.
- **Веб-панель «Настройки»:**
  - **Zabbix:** `ZABBIX_URL`, маскированный `ZABBIX_API_TOKEN` с кнопкой «Показать/Скрыть», `bearer`/`body`, группа хостов, `CACHE_TTL_SECONDS`, `VERIFY_SSL`, кнопка **«Проверить подключение»**.
  - **Telegram:** маскированный `BOT_TOKEN`, `CHAT_ID`, опциональный `THREAD_ID`, тумблеры отправки алертов и `RECOVERY`, кнопки **«Отправить тестовое сообщение»** и **«Проверить бота / Получить чаты»**.
  - **Правила и пороги:** глобальные пороги CPU/RAM/Disks (warn/crit), доступность хоста/агента, минимальная важность триггеров Zabbix, антиспам (`for_minutes`, `cooldown_minutes`), окно тишины (quiet hours), переопределения по хостам.
  - **Панель и конфиг:** интервал опроса воркером, тема, единицы, экспорт/импорт JSON (без токенов по умолчанию).
  - **Журнал алертов:** история срабатываний, восстановлений, тестов и ошибок доставки.
- **Фоновый движок алертов:** дедупликация `{hostid}:{metric_or_trigger}:{severity}`, `RECOVERY`-уведомления, HTML-форматирование с экранированием, ретраи с backoff при `429` и сетевых ошибках.
- **Опциональная авторизация:** флаг `AUTH_ENABLED=false` (по умолчанию для LAN/VPN).

## Быстрый старт (Docker Compose)
```bash
cp .env.example .env
# При необходимости отредактируйте .env (или настройте всё прямо в веб-интерфейсе)
docker compose up -d --build
```
Панель будет доступна по адресу `http://<IP-сервера>:8088` (или `http://127.0.0.1:8088`, если ограничить проброс порта в `docker-compose.yml`).

## Основные эндпоинты API
- `GET /api/health`
- `GET /api/dashboard?refresh=false`
- `GET /api/settings` / `PUT /api/settings`
- `POST /api/settings/test-zabbix`
- `POST /api/settings/test-telegram`
- `POST /api/settings/telegram-info`
- `GET /api/settings/export` / `POST /api/settings/import`
- `GET /api/alerts/overrides`
- `GET /api/hosts/{hostid}/alert-override` / `PUT /api/hosts/{hostid}/alert-override` / `DELETE /api/hosts/{hostid}/alert-override`
- `GET /api/alerts/history?limit=100`
- `GET /api/alerts/mutes` / `POST /api/alerts/mute` / `DELETE /api/alerts/mute/{mute_id}`
