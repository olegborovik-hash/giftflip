"""Equity curve PNG for Telegram (/chart, «📉 График»).

Minimal dark chart matching the dashboard: graphite background, blue line, green last point.
Requires Pillow (only for this feature); returns None when there is no data.
"""
from __future__ import annotations

from io import BytesIO


def _font(size: int):
    try:
        from PIL import ImageFont

        for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def equity_png(engine, width: int = 900, height: int = 300) -> bytes | None:
    try:
        from PIL import Image, ImageDraw
    except Exception:  # noqa: BLE001
        return None
    with engine._lock:
        row = engine._con.execute("SELECT MIN(capital) c FROM equity").fetchone()
        cap = row["c"] if row else None
        if cap is None:
            return None
        pts = [(float(r["ts"]), float(r["equity"])) for r in engine._con.execute(
            "SELECT ts, equity FROM equity WHERE capital=? ORDER BY ts", (cap,))]
    pts = pts[-600:]
    if len(pts) < 2:
        return None
    bg, grid, line_c, dot_c, text_c, muted = "#0b0c0f", "#1f242e", "#5b8def", "#3ddc97", "#e6e9ef", "#8b93a3"
    img = Image.new("RGB", (width, height), bg)
    d = ImageDraw.Draw(img)
    f_small, f_title = _font(12), _font(15)
    left, right, top, bottom = 52, 16, 34, 22
    eqs = [p[1] for p in pts]
    lo, hi = min(eqs), max(eqs)
    if hi - lo < 1e-9:
        hi = lo + 1.0
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    t0, t1 = pts[0][0], pts[-1][0]
    if t1 - t0 < 1e-9:
        t1 = t0 + 1.0

    def xy(t: float, e: float) -> tuple[float, float]:
        x = left + (t - t0) / (t1 - t0) * (width - left - right)
        y = top + (hi - e) / (hi - lo) * (height - top - bottom)
        return x, y

    # horizontal grid + y labels
    for i in range(4):
        val = lo + (hi - lo) * i / 3.0
        y = top + (hi - val) / (hi - lo) * (height - top - bottom)
        d.line([(left, y), (width - right, y)], fill=grid, width=1)
        label = f"{val:.1f}"
        d.text((6, y - 7), label, fill=muted, font=f_small)
    # line
    path = [xy(t, e) for t, e in pts]
    d.line(path, fill=line_c, width=3, joint="curve")
    # last point
    lx, ly = path[-1]
    d.ellipse([lx - 4, ly - 4, lx + 4, ly + 4], fill=dot_c)
    # header
    first_eq = pts[0][1]
    last_eq = pts[-1][1]
    ret = (last_eq / cap - 1) * 100 if cap else 0.0
    title = f"GiftFlip · портфель {cap:g} GRAM · {last_eq:.2f} GRAM ({ret:+.1f}%)"
    d.text((left, 9), title, fill=text_c, font=f_title)
    # time labels (start / end)
    t_s = __import__("time").strftime("%H:%M", __import__("time").localtime(t0))
    t_e = __import__("time").strftime("%H:%M", __import__("time").localtime(t1))
    d.text((left, height - 18), t_s, fill=muted, font=f_small)
    d.text((width - right - 34, height - 18), t_e, fill=muted, font=f_small)
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
