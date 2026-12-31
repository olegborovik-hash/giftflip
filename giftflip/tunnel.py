"""Keeps an SSH tunnel (serveo.net) to the local webapp alive and updates the
Telegram bot menu button ("Открыть GiftFlip") whenever the public URL changes.

Run:
  python -m giftflip.tunnel            # serveo (default), --port 8787

Why: free tunnels die periodically; the bot needs a self-healing web_app URL.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / ".secrets" / "giftflip_bot_token.txt"
CHATS_FILE = ROOT / "data" / "bot_chats.json"
KEY_FILE = ROOT / "data" / "webapp_key.txt"
URL_RE = re.compile(r"https://[A-Za-z0-9.\-]+\.(?:serveousercontent\.com|lhr\.life|pinggy\.link|trycloudflare\.com)")


def _with_key(url: str) -> str:
    """Append the webapp access key (?k=...) to the public URL so the mini-app API works through the tunnel."""
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if not key:
        return url
    return url + ("&" if "?" in url else "?") + "k=" + urllib.parse.quote(key)


def _token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


def _tg(method: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{_token()}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def set_menu_button(url: str) -> None:
    mb = {"type": "web_app", "text": "Открыть GiftFlip", "web_app": {"url": url}}
    chats: list[int] = []
    try:
        chats = list(json.loads(CHATS_FILE.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        pass
    for cid in chats:
        try:
            _tg("setChatMenuButton", {"chat_id": cid, "menu_button": mb})
        except Exception as exc:  # noqa: BLE001
            print("setChatMenuButton chat failed:", exc, flush=True)
    try:
        _tg("setChatMenuButton", {"menu_button": mb})
    except Exception as exc:  # noqa: BLE001
        print("setChatMenuButton default failed:", exc, flush=True)
    print("menu button ->", url, flush=True)


def ssh_cmd(port: int) -> list[str]:
    return [
        "ssh", "-T", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=NUL",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o", "ExitOnForwardFailure=yes",
        "-R", f"80:127.0.0.1:{port}", "serveo.net",
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="giftflip.tunnel")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--retry-delay", type=float, default=4.0)
    args = ap.parse_args(argv)

    current: str | None = None
    print("tunnel watchdog started for 127.0.0.1:%d" % args.port, flush=True)
    while True:
        try:
            p = subprocess.Popen(ssh_cmd(args.port), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            print("ssh spawn failed:", exc, flush=True)
            time.sleep(args.retry_delay)
            continue
        assert p.stdout is not None
        for line in iter(p.stdout.readline, ""):
            m = URL_RE.search(line)
            if m and m.group(0) != current:
                current = m.group(0)
                try:
                    set_menu_button(_with_key(current))
                except Exception as exc:  # noqa: BLE001
                    print("button update failed:", exc, flush=True)
        p.wait()
        print("tunnel closed, restarting in %.0fs" % args.retry_delay, flush=True)
        time.sleep(args.retry_delay)


if __name__ == "__main__":
    raise SystemExit(main())
