# Ukraine Alarm — webhook (SkyPost)

Тривоги працюють через **webhook** Ukraine Alarm API (не polling раз на хвилину).

## Env

```env
ALERTS_KEY=...
PUBLIC_BASE_URL=https://skypost.telebots.site
ALERTS_WEBHOOK_PATH=/webhooks/ukraine-alarm
ALERTS_HTTP_HOST=0.0.0.0
ALERTS_HTTP_PORT=8080
```

Публічний URL, який реєструється в API:  
`{PUBLIC_BASE_URL}{ALERTS_WEBHOOK_PATH}`  
→ `https://skypost.telebots.site/webhooks/ukraine-alarm`

## Локально (ngrok)

1. Запустіть бота (слухає `ALERTS_HTTP_PORT`, зазвичай `8080`).
2. Тунель:
   ```bash
   ngrok http 8080
   ```
3. У `.env`:
   ```env
   PUBLIC_BASE_URL=https://YOUR_SUBDOMAIN.ngrok-free.app
   ```
4. Перезапустіть бота — на startup зробить `POST`/`PATCH` `/api/v3/webhook`.

## Сервер

1. Nginx (або Caddy) проксує HTTPS `skypost.telebots.site` → `127.0.0.1:8080` для шляху `/webhooks/ukraine-alarm` (і бажано `/health`).
2. `PUBLIC_BASE_URL=https://skypost.telebots.site`
3. Після старту бота webhook реєструється автоматично.
4. Рефералка «Поділитися» (як ElfDuck): Mini App на
   `{PUBLIC_BASE_URL}/webhooks/ukraine-alarm/share`
   (+ `/share/prepare`, `/share.jpg`). У @BotFather прив’яжіть домен `skypost.telebots.site`
   (Domain / Web App), інакше кнопка WebApp не відкриється — лишиться fallback «Посиланням».

Приклад nginx:

```nginx
location /webhooks/ukraine-alarm {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
location /health {
    proxy_pass http://127.0.0.1:8080;
}
```

## Поведінка (API v3)

Webhook тіло = [`AlertRegionModel`](https://api.ukrainealarm.com/swagger/index.html) (або список):

| Поле | Опис |
|------|------|
| `regionId` | ID State / District / Community |
| `regionType` | `State` \| `District` \| `Community` |
| `regionName` | Назва (громада тощо) |
| `activeAlerts` | список `Alert` (`type`, `regionId`, …); **порожній = відбій** |

Потік:

1. `POST` webhook → черга без cancel (coalesce ~1.2s) → **оновлення SQLite** (`ukraine_alarm_regions`) + mem-кеш.
2. Розсилка **окремо по кожній громаді/району/області**: старт / відбій.
3. Підписка в UI — **області**; матчимо `regionId` → область через `REGION_ID_TO_OBLAST`.
4. `GET /api/v3/alerts` — **лише startup / bootstrap** (ліміт ~1 req/хв). Ping/порожній POST **не** робить GET (раніше це давало хибні «Відбій»).
5. Публічна сторінка/карта читає **тільки БД** (не бʼє API, немає 429).
6. Пост збору — cron кожні 5 хв, якщо є активна тривога й текст збору.

Плейсхолдери текстів: `{region_name}`, `{oblast_name}`, `{region_type}`, `{alert_types}`.

Публічна сторінка статусу: `GET` на той самий webhook URL.
