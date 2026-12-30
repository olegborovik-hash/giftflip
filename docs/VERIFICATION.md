# Отчёт о повторной проверке (2026-12-30, ~14:53–14:56 MSK)

Цель: «ещё раз всё проверить» после v2-улучшений и добавления live-модуля/документации.

## 1. Компиляция и импорт модулей

- `python -m compileall -q giftflip` — OK.
- Импорт всех модулей (`research/verify_all.py`): `portals`, `portals_partner`, `scanner`, `planner`,
  `watch`, `engine`, `runner`, `live`, `bot` — **PASS**.

## 2. Сверка цифр: БД ↔ отчёты

| Проверка | Результат |
|---|---|
| v1 БД: signals 51 / filled 42 / missed 9 / trades 42 / closed 4 / open 38 / closed_pnl 5.93 | **PASS** |
| v2 БД: signals 76 / filled 65 / missed 9 / trades 65 / closed 14 / open 51 / closed_pnl 18.63 | **PASS** |
| `data/report-20261230-111237.txt`: «Сигналы: 76», fill rate 87.8%, «закрыто 14», сумма 18.63, 82.88 | **PASS** |
| Токен бота: `getMe` → `@giftflip_monitor_bot` (id 9015876320) | **PASS** |
| Все обязательные файлы на месте (код, docs, scripts, data, .secrets) | **PASS** |

## 3. Живые API-пробы (14:46 MSK, лог `docs/verification/api_probe_20261230-144624.txt`)

- **Portals public** (`portal-market.com/api`): config, volume, collections, collection, metrics,
  floors, model×background floors, search, search_by_ids, nft — **200**; offers/collection-offers/
  market actions/leaderboard без авторизации — **401 missing auth** (как и должно быть).
  Partner API без ключа — 401. Docs `llms.txt` (7.5 КБ) и `llms-full.txt` (157.5 КБ) — **200**.
- **MRKT** (`api.tgmrkt.io/api/v1`): feed без токена — 404; auth без initData — 403 `Forbid 1`;
  `cdn.tgmrkt.io` — 200; `mrkt.land` — таймаут; `faq.mrkt.land` — 200.
- **Tonnel** (`gifts2.tonnel.network`): **410 `MARKETPLACE_CLOSED`** («The marketplace is closed.
  TONNEL and USDT withdrawals remain available.») — площадка закрыта.
- **GetGems**: сайт 200 (Cloudflare); публичный API `https://api.getgems.io/public-api` существует
  (OpenAPI `docs.json` — 97 путей, 223 КБ, есть `/v1/gifts/*` и офферы), но требует `Authorization`
  (ApiKeyAuth): без ключа 401; при неактивном токене 402 «Payment is required» → бесплатного
  доступа нет.
- **Fragment**: сайт и `/gifts` — 200; публичного API нет.
- **Telegram Bot API**: `getMe` — 200.
- **GiftSniper**: 200. **Habr-статья**: 200.
- **Kaggle dataset API**: 404 на HEAD (ранее zip скачан успешно).

## 4. Smoke-тест движка (после всех изменений)

`research/test_engine2.py` — 3 коллекции, 3 опроса, свежая БД: опросы заняли 12.5 с / 33.1 с / 3.1 с,
ошибок/трейсбеков нет; сигналы создаются, pending→filled работает (в предыдущем прогоне того же теста:
6 сигналов, 6 filled, отчёт с VWAP24 и /top-совместимой статистикой).

## 5. Юнит-тесты live-исполнителя (`research/test_live.py`, фейковые клиенты, без сети)

- dry-run: валидный кандидат → `planned`, кандидат с изменившейся ценой → `skipped`, партнёр не вызывается — **PASS**;
- live без `confirm` → `RuntimeError` (защита) — **PASS**;
- live с `confirm` и фейковым партнёром: `buy_nfts` с ценой-лимитом → `list_nft` по exit_ask
  (11.80), результат `bought_listed` — **PASS**;
- проверка отсутствия ключа: live требует токен — **PASS** (по коду).

## 6. Известные замечания/ограничения (не ошибки)

- В `research/analyze_bot.py` колонка `taken` считается наивно (по entry ≤ capital) — для таблицы
  портфелей использовать значения из `engine.portfolio_state` (в отчётах раннера: 100 GRAM → 11 сделок,
  250 → 35, 500 → 64, 1000+ → 65).
- Симуляция по-прежнему оценивает открытые позиции по целевой цене (ask F2) — unrealized не является
  реальной прибылью.
- MRKT — только ручное использование (правила запрещают автоматизацию); Tonnel закрыт;
  GetGems — платный API-ключ; Fragment — нет API.
- Live-режим (`giftflip/live.py`) на реальных деньгах не запускался: нет Partner API key и
  отдельного разрешения пользователя.

## Итог

Все проверки, не требующие ключей/разрешений, пройдены (**ALL PASS**). Итоговый машинный лог:
`docs/verification/verify_20261230-145534.txt`. Живые пробы API:
`docs/verification/api_probe_20261230-144624.txt`.
