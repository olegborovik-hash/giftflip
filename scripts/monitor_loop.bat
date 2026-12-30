@echo off
rem Long-running GiftFlip paper monitor (NO real trades).
rem Runs the runner for 24h, restarts it after exit; state is kept in the SQLite DB.
rem Stop: Ctrl+C in this window. To autostart on logon, add this file to Task Scheduler.
cd /d "%~dp0.."
:loop
python -m giftflip.runner --minutes 1440 --interval 60 --collections 12 --digest-min 60 ^
  --min-profit 0.3 --min-sales 150 --min-turnover 0.10 ^
  --pairs-sample 4 --pairs-pool 8 --pair-ttl 900 ^
  --max-gap-ratio 1.5 --max-exit-to-vwap 1.5 ^
  --capitals 100,250,500,1000,2000,5000 ^
  --db data\giftflip_bot_long.db
timeout /t 30 /nobreak >NUL
goto loop
