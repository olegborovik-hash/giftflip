"""Watchdog for the controlled live campaign (02.01.2027, 17 GRAM budget, until 10:00).

Two modes:
  control  - detached safety controller: starts the campaign if the 01:54 launcher missed,
             restarts it after crashes/hangs, verifies finalization at --until, sends Telegram
             alerts/heartbeats and writes data/live_watch.log;
  observe  - lightweight in-session observer: exits when the campaign halts/finalizes, stalls
             for >5 min, breaks the budget or fails to start by 01:56, so the assistant wakes up.

No trading logic here: it only supervises `giftflip.live_campaign`.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "live_campaign.json"
REPORT_GLOB = "live_report-*.txt"
LAUNCHER_LOG = ROOT / "data" / "live_launcher.log"

from .live_campaign import make_notifier, parse_local_dt  # noqa: E402


def _log(path: Path, msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def _load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _exposure(state: dict) -> Decimal:
    total = Decimal("0")
    for o in (state.get("offers") or {}).values():
        if o.get("status") == "active":
            total += Decimal(str(o.get("cost") or (Decimal(str(o.get("bid") or 0)) + Decimal("0.01"))))
    for p in (state.get("positions") or {}).values():
        if p.get("status") not in ("sold", "closed_unconfirmed"):
            total += Decimal(str(p.get("cost") or 0)) + Decimal(str(p.get("offer_fee") or "0.01"))
    return total


def _campaign_pids() -> list[int]:
    # python.exe may be python3.11.exe / python3.exe depending on the Windows install
    ps = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -like '*giftflip.live_campaign*' -and $_.CommandLine -notlike '*live_watchdog*' } | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=25)
        return [int(x) for x in r.stdout.split() if x.strip().isdigit()]
    except Exception:  # noqa: BLE001
        return []


def _start_campaign(until_arg: str, not_before_arg: str, budget: float, log_path: Path) -> int | None:
    py = sys.executable
    args = [
        py, "-m", "giftflip.live_campaign", "--live", "--confirm", "--budget", str(budget),
        "--until", until_arg, "--not-before", not_before_arg, "--poll", "20", "--rps", "0.5",
        "--max-active-offers", "3",
    ]
    out = ROOT / "data" / "live_run_restart.log"
    err = ROOT / "data" / "live_run.err.log"
    try:
        out_fh = out.open("ab")
        err_fh = err.open("ab")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        p = subprocess.Popen(args, cwd=str(ROOT), stdout=out_fh, stderr=err_fh,
                             creationflags=flags, close_fds=True)
        _log(log_path, f"started live_campaign pid={p.pid}")
        return p.pid
    except Exception as exc:  # noqa: BLE001
        _log(log_path, f"failed to start live_campaign: {exc}")
        return None


def _kill(pid: int, log_path: Path) -> None:
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=20)
        _log(log_path, f"killed hung pid={pid}")
    except Exception as exc:  # noqa: BLE001
        _log(log_path, f"kill {pid} failed: {exc}")


def run_control(args) -> int:
    log_path = ROOT / "data" / "live_watch.log"
    notify = make_notifier(enabled=not args.no_notify)
    until_ts = parse_local_dt(args.until)
    start_ts = parse_local_dt(args.start_at)
    budget = Decimal(str(args.budget))
    restarts = 0
    heartbeats: set[int] = set()
    started = False
    # after starting/detecting a process, give it time to finish its first API cycle before
    # judging state staleness (API/network retries can take a while during an outage)
    grace_until = time.time() + 180.0
    _log(log_path, f"control watchdog started pid={os.getpid()} start={args.start_at} until={args.until} budget={budget}")
    while True:
        now = time.time()
        state = _load_state(STATE_FILE)
        pids = _campaign_pids()
        if now >= until_ts + 300:
            _log(log_path, "watchdog window finished")
            return 0
        if now < start_ts - 15:
            time.sleep(10)
            continue
        # start phase: launcher normally starts at start_at; backup start after 45s
        if not started and not state.get("finalized"):
            if pids:
                started = True
                grace_until = time.time() + 180.0
                _log(log_path, f"live_campaign detected pids={pids}")
            elif now >= start_ts + 45 and restarts < 10:
                _log(log_path, "live_campaign not running at start+45s -> backup start")
                notify("LIVE watchdog: лаунчер не стартовал, запускаю live-кампанию сам")
                if _start_campaign(args.until, args.start_at, args.budget, log_path):
                    restarts += 1
                    grace_until = time.time() + 180.0
                time.sleep(15)
                continue
        if now >= until_ts:
            # wait for campaign to self-finalize (it exits at until); nudge if dead and not finalized
            if state.get("finalized"):
                _log(log_path, "campaign finalized; watchdog done")
                return 0
            if not pids and not state.get("halted") and now >= until_ts + 20:
                _log(log_path, "campaign not finalized after until; starting to finalize")
                _start_campaign(args.until, args.start_at, args.budget, log_path)
                time.sleep(20)
                continue
            if not pids and state.get("halted") and now >= until_ts + 30:
                _log(log_path, "halted campaign not finalized; starting once to finalize")
                _start_campaign(args.until, args.start_at, args.budget, log_path)
                time.sleep(20)
                continue
            if now >= until_ts + 180:
                _log(log_path, "ERROR: campaign not finalized 3 min after until")
                notify("LIVE watchdog: кампания не финализировалась к 10:03 — проверь вручную")
                return 1
            time.sleep(10)
            continue
        # active window
        if state.get("finalized"):
            _log(log_path, "campaign finalized early; watchdog done")
            return 0
        if state.get("halted"):
            if pids and restarts < 5:
                _log(log_path, f"halted but process alive {pids}; waiting for finalize")
                time.sleep(10)
                continue
            _log(log_path, f"campaign halted: {state.get('halt_reason')}; watchdog stops (assistant handles)")
            return 2
        if not pids:
            if restarts >= 10:
                _log(log_path, "too many restarts (likely network outage); cooling down 120s, then retrying")
                time.sleep(120)
                restarts = 0
                continue
            _log(log_path, "campaign process missing -> restart")
            notify("LIVE watchdog: процесс кампании пропал, перезапускаю")
            if _start_campaign(args.until, args.start_at, args.budget, log_path):
                restarts += 1
                grace_until = time.time() + 180.0
            time.sleep(20)
            continue
        last_cycle = float(state.get("last_cycle_ts") or 0)
        if state and last_cycle and now - last_cycle > 300 and now > grace_until:
            _log(log_path, f"campaign stalled {now - last_cycle:.0f}s -> kill+restart")
            notify("LIVE watchdog: кампания зависла >5 мин, перезапускаю")
            for pid in pids:
                _kill(pid, log_path)
            if restarts < 10 and _start_campaign(args.until, args.start_at, args.budget, log_path):
                restarts += 1
                grace_until = time.time() + 180.0
            else:
                restarts += 1
            time.sleep(20)
            continue
        exp = _exposure(state)
        if exp > budget + Decimal("0.5"):
            _log(log_path, f"ERROR: exposure {exp} > budget {budget}; stopping")
            notify(f"LIVE watchdog STOP: экспозиция {exp} > бюджета {budget}!")
            for pid in pids:
                _kill(pid, log_path)
            return 3
        hour = time.localtime(now).tm_hour
        if now >= start_ts + 600 and hour in (2, 4, 6, 8) and hour not in heartbeats and time.localtime(now).tm_min < 2:
            heartbeats.add(hour)
            offers = list((state.get("offers") or {}).values())
            positions = list((state.get("positions") or {}).values())
            active = sum(1 for o in offers if o.get("status") == "active")
            sold = [p for p in positions if p.get("status") == "sold"]
            pnl = sum((Decimal(str(p.get("pnl") or 0)) for p in sold), Decimal("0"))
            notify(f"LIVE heartbeat {time.strftime('%H:%M')}: офферов активно {active}, "
                   f"принято {sum(1 for o in offers if o.get('status') == 'accepted')}, "
                   f"продано {len(sold)} (PnL {pnl:+.2f} GRAM), экспозиция {exp}/{budget} GRAM")
        time.sleep(20)


def run_observe(args) -> int:
    """Exits on a condition that needs the assistant: halt, final, stall, budget break, start fail."""
    until_ts = parse_local_dt(args.until)
    start_ts = parse_local_dt(args.start_at)
    budget = Decimal(str(args.budget))
    print(f"observer started {time.strftime('%H:%M:%S')} start={args.start_at} until={args.until}", flush=True)
    last_note = ""
    while True:
        now = time.time()
        state = _load_state(STATE_FILE)
        if now >= until_ts + 60:
            if state.get("finalized"):
                print(f"OBSERVER: campaign finalized at {time.strftime('%H:%M:%S')}", flush=True)
                return 0
            if now >= until_ts + 240:
                print("OBSERVER: campaign not finalized 4 min after until", flush=True)
                return 4
        if now < start_ts:
            if now > start_ts - 5:
                pass
            time.sleep(10)
            continue
        # after start, wait for the launcher/campaign to create state
        if not state:
            if now < start_ts + 120:
                time.sleep(10)
                continue
            print(f"OBSERVER: no live_campaign state by {time.strftime('%H:%M:%S')} (start+2min)", flush=True)
            return 5
        if state.get("halted"):
            print(f"OBSERVER: campaign HALTED: {state.get('halt_reason')}", flush=True)
            return 2
        if state.get("finalized"):
            print(f"OBSERVER: campaign finalized at {time.strftime('%H:%M:%S')}", flush=True)
            return 0
        if now < until_ts:
            exp = _exposure(state)
            if exp > budget + Decimal("0.5"):
                print(f"OBSERVER: exposure {exp} > budget {budget}", flush=True)
                return 3
            last_cycle = float(state.get("last_cycle_ts") or 0)
            if last_cycle and now - last_cycle > 300 and now > start_ts + 180:
                print(f"OBSERVER: state stale {now - last_cycle:.0f}s at {time.strftime('%H:%M:%S')}", flush=True)
                return 3
            note = (f"{time.strftime('%H:%M:%S')} obs: offers "
                    f"{sum(1 for o in (state.get('offers') or {}).values() if o.get('status') == 'active')} active, "
                    f"positions {sum(1 for p in (state.get('positions') or {}).values() if p.get('status') not in ('sold', 'closed_unconfirmed'))}, "
                    f"exp {exp}, halted={state.get('halted')}")
            if note[:5] != last_note[:5]:
                print(note, flush=True)
                last_note = note
        time.sleep(15)


def run_wake(args) -> int:
    """Sleeps until --wake-at, prints a compact status and exits (used as an in-session reminder)."""
    wake_ts = parse_local_dt(args.wake_at)
    while time.time() < wake_ts:
        time.sleep(min(30.0, max(0.5, wake_ts - time.time())))
    state = _load_state(STATE_FILE)
    pids = _campaign_pids()
    offers = list((state.get("offers") or {}).values())
    positions = list((state.get("positions") or {}).values())
    active = [o for o in offers if o.get("status") == "active"]
    print(f"WAKE {time.strftime('%Y-%m-%d %H:%M:%S')} pids={pids} mode={state.get('mode')} "
          f"halted={state.get('halted')} finalized={state.get('finalized')} "
          f"offers={len(offers)} active={len(active)} positions={len(positions)} "
          f"exposure={_exposure(state)}", flush=True)
    for o in active:
        print(f"  OFFER {o.get('type')} {o.get('collection')} {o.get('model')}/{o.get('backdrop')} "
              f"bid={o.get('bid')} target={o.get('target')} id={o.get('offer_id')}", flush=True)
    for p in positions:
        print(f"  POS {p.get('collection')} #{p.get('number')} cost={p.get('cost')} "
              f"listed={p.get('listed_price')} status={p.get('status')} pnl={p.get('pnl')}", flush=True)
    if state.get("halt_reason"):
        print("  HALT:", state.get("halt_reason"), flush=True)
    return 0 if state else 6


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.live_watchdog")
    ap.add_argument("--mode", choices=("control", "observe", "wake"), default="observe")
    ap.add_argument("--start-at", default="2027-01-02T01:54:00")
    ap.add_argument("--until", default="2027-01-02T10:00:00")
    ap.add_argument("--wake-at", default="2027-01-02T01:54:40")
    ap.add_argument("--budget", type=float, default=17.0)
    ap.add_argument("--no-notify", action="store_true")
    args = ap.parse_args(argv)
    if args.mode == "control":
        return run_control(args)
    if args.mode == "wake":
        return run_wake(args)
    return run_observe(args)


if __name__ == "__main__":
    raise SystemExit(main())
