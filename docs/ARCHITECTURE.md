# Архитектура GiftFlip (paper-trading, без реальных сделок)

Документ описывает модули, поток данных, таблицы SQLite и инварианты симулятора.
Ни один модуль не подписывает транзакции и не отправляет реальные ордера на маркетплейс:
`live.py` — только dry-run каркас исполнителя Portals Partner API.

## 1. Схема верхнего уровня

```
                 ┌──────────────────────────────┐
  Portals public │  giftflip/portals.py         │  GET /collections, /nfts/search,
  API (no auth)  │  PortalsPublic(client)       │  /collections/{id}/models/.../floors,
                 └──────────────┬───────────────┘  /nfts/{id} (search_by_ids), /collections/{id}/metrics
                                │
                                ▼
                 ┌──────────────────────────────┐
                 │  giftflip/engine.py          │  Engine.poll_once() раз в `interval` (60 c):
                 │  Config + Engine             │  сигналы → pending → resolved (fill/missed) → trades
                 └───────┬──────────────┬───────┘  → lots → mark-to-market / paper-exit → equity
                         │              │
              SQLite (data/*.db)         │  RLock-декоратор `_locked` для poll/stats/report
                         │              │
   ┌─────────────────────┼──────────────┼─────────────────────────────┐
   │                     ▼              ▼                             │
   │  giftflip/ui.py      giftflip/runner.py      giftflip/webapp.py │
   │  HTML-экраны бота    Telegram-бот (@giftflip_monitor_bot):       │
   │  (меню/статус/...)   long-poll getUpdates, команды, уведомления, │
   │                      /export (CSV+отчёт), поднимает webapp и     │
   │                      движок в потоке                             │
   │                                                                │
   │  giftflip/reality.py   giftflip/stress.py     giftflip/tunnel.py│
   │  проверка реальности   стресс-сценарии        watchdog SSH-туннеля│
   │  исчезновения лотов    (EV + портфель)        для мини-аппа      │
   │                                                                │
   │  giftflip/live.py (dry-run каркас Partner API), portals_partner.py│
   └────────────────────────────────────────────────────────────────┘
```

## 2. Модули

| Модуль | Роль |
|---|---|
| `giftflip/portals.py` | Публичный клиент Portals (`/api`): коллекции, поиск лотов, книги пар, метрики, `search_by_ids`; `parse_pair` (model/backdrop из атрибутов), `parse_symbol`. |
| `giftflip/portals_partner.py` | Подписанный клиент Portals Partner API (`Authorization: partners <token>`): баланс, офферы, листинг, покупка — для будущего live-пилота; в бумажных прогонах не используется. |
| `giftflip/engine.py` | Ядро: `Config` и `Engine` — детект сигналов, резолв конкуренции, paper-сделки, вероятностная модель выхода, mark-to-market, equity по капиталам, `stats()`/`report_text()`/`final_report()`; курс GRAM/USD/RUB из `/market/config` (кэш в `meta`, 300 с) и USD-поля (`realized_usd`, `unrealized_usd`, `equity_usd`…). |
| `giftflip/stress.py` | Сценарии base/real/bad/hell по журналу сделок: EV на сделку + портфельная симуляция с блокировкой капитала (slip входа, exit_cut, λ×k, горизонт, stuck_cut). |
| `giftflip/reality.py` | Reality-check: судьба лотов-сигналов (gone/unlisted/withdrawn/giveaway_locked/missing), задержка исчезновения, модельные P vs фактическая доля исчезновения, mark<цели, цель vs VWAP24, слиппедж закрытых. |
| `giftflip/ui.py` | Текстово-HTML экраны Telegram-бота и inline-клавиатуры: меню, статус, отчёт, позиции, топ, коллекции, сигналы, стресс, сделки, реальность, help. |
| `giftflip/runner.py` | Точка входа бота: поток движка, long-poll Telegram, обработка команд/кнопок, уведомления о новых сделках (`notify_new_trades`), `/export` (`build_trades_csv`, `TgBot.send_document`), запуск webapp, финальный отчёт; закрытый доступ через `profiles.py` (owner-only, pending-заявки, `/allow` `/deny` `/budget` `/users`). |
| `giftflip/profiles.py` | Профили и доступ (`data/profiles.db`, `data/owner.json`): `Profiles` — owner bootstrap (`--owner-id` → env → owner.json → bot_chats), `get_or_register`, `is_allowed`, `set_status/role/budget`, `stats`. Хранит только Telegram id, роль, статус и лимит бюджета — без средств и ключей (non-custodial). |
| `giftflip/webapp.py` + `webapp/index.html` | Локальный дашборд/мини-апп `127.0.0.1:8787`: `/api/state` (`collect_state`: KPI, портфели, equity_series, открытые позиции с `age_h`, коллекции, сигналы, стресс, реальность), тёмный UI, автообновление 10 с. |
| `giftflip/tunnel.py` | Watchdog мини-аппа: поднимает/перезапускает `ssh -R 80:127.0.0.1:{port} serveo.net`, ловит публичный URL и обновляет web_app-кнопку меню бота (`setChatMenuButton`). |
| `giftflip/live.py` | Каркас будущего live-исполнения (Partner API): dry-run по умолчанию, `--live --confirm`, бюджет/позиции/цель, журнал `data/live_journal.jsonl`. Реальных сделок не делает без явного ключа и подтверждения. |
| `giftflip/scanner.py`, `planner.py`, `watch.py`, `bot.py` | Ранние инструменты v1 (сканеры/планировщик/вотчер/бот-заготовка); оставлены для воспроизводимости. |

## 3. Поток данных одного опроса (`Engine.poll_once`)

1. **Коллекции**: `GET /collections` → топ-`collections` по `sales_24h_count`; раз в `metrics_every` опросов — `metrics?group_by=hour`: `avg_sale_1h`, `vwap_24h` (VWAP реальных продаж за 24 ч; пишется в `collections` через COALESCE).
2. **Лоты**: `nfts_search(collection, limit=50, sort=price_asc)` по каждой коллекции → только `status in (None, 'listed')`; `current_items`, `current_pairs` (книги пар), `floor_zone_ids` (цена ≤ floor × (1 + `zone_pct`%)).
3. **Сигналы** (два источника, поле `source`):
   - `below_prev_floor`: лот новый или подешевел относительно прошлого опроса, а его цена ниже **прошлого** флора пары `(collection, model, backdrop)`; `exit_ask = prev_floor − 0.01`;
   - `pair_gap`: в книге пары (книга обогащается через `pair_listings` для `pairs_sample` самых дешёвых пар из пула `pairs_pool`, кэш `pair_ttl` с, ротация окна по опросам) `F2 > F1`: покупка по `F1`, цель `exit_ask = F2 − 0.01`.
   - `expected_net = exit_ask × (1 − fee) − entry`; проходят только сигналы с `expected_net ≥ min_profit`, `exit_ask ≤ entry × max_gap_ratio`, `exit_ask ≤ vwap_24h × max_exit_to_vwap`, `sales_24h ≥ min_sales_24h`, `turnover = sales_24h / listed ≥ min_turnover`, и не существующие за 6 ч (`_signal_exists`).
   - Внутри одного опроса дубли по `nft_id` отбрасываются (`seen_new`).
   - **Fast confirm (`fast_fill`, `fast_fill_max=3`)**: топ-свежие сигналы сразу перепроверяются
     `GET /nfts/{id}` в том же опросе — если лот ещё продаётся по цене ≤ входа, paper-вход
     открывается немедленно, иначе `missed(gone/price_up)`. Интервал опроса по умолчанию 30 с.
4. **Резолв pending-сигналов** (только `ts < now − 1`, т.е. из прошлых опросов): если по `nft_id` уже есть сделка → `missed(dup)`; если лот исчез → `missed(gone)`; если цена выросла выше `entry + 0.011` → `missed(price_up ...)`; если всё ещё ≤ `entry + 0.011` → paper-fill по текущей цене (при снижении цены — по лучшей, `entry`/`expected_net` обновляются; если `expected_net < min_profit` → `missed(price_up)`), `_open_trade`, статус `filled`.
5. **Лоты** (`lots`): upsert по `nft_id` (`first_seen_ts`, `last_seen_ts`, `price`, `listed_at_ts`, `floor_at_first`, `last_status`).
6. **Пропавшие лоты**: активные в прошлом опросе, но не замеченные сейчас, перепроверяются `search_by_ids` батчами по 50; если статус не `listed`/`None` → `gone_ts`, `last_status` (`unlisted` / `withdrawn` / `giveaway_locked` / `missing`).
7. **Управление сделками** (`_manage_trades`): для открытых paper-сделок mark = `min(exit_ask, floor_других_лотов_пары − 0.01)` (свой лот исключается); если `scheduled_exit_ts ≤ now` → закрытие по текущему `mark` (не по цели!), `pnl = exit_price × (1 − fee) − entry`; иначе mark-to-market.
8. **Equity**: `_save_equity` пишет снимок `portfolio_state(cap)` для каждого капитала из `capitals`.
9. `last_poll_ts`, `meta`, commit; счётчик `poll_count`.

## 4. Таблицы SQLite

| Таблица | Ключевые поля | Назначение |
|---|---|---|
| `meta` | `key`, `value` | `last_poll_ts` и прочие служебные значения (переживают рестарт). |
| `collections` | `id`, `name`, `floor`, `listed`, `sales_24h`, `day_volume`, `avg_sale_1h`, `vwap_24h`, `updated_ts` | Снимок коллекций и метрик; `vwap_24h` добавлен ALTER-миграцией для старых БД. |
| `lots` | `nft_id`, `collection_id`, `model`, `backdrop`, `symbol`, `number`, `price`, `first_seen_ts`, `last_seen_ts`, `listed_at_ts`, `floor_at_first`, `gone_ts`, `last_status` | Журнал наблюдаемых лотов и их исчезновений; основа hazard и reality-check. |
| `signals` | `id`, `ts`, `collection*`, `model`, `backdrop`, `nft_id`, `entry`, `exit_ask`, `expected_net`, `discount_pct`, `pair_depth`, `turnover`, `sales_24h`, `source`, `status`, `resolved_ts`, `reason` | Все кандидаты; `status ∈ pending/filled/missed`; `reason ∈ gone/price_up/dup`. |
| `trades` | `id`, `signal_id`, `collection*`, `model`, `backdrop`, `nft_id`, `entry`, `exit_ask`, `expected_net`, `fee`, `opened_ts`, `scheduled_exit_ts`, `exit_ts`, `exit_price`, `pnl`, `status`, `mark`, `mark_ts`, `lam`, `prob_1h/6h/24h/72h` | Paper-сделки; `status ∈ open/closed`; вероятности — модельные P(продажа ≤ h) на момент входа. |
| `equity` | `ts`, `capital`, `cash`, `positions_value`, `equity`, `open_positions` | Снимки портфеля по капиталам (график в дашборде, max drawdown). |
| `events` | `ts`, `kind`, `text` | Диагностика: `error`, `warn` (сбои запросов), прочее. |

## 5. Инварианты и почему так

- **Комиссия 2% продавца, 0% покупателя** (из `/market/config`); `expected_net` и `pnl` всегда за вычетом `fee × exit`.
- **Цель = чужой ask, а не «флор»**: продаём в стакан по `F2 − 0.01` (pair_gap) или `prev_floor − 0.01`, а не по абстрактному «флору».
- **`max_gap_ratio = 1.5`** отсекает «сказочные» зазоры (`F2` в разы выше `F1`): такой лот либо неликвид/ошибка данных, либо цель нереальна; без фильтра EV раздувается в разы (в v1 были зазоры 11.5 → 333 GRAM).
- **`max_exit_to_vwap = 1.5`**: цель должна быть правдоподобна относительно **VWAP реальных продаж за 24 ч** (флор — это ask, а не цена исполнения; по Kaggle/Habr фактическая продажа часто ниже флора). Отсекает цели, которые рынок не платит.
- **Ликвидность**: `min_sales_24h` и `min_turnover` не дают брать лоты в мёртвых коллекциях, где λ мала и позиция зависает.
- **Конкуренция**: сигнал исполняется (paper) только если на следующем опросе лот ещё висит по цене ≤ entry (+0.01); иначе `missed`. Это моделирует, что бот не один и не «покупает» уже проданное.
- **Один лот — одна сделка**: `_signal_exists` (6 ч) + `seen_new` + `dup`-guard в резолвере исключают повторные входы по одному `nft_id`.
- **Выход случаен**: `T_sell ~ Exp(λ)`, усечён `[0.05, 72]` ч, детерминированный seed по `signal_id` (воспроизводимость).
  - `λ = наблюдаемая интенсивность исчезновения лотов флор-зоны (события / лот-часы) × hazard_haircut (0.5)`; фолбэк — `−ln(1 − turnover)/24 × 3`.
  - `haircut 0.5`: reality-check показал, что ~40–45% исчезновений — это `withdrawn`/`giveaway_locked`/`unlisted`, а не продажи; поэтому в модель продаж идёт только половина наблюдаемого hazard.
  - `hazard_mult = 1.6`: калибровка по `research/calibrate_lambda.py` (unlisted-прокси, 1ч+6ч) —
    P6h модели ≈ 82% ≈ факту исчезновения 83%.
- **`min_profit = 1.0 GRAM`** — фильтр качества из `research/optimize_filters.py`: на ночной и дневной
  (out-of-sample) БД подмножество `exp ≥ 1.0` даёт положительный EV в реалистичном и «выше издержки»
  сценариях (real +0.83/+1.04, fees +0.65/+0.90; P50 50 GRAM: real +4.00/+6.63, fees +2.47/+4.93).
- **Публичный клиент:** throttle 1 req/s на путь (потокобезопасный; эмпирически быстрее 0.55 из-за
  429-шторма), параллельные запросы по коллекциям/книгам пар/метрикам, missing-lots перепроверяются
  только из прошлого снапшота, целевые F2-лоты — раз в 5 опросов; детерминированный порядок пула
  пар для попадания в кэш.
- **`fast_fill`**: топ-3 свежих сигнала перепроверяются `GET /nfts/{id}` сразу в том же опросе и
  могут открыть paper-вход немедленно (как быстрый бот).
- **Ошибки/предупреждения:** внешние 5xx/429 ретраятся в `PortalsPublic._get` (5 попыток с
  backoff); если после ретраев упал весь опрос из-за `PortalsError` → `events.kind='warn'`
  («poll skipped (upstream)»), `events.kind='error'` — только неожиданные исключения (БД/баги);
  отдельный упавший подзапрос → `warn`; бот продолжает со следующего опроса. Дашборд показывает
  «сбои опроса движка: всего / за 24ч / последний», бот — `/errors`.
- **Закрытие по рынку, а не по цели**: в `scheduled_exit_ts` сделка закрывается по `min(exit_ask, floor_чужих_лотоп − 0.01)` — если стакан просел, фиксируется убыток; mark-to-market исключает собственный лот.
- **Портфель**: сделки обрабатываются по `opened_ts`; сначала закрываются позиции с истёкшим `scheduled_exit_ts`, затем открывается новая, если `cash ≥ entry`. `equity = cash + стоимость позиций` (по цели для открытых, по `exit_price` для закрытых), `max_dd` по пику.
- **Потокобезопасность**: один `Engine` разделяют поток опросов и обработчики бота/веб-сервера; публичные методы (`poll_once`, `stats`, `portfolio_state`, `report_text`, `final_report`) обёрнуты в `_locked` (RLock), соединение с SQLite `check_same_thread=False, timeout=30`.

## 6. Расширение

- **Новые стратегии**: добавить источник в `poll_once` (поле `source` уже в `signals`/`trades`, `stats().by_source` разбивает fill rate).
- **Новые площадки**: реализовать клиент с интерфейсом `PortalsPublic` (collections/nfts_search/pair_listings/search_by_ids/metrics) и подменить `client` у `Engine`.
- **Live-исполнение**: `live.py` + `portals_partner.py`; по умолчанию dry-run, включение только `--live --confirm` с токеном в `.secrets/portals_partner_token.txt` (не в git).
- **Reality/статистика**: новые метрики добавлять в `reality.collect`/`stress.run_scenarios` и выводить в `ui`/дашборд.

## 7. Тесты и проверки

- `research/test_engine_unit.py` — оффлайн-тест движка на фейковом клиенте: pair_gap → fill, дедуп в одном опросе, снижение цены (fill по лучшей), missed(gone), закрытие по расписанию, dup-guard, `portfolio_state`.
- `research/test_engine2.py`, `test_ui.py`, `test_live.py`, `test_notify.py` — интеграционные/модульные проверки (UI, CSV-экспорт, live dry-run, уведомления).
- `research/verify_all.py` — импорт всех модулей, сверка БД v1/v2 с отчётами, `getMe` токена бота, наличие обязательных файлов.
- `python -m giftflip.stress --db ...`, `python -m giftflip.reality --db ...` — отчёты для выбранной БД.
