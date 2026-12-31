# Ночной бэклог улучшений GiftFlip (2026-12-30 → 31)

Правила: каждый ночной запуск берёт **следующий незакрытый пункт** (1–2 за раз), реализует
в стиле существующего кода, тестирует (`compileall`, `verify_all.py`, `test_ui.py`,
`test_live.py`, `stress`), отмечает `[x]` здесь, обновляет `DIALOGUE_LOG.md`/README при
необходимости и публикует на GitHub (`research/publish_github.py` — новые файлы добавить
в его `collect_files()`). Если менялся код, который загружает раннер, — раннер аккуратно
перезапускается на **той же** БД (`scripts/start_night_run.ps1`, `-Minutes` = минуты до 10:05).

Реальных сделок нет: никаких покупок/продаж/переводов, `.secrets` не трогать.

- [x] 1. **Уведомления о сделках в бот** (сделано 31.12 01:18). Runner: `notify_new_trades()` —
  батч новых paper-входов и закрытий, троттлинг `--notify-interval` (600 c), без спама при старте;
  тест `research/test_notify.py`.
- [x] 2. **Дашборд: график equity** (сделано 31.12 01:18). В `/api/state` — `equity_series`
  (ts, equity по минимальному капиталу, до 600 точек), в `index.html` — inline-SVG спарклайн;
  колонка «Возр.,ч» (`age_h`) в таблице открытых позиций.
- [x] 3. **Отчёт: разбивка по источникам и худшие позиции** (сделано 31.12 03:18). В `stats()`:
  `by_source` (сигналы/filled/missed/fill_rate по pair_gap/below_prev_floor), `open_marked_down`,
  `open_in_minus`, `worst_open`; выведено в `report_text()` и `ui.report`.
- [x] 4. **`/export` в боте** (сделано 31.12 03:18). `TgBot.send_document` (multipart),
  `build_trades_csv()` (CSV всех paper-сделок), `/export` шлёт `giftflip_trades.csv` и
  `giftflip_report.txt`; команда зарегистрирована в setMyCommands и HELP.
- [x] 5. **Юнит-тест движка (оффлайн)** (сделано 31.12 05:19). `research/test_engine_unit.py` с
  фейковым клиентом: pair_gap → fill, дедуп в одном опросе, снижение цены (fill по 9.7),
  missed(gone), закрытие по расписанию (pnl = 11.99×0.98−10), dup-guard, `portfolio_state`;
  без сети. Заодно в движке: дедуп `seen_new` в опросе и `missed(dup)` в резолвере.
- [x] 6. **`docs/ARCHITECTURE.md`** (сделано 31.12 05:20). Схема модулей, поток данных опроса,
  таблицы SQLite, инварианты (VWAP-фильтр, `max_gap_ratio`, haircut λ, paper-выход, портфель);
  ссылка из README, файл в `verify_all`/`publish_github`.
- [x] 7. **Stress: расширить** (сделано 31.12 07:22). Сценарий `fees` «Выше издержки
  (fee3%+вывод)»: как реалистичный, но fee 3% и −0.6 GRAM вывода при зависании лота
  (`_trade_ev`: `fee`/`withdraw_fee` из сценария); отображение в `/stress` (fee/вывод в строке
  параметров) и в `format_stress`; тест `research/test_stress.py` (математика EV, 5 сценариев,
  `simulate` с cash-ограничением, UI ≤ 4096).
- [x] 8. **Дашборд: UX таблиц** (сделано 31.12 07:22). Клиентская сортировка по клику на
  заголовок (`th.sortable`, состояние в `sortState` переживает автообновление), фильтр
  открытых позиций (по коллекции/паре) и сигналов (по статусу), подсветка mark (ok/bad),
  сохранение scrollTop таблиц при перерисовке, мобильный скролл; автообновление 10 с не
  сломано; JS проверен `node --check`, маркеры — в `test_ui.py`.
- [x] 9. **Бот: `/errors` и «за сутки»** (сделано 31.12 13:35). `stats().last24h`
  (сигналы/сделки/закрытые/realized за 24 ч), экран `ui.errors` (последние error/warn из
  `events` + сводка за 24 ч), команда `/errors` и кнопка «🛠 Ошибки»; сводка «За 24ч» также
  в «🔥 Сейчас» (`/now`).
- [x] 10. **Устойчивость рестартов** (сделано 31.12 13:35). Фикс: `Engine.__init__` приводит
  `last_poll_ts` из meta к float (был str); `research/test_restart.py` — 3 рестарта на одной БД:
  pending-сигнал исполняется после рестарта, дублей сигналов/сделок нет, курс и `opportunities()`
  работают. Заодно: `Engine.opportunities()` (свежие лоты в листинге для ручного входа/алертов,
  с USD), экраны «🔥 Сейчас» (`/now`) и «🚀 Live» (`/live` — чеклист готовности пилота).

## Реальность сделок и исследование (добавлено 30.12 23:55)

- [x] **R0 (сделано 30.12 23:53).** `giftflip/reality.py` + `/reality` + секция дашборда
  «Проверка реальности сделок»: судьба лотов-сигналов и статусы (unlisted/withdrawn/
  giveaway_locked), модель P vs факт, mark-to-market, цель vs VWAP24, slippage закрытых.
- [x] 11. **Reality-check v2 / калибровка λ** (сделано 31.12 13:55). `research/calibrate_lambda.py`:
  по ночной БД (356 сделок) — 1ч: gone 61.8%, unlisted-прокси 38.5% vs модель P1h 16.7% (×2.65);
  6ч: gone 82.7%, unlisted 51.3% vs модель P6h 69% (×0.61); средний множитель к λ по unlisted
  (1ч+6ч) = ×1.63. В движок добавлен `Config.hazard_mult = 1.6` (CLI `--hazard-mult`), умножает
  и observed, и fallback-интенсивность; haircut 0.5 сохранён; тест `research/test_calibrate.py`.
  Цифры и вывод (нужна двухфазная модель) — в RESEARCH_NOTES; новый кандидат в бэклог: 15.
- [x] 16. **Фильтр качества — ставка на плюс** (сделано 31.12 17:20). `research/optimize_filters.py`:
  при λ×1.6 и `min_profit = 1.0 GRAM` стресс EV на ночной/дневной БД: real +0.83/+1.04,
  fees +0.65/+0.90; P50 50 GRAM: real +4.00/+6.63, fees +2.47/+4.93 (плохой −1.14/−0.86).
  Дефолт `min_profit` 0.30 → 1.0 везде (движок, runner, `start_night_run.ps1`, live `--target`);
  VWAP-фильтр ужесточать нельзя (данные хуже); тест `research/test_filters.py`.
- [ ] 15. **Двухфазная модель выхода (reality v4).** Одна экспонента не описывает форму:
  быстрый «снайп» в 1ч (38.5% unlisted) + медленный хвост (до 6ч ещё 12.8%) → mixture/Weibull
  или эмпирическая survival-кривая по лотам; сравнить EV/сделки и hold-время на ночной БД.
- [x] 12. **Reality-check v3 (цель F2)** (сделано 31.12 13:50). В `signals`/`trades` добавлен
  `target_nft_id` (F2-лот пары, против которого продаём; ALTER-миграция старых БД), таблица
  `target_lots` и `Engine._track_target_lots()` (`search_by_ids` по открытым сделкам, статусы
  unlisted/withdrawn/…); `reality.collect()` → `target_fate` (n, gone, share, statuses, median
  delay), вывод в `format_reality`, `/reality` и дашборде («пока нет данных» на старых БД, данные
  копятся с новых сделок). Тесты: `test_engine_unit` (`target_nft_id == L2`, `target_lots=1`),
  `test_ui` (секция «Цель F2»).
- [ ] 13. **Исследование (каждый ночной запуск).** Новости/изменения рынка (Portals/MRKT/
  Fragment/GetGems/Tonnel, комиссии, новые коллекции/площадки) → 3–5 строк в RESEARCH_NOTES;
  проверить, не появились ли новые API для мониторинга.
- [ ] 14. **Исследование стратегий.** Trait/номер-миспрайсинг, коллекционные офферы, кросс-маркет
  на свежих данных — выводы в RESEARCH_NOTES.
