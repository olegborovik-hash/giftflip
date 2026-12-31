# API-справочник: Telegram NFT-подарки и вспомогательные сервисы

Проверено живыми запросами **2026-12-30 14:46 MSK** (сырой лог: `docs/verification/api_probe_20261230-144624.txt`).
Все данные ниже — результат реальных проб + документации площадок; ничего не додумано.

## Сводка

| Площадка | Сайт / API | Доступ на 2026-12-30 | Используется в проекте |
|---|---|---|---|
| **Portals** | `portals.tg`, API `https://portal-market.com/api` | Публичный read API **работает без токена**; Partner API (торговля) — по ключу из mini app | **Да** (основной источник) |
| **MRKT** | `mrkt.land` (не отвечает), mini app `t.me/mrkt`, API `https://api.tgmrkt.io/api/v1` | Без токена: feed 404, auth 403 `Forbid 1`. Нужен `Cookie: access_token` из Telegram initData. **Правила MRKT запрещают автоматизированные запросы** | Нет (запрещено правилами) |
| **Tonnel** | `tonnel.network`, API `https://gifts2.tonnel.network/api/pageGifts` | **410 `MARKETPLACE_CLOSED`** — «The marketplace is closed. TONNEL and USDT withdrawals remain available.» | Нет (закрыт) |
| **GetGems** | `getgems.io`, API `https://api.getgems.io/public-api` | Публичный REST API с gift-эндпоинтами существует, но требует `Authorization` (ApiKeyAuth); без ключа 401, при неактивном токене 402 «Payment is required» — платный Read API | Нет (нет бесплатного доступа) |
| **Fragment** | `fragment.com` | Веб-сайт (200), публичного документированного API нет | Нет |
| **Telegram Bot API** | `https://api.telegram.org/bot<token>/…` | Работает; бот @giftflip_monitor_bot создан через @BotFather | **Да** (интерфейс бота) |
| **GiftSniper** | `giftsniper.com` | Сторонний агрегатор (Portals, MRKT, Fragment, GetGems, Telegram) + платный API от $3/мес | Нет (данные к сведению) |

---

## 1. Portals — публичный API (без авторизации)

Base: `https://portal-market.com/api`
Заголовки для стабильной работы: `Origin: https://portals.tg`, `Referer: https://portals.tg/`, обычный User-Agent.

| Метод | Путь | Статус (проба) | Что отдаёт |
|---|---|---|---|
| GET | `/market/config` | 200 | комиссии и курсы: `commission=0.02`, `offer_fee=0.01`, `withdrawal_fee=0.6`, `usd_course`, `rub_course`, `cooldown` (60 c), `collection_offers_mode`, `collection_offers_unsecured` и др. |
| GET | `/market/volume` | 200 | `total_volume_24h` (на 30.12.2026 ≈ 864 888 GRAM), `volume_change_percent` |
| GET | `/collections?limit=&offset=` | 200 | список коллекций (до 100 за запрос): `id`, `name`, `short_name`, `floor_price`, `supply`, `listed_count`, `sales_24h_count`, `day_volume`, `volume`, `market_cap` |
| GET | `/collections/{id}` | 200 | карточка коллекции (те же поля) |
| GET | `/collections/{id}/metrics?group_by=hour\|day\|week\|month` | 200 | история: `avg_price` (реальные проданные цены), `total_volume`, `floor_price`, `interval_time` |
| GET | `/collections/floors` | 200 | `floorPrices` по short_name коллекций |
| GET | `/collections/models/backgrounds/floors?models=A,B` | 200 | флоры по model×backdrop; **осторожно**: глобально по имени модели, возможны коллизии имён между коллекциями |
| GET | `/nfts/search?sort=price_asc&limit=50&offset=0&collection_id=…` | 200 | листинги коллекции (цены по возрастанию). **Порядок параметров важен: `sort` первым**; `limit` максимум 50 |
| GET | `/nfts/search?sort=…&limit=…&offset=…&collection_id=…&filter_by_models=…&filter_by_backdrops=…` | 200 | фильтр по паре model×backdrop (стакан пары) |
| GET | `/nfts/search?ids=…&limit=…` | 200 | проверка статусов лотов пачкой (до 50 id) |
| GET | `/nfts/{id}` | 200 | карточка лота: `id`, `tg_id`, `collection_id`, `external_collection_number`, `price`, `attributes` (model/symbol/backdrop + rarity_per_mille), `listed_at`, `status`, `floor_price`, `unlocks_at`, `ton_address`, `is_crafted`, `import_source` |
| GET | `/nfts/stats` | 200 | `{listed_count, unlisted_count}` |
| GET | `/collections/filters?collection_id=…` | 200 | фильтры (в нашем запросе пустые; формат требует иного параметра — не используется) |
| GET | `/offers/nft/{id}` | **401** `missing auth` | стакан офферов по лоту — только с авторизацией (TMA) |
| GET | `/collection-offers/{id}/top` | **401** | топ коллекционных офферов — только с авторизацией |
| GET | `/market/actions?limit=` | **401** | лента действий (продажи и т.п.) — только с авторизацией |
| GET | `/users/event/leaderboard` | **401** | лидерборд — только с авторизацией |

Наблюдаемые заголовки лимитов (из истории проекта): `/nfts/search` — `x-ratelimit-limit: 2`, `/collections/models/backgrounds/floors` — 5. Клиент `giftflip/portals.py` держит паузу 0.55 c между запросами к одному пути и ретраит 429.

## 2. Portals — Partner API (торговля)

Base: `https://portal-market.com/partners`
Авторизация: заголовок `Authorization: partners <token>` (ключ выдаётся в mini app Portals, раздел Partner API; один ключ на пользователя; показывается один раз).
Документация: `https://docs.portals.tg/developers/api/` (есть `https://docs.portals.tg/llms.txt` — 7.5 КБ и `llms-full.txt` — 157.5 КБ; OpenAPI за авторизацией).

**Тарифы/лимиты (из docs):**

| План | Лимит | Цена / 30 дней |
|---|---|---|
| Free | 1 req/s | бесплатно, при условиях: аккаунт старше 7 дней; было рыночное/кошелёк-действие за 14 дней; баланс ≥ 10 GRAM (включая замороженные под офферы) |
| Paid | 5 req/s | 50 GRAM |
| Paid | 20 req/s | 100 GRAM |

**Ключ и write-доступ (цитата из docs.portals.tg/llms-full.txt, 31.12.2026):** ключ выдаётся автоматически при первом открытии страницы Partner API в mini app (profile menu → Partner API, https://t.me/portals/market?startapp=to_partnerapi), один на Telegram-пользователя, полный ключ показывается один раз; перевыпуск мгновенно убивает старый. **Новый ключ умеет только читать** (`GET`); остальные методы → `403 PARTNER_READ_ONLY`. Чтобы покупать/продавать/ставить офферы/выводить, включите write-доступ на странице Partner API: он **начинает работать через 24 часа** после включения (бот пришлёт сообщение с точным временем); выключение действует сразу; перевыпуск ключа сохраняет настройку. Free-план (1 req/s) — для аккаунтов: старше 7 дней, было рыночное/кошелёк-действие за 14 дней (покупка, продажа, листинг, оффер, депозит или вывод), баланс Portals ≥ 10 GRAM (замороженные под офферы включены); страница Partner API показывает выполнение условий; пока условия не выполнены — `403 PARTNER_FREE_PLAN_CONDITIONS`; после выполнения free-план активируется и ключ работает в течение ~30 секунд (если условия перестали выполняться — перестаёт за ~2 минуты). Платные планы без условий. Портал никогда не спрашивает ключ — не пересылайте его в чат.

**Эндпоинты (по docs.portals.tg):**

- **Collection offers:** `POST /collection-offers`, `POST /collection-offers/best`, `POST /collection-offers/bulk-update`, `POST /collection-offers/cancel`, `GET /collection-offers/collections`, `GET /collection-offers/{collection_id}/all`, `GET /collection-offers/{collection_id}/my`, `GET /collection-offers/{collection_id}/top`, `POST /collection-offers/{offer_id}/accept`
- **Collections:** `GET /collections/attribute-floors`, `GET /collections/backdrops/floors`, `GET /collections/floors`, `GET /collections/models/backgrounds/floors`, `GET /collections/preview`, `GET /collections/{collection_id}/metrics`
- **Deposits / market / users:** `POST /deposits`, `GET /market/actions`, `GET /market/actions/after`, `GET /market/config`, `GET /users/actions`, `GET /users/{user_id}`, `GET /users/wallets`, `POST /users/wallets/withdraw`, `GET /users/wallets/withdrawals/statuses`
- **NFTs:** `POST /nfts` (покупка, до 50 шт.: `{"nft_details":[{"id":"…","price":"12.5"}]}`, ответ `purchase_results` со `status: success|failed` + `total_purchased/total_failed/total_spent`), `POST /nfts/bulk-list`, `POST /nfts/bulk-unlist`, `GET /nfts/owned`, `GET /nfts/search`, `GET /nfts/stats`, `POST /nfts/transfer`, `POST /nfts/withdraw`, `GET /nfts/withdrawals/statuses`, `POST /nfts/{nft_id}/list` (`{"price":"15"}`), `POST /nfts/{nft_id}/unlist`
- **Offers на конкретный подарок:** `POST /offers/` (`{"offer":{"nft_id":"…","offer_price":"8.26","expiration_days":1}}`; сумма от 0.5 до 100000 GRAM, ≤2 знаков, ниже цены листинга; 0.01 GRAM сбор; средства замораживаются), `GET /offers/nft/{nft_id}`, `GET /offers/placed`, `GET /offers/received`, `PATCH /offers/{offer_id}`, `POST /offers/{offer_id}/accept`, `POST /offers/{offer_id}/cancel`, `POST /offers/{offer_id}/reject`
- **Arena:** `POST /arena/bet`, `GET /arena/inventory`, `GET /arena/state`

Клиент в проекте: `giftflip/portals_partner.py`; live-исполнитель (dry-run по умолчанию): `giftflip/live.py`; read-only проверка ключа (`GET`-эндпоинты, без сделок): `research/partner_check.py`.

**Проверка доступа без ключа (31.12.2026, `research/probe_partner_auth.py`):** все торговые пути (`GET /wallet`, `/offers/placed`, `/nfts/owned`, `POST /offers/`, `POST /collection-offers/`, `POST /nfts`, `POST /nfts/{id}/list`, `POST /nfts/{id}/unlist`) без ключа отвечают **401** `{"message":"auth sign is invalid due to split length"}` — эндпоинты существуют и требуют Partner-ключ. Cloudflare перед `portal-market.com` блокирует не-браузерный User-Agent (403 error 1010), поэтому `portals_partner.py` шлёт те же браузерные заголовки (`origin`/`referer`/UA), что и `portals.py`.

**Комиссии Portals (проверено live):** продавец 2%; покупатель 0%; постановка/изменение оффера 0.01 GRAM (не возвращается); вывод подарка 0.6 GRAM; пополнение/вывод GRAM — только сетевой сбор TON. Для +0.3 GRAM на флоре 8.75 нужна скидка ≈5.6% (оффер 8.26), на флоре 16 — 3.9%, 30 — 3.0%, 100 — 2.3%.

**Курсы на 31.12.2026 09:16 UTC (`GET /market/config`):** `usd_course = 0.697948` ($/GRAM), `rub_course = 57.93` (₽/GRAM) → 5000 ₽ ≈ 86.3 GRAM ≈ $60.2; 50 GRAM ≈ 2896 ₽ ≈ $34.9. Движок кэширует курсы в `meta` (`gram_usd`, `gram_rub`, `rates_updated_ts`; обновление раз в 300 с) и показывает прибыль в USD (GRAM в скобках).

**Миграция схемы:** `collections.vwap_24h` (VWAP реальных продаж за 24ч) добавляется автоматически (`ALTER TABLE`) при старте движка.

---

## 3. MRKT

- Mini app: `https://t.me/mrkt` (бот `@mrkt`), канал `@official_mrkt`, поддержка `@mrkt_help_service_bot`, FAQ `https://faq.mrkt.land/`.
- API: `https://api.tgmrkt.io/api/v1` (Cloudflare; клиент обязан использовать TLS-имитацию браузера, в проекте — `curl_cffi` с `impersonate="chrome"`; `Origin`/`Referer` = `https://cdn.tgmrkt.io`).
- Авторизация: `Cookie: access_token=<uuid>`; токен получается обменом Telegram WebApp `initData`: `POST /api/v1/auth {"data": initData, "appId": null}` (без валидного initData — 403 `Forbid 1`; проверено). Токен живёт несколько часов. Заголовок `Authorization` не работает — только Cookie.
- Найденные эндпоинты (по коду исследования gift-sniper, сентябрь 2026):
  - `POST /api/v1/gifts/saling` — листинги: тело фиксированной формы (`collectionNames`, `modelNames`, `backdropNames`, `ordering` ∈ None|Price|Number, `count` ≤ 20, `cursor`, `lowToHigh`, `minPrice`, `maxPrice`, …); `salePrice` — цена покупателя (включает 2% сбора: `salePriceWithoutFee * 1.02`), `floorPriceNanoTONsByBackdropModel` всегда null.
  - `POST /api/v1/feed {"count":20,"cursor":""}` — поток событий `listing` / `sale` / `change_price` (реальные цены продаж!), строго по времени, cursor-пагинация.
  - Прочие (`/api/v1/orders`, офферы) публично не проверялись.
- Без токена (проверено 30.12.2026): `/api/v1/feed` → 404, `/api/v1/auth` без initData → 403 `Forbid 1`, `cdn.tgmrkt.io` → 200, `mrkt.land` → таймаут, `faq.mrkt.land` → 200.
- Механики (FAQ): **оффер** — только на выставленный подарок, сумма в залоге на балансе GRAM, один активный оффер на подарок, минимум — доля от цены листинга, при принятии продавец получает цену оффера минус комиссия; **ордер** — заявка на покупку по параметрам, живёт 7 дней, средства не блокируются, списываются при покупке.
- **Ограничение:** правила MRKT прямо запрещают автоматизированные запросы («Любые взаимодействия с MRKT через автоматизированные запросы запрещены») → в проекте MRKT не автоматизируется.

## 4. Tonnel

- API: `POST https://gifts2.tonnel.network/api/pageGifts` (заголовки `Origin/Referer: https://market.tonnel.network`). В сентябре 2026 работал без авторизации (лимит 30 лотов на запрос, фильтр — JSON-строка; `price*1.1` — цена покупателя, комиссия 10%).
- **30.12.2026 API вернул HTTP 410:** `{"status":"error","code":"MARKETPLACE_CLOSED","message":"The marketplace is closed. TONNEL and USDT withdrawals remain available."}` — маркетплейс закрыт, доступны только выводы TONNEL/USDT. `market.tonnel.network` — 200 (SPA), `tonnel.network` — 200.
- Вывод: Tonnel как площадка для арбитража сейчас непригоден.

## 5. GetGems

- Сайт: `https://getgems.io/` (200, Cloudflare).
- Публичный REST API: base `https://api.getgems.io/public-api`, документация `https://api.getgems.io/public-api/docs`, OpenAPI `https://api.getgems.io/public-api/docs.json` (97 путей, 223 КБ).
- Авторизация: `Authorization` header (ApiKeyAuth); без него 401 `'Authorization' header required`. В ответах предусмотрен 402: «The Read API token is inactive or expired. Payment is required to activate…» → бесплатного доступа нет. Лимит (из поиска): 400 запросов / 5 минут на клиента.
- Gift-эндпоинты (из OpenAPI): `GET /v1/gifts/collections`, `GET /v1/gifts/collections/top`, `GET /v1/gifts/offchain/owner/{ownerAddress}`, `GET /v1/gifts/offchain/{collectionAddress}/owner/{ownerAddress}`, `POST /v1/gifts/request-transfer`, `POST /v1/gifts/confirm-transfer`, `POST /v1/gifts/offchain/transfer/{address}`, `POST /v1/gifts/offchain/move-to-tg`, `GET /v1/nfts/history/gifts`, `GET /v1/nfts/offchain/on-sale/gifts`.
- Также в API есть офферы (`POST /v1/offer/nft/create`, `POST /v1/offer/collection/create`, `POST /v1/offer/accept`, `GET /v1/offers/nft/{nftAddress}`, `GET /v1/offers/collection/{collectionAddress}` и др.), продажа (`POST /v1/nfts/list`, `POST /v1/nfts/buy-fix-price/{nftAddress}`, `GET /v1/nfts/on-sale/{collectionAddress}`), коллекции/история/статистика/топы, Fragment-платежи (Stars/Premium).
- Вывод: технически API подходит для мониторинга, но нужен платный Read API token; интеграция не делалась.

## 6. Fragment

- `https://fragment.com/` и `https://fragment.com/gifts` — 200 (HTML, авторитетный сайт Telegram для аукционов юзернеймов/номеров/подарков).
- Публичного API (документированного REST) не найдено; взаимодействие — через веб-интерфейс/кошелёк TON. Комиссия для подарков по публикациям ~5% (не проверено).

## 7. Telegram Bot API и внутренние механики

- Base: `https://api.telegram.org/bot<TOKEN>/…`.
- Используемые методы: `getMe` (проверено: бот `@giftflip_monitor_bot`, id 9015876320), `getUpdates` (long polling, timeout 20 c), `sendMessage`.
- Токен бота: `.secrets/giftflip_bot_token.txt` (создан через @BotFather в аккаунте «Миха» @krutoichel1234; в репозиторий/память не записывается).
- Внутренний маркет Telegram (продажа подарков за Stars, холд 21 день) — публичного API нет; из статей: комиссия ~10% (GRAM) / ~20% (Stars).
- Telegram user API (Telethon) — не используется (нет api_id/hash; для MRKT токена потребовался бы вход по телефону — не делаем).

## 8. Сторонние и исследовательские источники

| Ресурс | Что даёт | Статус |
|---|---|---|
| `giftsniper.com` | агрегатор лотов/флоров/продаж/офферов Portals, MRKT, Fragment, GetGems, Telegram; API от $3/мес | сайт 200 |
| `docs.portals.tg` | документация Partner API + llms.txt/llms-full.txt | 200 |
| `github.com/ufosog/gift-sniper` | код и датасет исследования (Habr, сент. 2026), MIT | изучен локально |
| `habr.com/ru/articles/1086736/` | статья-исследование: флип по рынку даёт медиану −2% | 200 |
| Kaggle `ufosog/telegram-gifts-prices-and-confirmed-sales` | 54 447 лотов, 4 420 подтверждённых продаж (MRKT, сент. 2026) | скачан, проанализирован |

## 9. Что из этого использует код проекта

- `giftflip/portals.py` — Portals public API.
- `giftflip/portals_partner.py` — Portals Partner API (торговля; нужен ключ).
- `giftflip/engine.py`, `runner.py`, `bot.py` — мониторинг/симуляция/Telegram-бот (только Portals public + Telegram Bot API).
- `giftflip/live.py` — live-исполнитель (dry-run по умолчанию; покупка `POST /partners/nfts`, листинг `POST /partners/nfts/{id}/list`; включается только `--live --confirm` + ключ).
- `research/api_probe.py` — скрипт живой проверки всех API (результат в `docs/verification/`).
