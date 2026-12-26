# vpn-monitor

Бот для [Remnawave](https://remna.st): проверяет серверы из подписки, публикует их статус в Telegram-канал и автоматически заменяет нерабочие прокси в профилях конфигурации.

## Что делает

Раз в `INTERVAL` секунд:

1. Проверяет каждый сервер VLESS и Hysteria2 из подписки: пинг, Gemini, Google, YouTube.
2. Обновляет закреплённое сообщение в канале.
3. Проверяет Gemini через прокси из профилей Remnawave.
4. После `FAIL_CYCLES` неудач подряд берёт уже купленный прокси или покупает новый на [proxy6.net](https://proxy6.net), проверяет и прописывает в профиль.
5. Продлевает рабочий прокси, которому осталось меньше суток.

## Пример сообщения в канале

```
📡 Статус серверов

🟢 🇳🇱1 Histeria2 + WARP — 101 мс
      Gemini ✅ · Google ✅ · YouTube ✅
🟢 🇳🇱1 Vless_Reality + WARP — 104 мс
      Gemini ✅ · Google ✅ · YouTube ⚠️
🟡 🇩🇪2 Histeria2 — 87 мс
      Gemini ❌ · Google ✅ · YouTube ✅
🟡 🇩🇪2 Vless_Reality — 243 мс
      Gemini ✅ · Google ⚠️ · YouTube ❌
🟡 🇫🇮4 Vless_Reality — 96 мс
      Gemini ❔ · Google ✅ · YouTube ✅
🔴 🇵🇱3 Histeria2 — недоступен
🔴 🇵🇱3 Vless_Reality — недоступен

Обновлено: 26.12 12:33 (UTC+7)
```

### Как строится сообщение

Каждая строка соответствует одной ссылке из подписки, порядок такой же. Имя берётся из названия сервера в подписке (часть ссылки после `#`), символы `#` из него убираются.

Каждая проверка выполняется 3 раза через сам сервер.

Кружок:

- 🟢 все 3 замера пинга прошли и Gemini доступен;
- 🟡 сервер отвечает, но прошли не все замеры пинга или Gemini не ✅;
- 🔴 не прошёл ни один замер или клиент не запустился.

Google и YouTube на цвет кружка не влияют.

Gemini (запрос списка моделей через API):

- ✅ хотя бы одна попытка успешна;
- ❌ регион не поддерживается или все попытки завершились сетевой ошибкой;
- ❔ другой ответ, например неверный ключ или исчерпанная квота.

Google и YouTube:

- ✅ прошли 3 запроса из 3;
- ⚠️ прошли 1 или 2;
- ❌ не прошёл ни один.

Бот редактирует одно и то же закреплённое сообщение. Если оно удалено, отправляет и закрепляет новое.

### Что означает пинг

Это не ICMP-пинг, а время HTTPS-запроса к `https://cp.cloudflare.com/generate_204` через проверяемый сервер. Путь: монитор → VPN-сервер → Cloudflare и обратно.

Делается 3 замера, в сообщение идёт медиана успешных в миллисекундах (при двух успешных это их среднее). В замер может входить время установки соединения, поэтому число обычно больше обычного пинга. Оно зависит от того, где стоит монитор, и у пользователей будет другим.

## Пример профиля Remnawave

Боту нужен outbound с тегом из `PROXY_TAGS`. Ниже только относящийся к нему фрагмент профиля:

```json
{
  "outbounds": [
    { "tag": "DIRECT", "protocol": "freedom" },
    { "tag": "BLOCK", "protocol": "blackhole" },
    {
      "tag": "gemini-bypass",
      "protocol": "socks",
      "settings": {
        "servers": [
          {
            "address": "203.0.113.10",
            "port": 8000,
            "users": [{ "user": "PROXY_USER", "pass": "PROXY_PASSWORD" }]
          }
        ]
      }
    }
  ],
  "routing": {
    "rules": [
      { "type": "field", "network": "udp", "port": 443, "outboundTag": "BLOCK" },
      {
        "type": "field",
        "domain": [
          "domain:googlevideo.com",
          "domain:youtube.com",
          "domain:youtu.be",
          "domain:ytimg.com",
          "domain:youtubei.googleapis.com",
          "domain:youtube.googleapis.com"
        ],
        "outboundTag": "DIRECT"
      },
      {
        "type": "field",
        "domain": [
          "domain:google.com",
          "domain:googleapis.com",
          "domain:gstatic.com",
          "domain:googleusercontent.com",
          "domain:google.dev"
        ],
        "outboundTag": "gemini-bypass"
      }
    ]
  }
}
```

- Бот меняет только `address`, `port`, `user` и `pass`. Остальной профиль остаётся как был.
- Правило для YouTube должно стоять выше правила для Google, иначе часть запросов YouTube (`*.googleapis.com`) пойдёт через прокси.
- Блокировка UDP 443 отключает QUIC, чтобы приложения переходили на TCP.

## Что понадобится

- Сервер x86-64 с Docker и Docker Compose.
- Панель Remnawave и API-токен.
- Тестовый пользователь, в подписке которого есть все серверы. Если включён лимит устройств, бот займёт одно (`x-hwid: vpn-monitor`).
- В профилях конфигурации outbound `socks` или `http` с тегом из `PROXY_TAGS`.
- API-ключи proxy6.net и Google AI Studio.
- Telegram-бот, добавленный администратором канала с правами на публикацию, редактирование и закрепление. Чтобы получать алерты, напишите боту `/start`.

## Запуск

```bash
git clone https://github.com/USERNAME/vpn-monitor.git
cd vpn-monitor
cp .env.example .env
nano .env
docker compose up -d --build
docker compose logs -f
```

## Настройки

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `SUB_URL` | ссылка подписки тестового пользователя | |
| `RW_URL`, `RW_TOKEN` | адрес панели и API-токен | |
| `PROXY_TAGS` | теги заменяемых outbound, через запятую | `gemini-bypass` |
| `GEMINI_API_KEY` | ключ Google AI Studio | |
| `PROXY6_KEY` | ключ proxy6.net | |
| `PROXY_COUNTRIES` | страны покупки | `de,nl,us` |
| `PROXY_PERIOD` | срок покупки и продления, дней | `14` |
| `PROXY_VERSION` | `4` IPv4, `3` IPv4 Shared, `6` IPv6 | `4` |
| `MAX_PRICE` | максимальная цена покупки или продления в валюте аккаунта proxy6 | `150` |
| `MAX_BUYS_PER_DAY` | лимит покупок за сутки | `2` |
| `FAIL_CYCLES` | неудач подряд до замены | `2` |
| `INTERVAL` | пауза между циклами, секунд | `300` |
| `TG_TOKEN`, `TG_CHAT_ID` | токен бота и канал | |
| `TG_ADMIN_ID` | ваш числовой ID для алертов | |
| `TG_PROXY` | запасной прокси для Telegram | |
| `TZ_OFFSET` | часовой пояс для времени в канале, часы от UTC | `7` |
| `DRY_RUN` | не покупать, не продлевать и не менять панель | `true` |
| `PROXY_MODE` | `shared`: общий прокси, `per_profile`: свой на каждый профиль | `shared` |
| `REUSE_OWNED` | сначала пробовать уже купленные | `true` |

## Важно

- Начните с `DRY_RUN=true` и проверьте логи. Сообщения в канал отправляются и в этом режиме.
- При `DRY_RUN=false` бот тратит деньги с баланса proxy6 и меняет профили. Каждая запись перезапускает Xray на нодах.
- Любой прокси в outbound с тегом из `PROXY_TAGS`, даже купленный не на proxy6, при сбое будет заменён на прокси с proxy6.
- Папка `data/` содержит ссылки подписки, пароли прокси и бэкапы профилей. Не публикуйте её и `.env`.
- Перед тем как выкладывать логи, проверьте, нет ли в них адресов и других личных данных.

## Лицензия

MIT
