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

## Поведінка

- Вхідний POST → debounce ~1.5s → повний sync `GET /api/v3/alerts` і розсилка start/end по каналах (як ReposterBot).
- Пост збору — окремий cron кожні 5 хв, якщо є активна тривога й текст збору.
- UI: Налаштування каналу → **Тривоги** (регіони / парсити всі / тексти / увімкн.).
