"""Runtime bot settings persisted in data/settings.json (hot alerts + risk alerts).

Managed from Telegram by the owner: /alerts [min GRAM] [cooldown s],
/alerts stuck <hours>, /alerts dd <pct>, /alerts on|off.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "settings.json"
DEFAULTS: dict[str, object] = {
    "hot_min_profit": 2.0,
    "hot_cooldown": 30.0,
    "stuck_hours": 6.0,
    "drawdown_pct": 5.0,
    "risk_alerts": True,
}


def load(path: Path | None = None) -> dict:
    out = dict(DEFAULTS)
    p = Path(path) if path else FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, dv in DEFAULTS.items():
                if k not in data:
                    continue
                if isinstance(dv, bool):
                    out[k] = bool(data[k])
                else:
                    out[k] = float(data[k])
    except (OSError, ValueError, TypeError):
        pass
    return out


def save(values: dict, path: Path | None = None) -> dict:
    cur = load(path)
    for k, dv in DEFAULTS.items():
        if k not in values or values[k] is None:
            continue
        if isinstance(dv, bool):
            cur[k] = bool(values[k])
        else:
            try:
                cur[k] = float(values[k])
            except (TypeError, ValueError):
                pass
    p = Path(path) if path else FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    return cur
