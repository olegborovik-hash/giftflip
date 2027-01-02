"""Final verification: imports, DB/report consistency, token, required files."""
from __future__ import annotations

import importlib
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OUT_DIR = ROOT / "docs" / "verification"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT = OUT_DIR / f"verify_{time.strftime('%Y%m%d-%H%M%S')}.txt"
lines: list[str] = []
fails = 0


def log(s: str) -> None:
    print(s)
    lines.append(s)


def check(name: str, cond: bool, extra: str = "") -> None:
    global fails
    status = "PASS" if cond else "FAIL"
    if not cond:
        fails += 1
    log(f"[{status}] {name} {extra}")


log("=" * 90)
log(f"VERIFY  {time.strftime('%Y-%m-%d %H:%M:%S')}")
log("=" * 90)

# 1. modules import
for mod in ("giftflip.portals", "giftflip.portals_partner", "giftflip.scanner", "giftflip.planner",
            "giftflip.watch", "giftflip.engine", "giftflip.stress", "giftflip.reality", "giftflip.runner",
            "giftflip.live", "giftflip.ui", "giftflip.webapp", "giftflip.tunnel", "giftflip.bot",
            "giftflip.profiles", "giftflip.settings", "giftflip.chart",
            "giftflip.live_campaign", "giftflip.live_watchdog"):
    try:
        importlib.import_module(mod)
        check(f"import {mod}", True)
    except Exception as exc:  # noqa: BLE001
        check(f"import {mod}", False, str(exc))

# 2. v1 DB vs report
def db_stats(path: str) -> dict:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
    out = {
        "signals": q("SELECT COUNT(*) FROM signals"),
        "filled": q("SELECT COUNT(*) FROM signals WHERE status='filled'"),
        "missed": q("SELECT COUNT(*) FROM signals WHERE status='missed'"),
        "trades": q("SELECT COUNT(*) FROM trades"),
        "closed": q("SELECT COUNT(*) FROM trades WHERE status='closed'"),
        "open": q("SELECT COUNT(*) FROM trades WHERE status='open'"),
        "closed_pnl": round(q("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed'"), 2),
    }
    con.close()
    return out


v1 = db_stats(str(ROOT / "data" / "giftflip_bot.db"))
v2 = db_stats(str(ROOT / "data" / "giftflip_bot_v2.db"))
log(f"v1 db: {v1}")
log(f"v2 db: {v2}")
check("v1 counts", v1 == {"signals": 51, "filled": 42, "missed": 9, "trades": 42, "closed": 4, "open": 38, "closed_pnl": 5.93})
check("v2 counts", v2 == {"signals": 76, "filled": 65, "missed": 9, "trades": 65, "closed": 14, "open": 51, "closed_pnl": 18.63})

r2 = (ROOT / "data" / "report-20261230-111237.txt").read_text(encoding="utf-8")
check("v2 report has signals 76", "Сигналы: 76" in r2)
check("v2 report has closed 14/18.63", "закрыто 14" in r2 and "сумма 18.63" in r2)
check("v2 report has fill rate 87.8", "fill rate: 87.8%" in r2)
check("v2 report has unrealized 82.88", "82.88" in r2)

# 2b. night DB vs final report
night = db_stats(str(ROOT / "data" / "giftflip_bot_night.db"))
log(f"night db: {night}")
check("night counts", night == {"signals": 418, "filled": 356, "missed": 60, "trades": 356,
                                "closed": 218, "open": 138, "closed_pnl": 278.71})
rn = (ROOT / "data" / "report-20261231-070429.txt").read_text(encoding="utf-8")
check("night report has signals 418", "Сигналы: 418" in rn)
check("night report has closed 218/278.71", "закрыто 218" in rn and "сумма 278.71" in rn)
check("night report has fill rate 85.6", "fill rate: 85.6%" in rn)
check("night report has unrealized 213.54", "213.54" in rn)

# 3. bot token getMe
tok_file = ROOT / ".secrets" / "giftflip_bot_token.txt"
if tok_file.exists():
    token = tok_file.read_text(encoding="utf-8").strip()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=20) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        check("bot token getMe", bool(d.get("ok")) and d["result"].get("username") == "giftflip_monitor_bot",
              f"@{d['result'].get('username')}")
    except Exception as exc:  # noqa: BLE001
        check("bot token getMe", False, str(exc))
else:
    check("bot token file exists", False)

# 4. required files
required = [
    "README.md", "LICENSE", ".gitignore",
    "giftflip/portals.py", "giftflip/portals_partner.py", "giftflip/live.py", "giftflip/engine.py",
    "giftflip/stress.py", "giftflip/reality.py", "giftflip/runner.py", "giftflip/bot.py", "giftflip/ui.py",
    "giftflip/webapp.py", "giftflip/webapp/index.html", "giftflip/tunnel.py",
    "giftflip/README.md", "giftflip/README_SIM.md",
    "docs/OVERVIEW.md", "docs/ARCHITECTURE.md", "docs/API_REFERENCE.md", "docs/DIALOGUE_LOG.md", "docs/VERIFICATION.md",
    "docs/RESEARCH_NOTES.md", "docs/BACKLOG.md",
    "docs/results/v2_report.txt", "docs/results/v2_stress.txt",
    "docs/results/night_report.md", "docs/results/night_report.txt", "docs/results/night_stress.txt",
    "docs/results/night_reality.txt", "docs/results/night_analysis.txt",
    "data/giftflip_bot_night.db", "data/report-20261231-070429.txt",
    "research/test_engine_unit.py", "research/test_stress.py", "research/test_profiles.py",
    "research/test_restart.py", "research/test_calibrate.py", "research/test_fast_fill.py",
    "research/test_filters.py", "research/test_resilience.py", "research/test_hot_alerts.py",
    "research/test_risk_alerts.py", "research/test_chart.py", "research/test_model_speed.py",
    "research/test_universe.py", "research/test_floor_gap.py", "research/test_merged_tactics.py",
    "research/test_live_campaign.py", "giftflip/live_campaign.py", "giftflip/live_watchdog.py",
    "scripts/start_live_0154.ps1", "scripts/start_live_watchdog.ps1",
    "research/readiness.py", "research/bid_exit_scan.py",
    "research/offers_plan.py",
    "research/test_live.py", "research/test_ui.py",
    "research/calibrate_lambda.py", "research/optimize_filters.py",
    "research/probe_partner_auth.py", "research/partner_check.py", "giftflip/profiles.py",
    "giftflip/settings.py", "giftflip/chart.py", "scripts/supervisor.ps1", "scripts/start_supervisor.ps1",
    "scripts/monitor_loop.bat", "data/giftflip_bot.db", "data/giftflip_bot_v2.db",
    "data/report-20261230-111237.txt", "data/analysis_v2.txt", "data/bot_chats.json",
    ".secrets/giftflip_bot_token.txt",
]
for rel in required:
    check(f"exists {rel}", (ROOT / rel).exists())

log("")
log(f"RESULT: {'ALL PASS' if fails == 0 else str(fails) + ' FAILURES'}")
OUT.write_text("\n".join(lines), encoding="utf-8")
print("saved:", OUT)
raise SystemExit(0 if fails == 0 else 1)
