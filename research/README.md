# research/ — скрипты исследования и проверки

Небольшие скрипты, которыми собирались данные и проверялись гипотезы. Тяжёлые
выгрузки (датасет Kaggle, клон gift-sniper, HTML/JS страниц) в репозиторий не входят.

| Скрипт | Назначение |
|---|---|
| `api_probe.py` | Живая проба всех API (Portals public/Partner, MRKT, Tonnel, GetGems, Fragment, Telegram) → `docs/verification/api_probe_*.txt` |
| `verify_all.py` | Верификация: импорты, сверка БД↔отчётов, токен бота, наличие файлов → `docs/verification/verify_*.txt` |
| `analyze_bot.py` | Итоговая аналитика прогона по SQLite (сигналы, сделки, портфели, экстраполяция) |
| `extra_stats.py` | Детали по сигналам/сделкам (бакеты времени, возраст позиций, разбор missed) |
| `scan_stats.py` | Сводка по `scan-*.json`: доля пар с зазором, распределение прибыли |
| `analyze_sales.py`, `kaggle_sales_prob.py`, `kaggle_pricechanges.py` | Анализ датасета Kaggle (MRKT, сен. 2026): P(продажи 1/6/24/72ч), цены vs флор |
| `vwap_check.py` | VWAP реальных продаж по коллекциям vs цели сделок |
| `roi_calc.py` | Экономика офферов: скидка под +0.3 GRAM, ROI при разных acceptance |
| `market_snapshot.py` | Снимок топ-коллекций Portals (флор, VWAP, оборот) |
| `test_live.py` | Юнит-тесты live-исполнителя (фейковые клиенты, без сети) |
| `test_ui.py` | Тесты UI-вью бота + веб-API на копии БД |
| `test_notify.py` | Юнит-тест уведомлений о сделках (фейковый бот, копия БД) |
| `test_engine2.py` | Smoke-тест движка (3 коллекции × 3 опроса) |

Сырые данные исследования (не в репозитории): `kaggle-ext/`, `gift-sniper-ext/`,
`kaggle.zip`, HTML/JS-дампы.
