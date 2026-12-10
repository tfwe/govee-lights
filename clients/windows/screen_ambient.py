#!/usr/bin/env python3
"""Desktop screen -> Govee ambient sync (Windows interactive desktop session).

Posts chroma-weighted dominant monitor colours directly to the Pi govee-lights
service (:8900/colour?on=keep&label=screen) with zero Home Assistant dependency.
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )


def monitors() -> list[tuple[int, int, int, int]]:
    """Physical monitors as (x, y, w, h) in virtual-desktop pixels, left to right."""
    if sys.platform != "win32":
        raise RuntimeError("screen_ambient capture requires Windows")
    found: list[tuple[int, int, int, int]] = []

    def cb(_hmon: Any, _hdc: Any, lprect: Any, _data: Any) -> bool:
        r = lprect.contents
        found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    fn = MONITORENUMPROC(cb)
    if not user32.EnumDisplayMonitors(None, None, fn, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return sorted(found)


class Capturer:
    """One screen DC + reusable bitmaps, avoiding per-frame allocation churn."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Capturer requires Windows")
        self.hdc = user32.GetDC(None)
        if not self.hdc:
            raise ctypes.WinError(ctypes.get_last_error())
        self._cache: dict[tuple[int, int], Any] = {}

    def measure(
        self,
        rect: tuple[int, int, int, int],
        step: int,
        mode: str,
        grid: tuple[int, int] = (96, 80),
    ) -> tuple[tuple[int, int, int], int, tuple[int, int, int]]:
        x, y, w, h = rect
        key = (w, h)
        if key not in self._cache:
            memdc = gdi32.CreateCompatibleDC(self.hdc)
            bmp = gdi32.CreateCompatibleBitmap(self.hdc, w, h)
            gdi32.SelectObject(memdc, bmp)
            bi = BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bi.bmiHeader.biWidth = w
            bi.bmiHeader.biHeight = -h
            bi.bmiHeader.biPlanes = 1
            bi.bmiHeader.biBitCount = 32
            bi.bmiHeader.biCompression = 0
            buf = ctypes.create_string_buffer(w * h * 4)
            self._cache[key] = (memdc, bmp, bi, buf)
        memdc, bmp, bi, buf = self._cache[key]

        if not gdi32.BitBlt(memdc, 0, 0, w, h, self.hdc, x, y, SRCCOPY):
            raise ctypes.WinError(ctypes.get_last_error())
        if not gdi32.GetDIBits(memdc, bmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS):
            raise ctypes.WinError(ctypes.get_last_error())

        mv = memoryview(buf).cast("B")
        stride = step * 4
        bl = mv[0::stride]
        gl = mv[1::stride]
        rl = mv[2::stride]
        n = len(bl)
        mean = (sum(rl.tobytes()) // n, sum(gl.tobytes()) // n, sum(bl.tobytes()) // n)
        if mode == "mean":
            return mean, n, mean

        ry = max(1, h // grid[0])
        rx = max(1, w // grid[1])
        rowbytes = w * 4
        step_bytes = rx * 4
        rs, gs, bs = bytearray(), bytearray(), bytearray()
        for yy in range(0, h, ry):
            base = yy * rowbytes
            rs.extend(mv[base + 2 : base + rowbytes : step_bytes].tobytes())
            gs.extend(mv[base + 1 : base + rowbytes : step_bytes].tobytes())
            bs.extend(mv[base : base + rowbytes : step_bytes].tobytes())

        dom = weighted_mean(rs, gs, bs) or mean
        return dom, len(rs), mean

    def close(self) -> None:
        for memdc, bmp, _bi, _buf in self._cache.values():
            gdi32.DeleteDC(memdc)
            gdi32.DeleteObject(bmp)
        self._cache.clear()
        if self.hdc:
            user32.ReleaseDC(None, self.hdc)
            self.hdc = None


def weighted_mean(
    rs: bytes | bytearray,
    gs: bytes | bytearray,
    bs: bytes | bytearray,
) -> tuple[int, int, int] | None:
    """Chroma-and-brightness weighted mean of three aligned RGB lanes."""
    sr = sg = sb = sw = 0.0
    for r, g, b in zip(rs, gs, bs):
        v = r if r > g else g
        if b > v:
            v = b
        lo = r if r < g else g
        if b < lo:
            lo = b
        chroma = (v - lo) / 255.0
        weight = 1.0 + 6.0 * chroma * chroma * (v / 255.0)
        sr += weight * r
        sg += weight * g
        sb += weight * b
        sw += weight
    if sw <= 0:
        return None
    return (int(sr / sw), int(sg / sw), int(sb / sw))


def post(
    base: str,
    side: str,
    rgb: tuple[int, int, int],
    timeout: float,
    label: str = "screen",
    bright: int | None = None,
) -> str:
    """POST straight to the Pi govee-lights HTTP API with on=keep."""
    r, g, b = rgb
    url = f"{base.rstrip('/')}/colour?r={r}&g={g}&b={b}&on=keep&side={side}&label={label}"
    if bright:
        url += f"&bright={bright}"
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8").strip()


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    return v[min(len(v) - 1, int(len(v) * p))]


def main() -> int:
    ap = argparse.ArgumentParser(description="Windows desktop ambient sync for govee-lights")
    ap.add_argument(
        "--base",
        default=os.environ.get("GOVEE_URL", ""),
        help="Pi govee-lights base URL (or set $GOVEE_URL, e.g. http://<tailscale-ip>:8900)",
    )
    ap.add_argument(
        "--direct-service", action="store_true", default=True, help="Direct :8900 mode"
    )
    ap.add_argument("--interval", type=float, default=0.10)
    ap.add_argument("--threshold", type=int, default=4)
    ap.add_argument("--refresh", type=float, default=2.0)
    ap.add_argument("--step", type=int, default=8)
    ap.add_argument("--mode", choices=("dominant", "mean"), default="dominant")
    ap.add_argument("--brightness", type=int, default=100)
    ap.add_argument("--timeout", type=float, default=0.7)
    ap.add_argument("--gain", type=float, default=1.0)
    ap.add_argument("--swap", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--bench", type=float, default=0.0)
    ap.add_argument("--status-every", type=float, default=15.0)
    args = ap.parse_args()

    if not args.dry_run and not args.base:
        print("ERROR: --base or $GOVEE_URL is required (unless --dry-run)", file=sys.stderr)
        return 2
    if not 0 <= args.brightness <= 100:
        print("--brightness must be 0-100", file=sys.stderr)
        return 2

    caps = Capturer()
    mons = monitors()
    if not mons:
        print("no monitors found", file=sys.stderr)
        return 1
    order = mons if len(mons) <= 2 else [mons[0], mons[-1]]
    sides = ["left", "right"] if not args.swap else ["right", "left"]
    if len(order) == 1:
        order = [order[0], order[0]]

    sent: dict[str, tuple[int, int, int] | None] = {s: None for s in sides}
    last_post = {s: 0.0 for s in sides}
    next_try = {s: 0.0 for s in sides}
    posts = fails = 0
    cap_ms: list[float] = []
    post_ms: list[float] = []
    t_status = 0.0
    ticks = 0
    t_begin = time.monotonic()
    deadline = t_begin + args.bench if args.bench else None

    try:
        while True:
            t0 = time.monotonic()
            frame_data = []
            c0 = time.monotonic()
            for i, rect in enumerate(order):
                rgb, n, mean = caps.measure(rect, max(1, args.step), args.mode)
                if args.gain != 1.0:
                    rgb = (
                        min(255, int(rgb[0] * args.gain)),
                        min(255, int(rgb[1] * args.gain)),
                        min(255, int(rgb[2] * args.gain)),
                    )
                frame_data.append((sides[i], rgb, n, mean))
            cap_ms.append((time.monotonic() - c0) * 1000)

            for side, rgb, n, mean in frame_data:
                prev, last = sent[side], last_post[side]
                moved = prev is None or max(abs(a - b) for a, b in zip(rgb, prev)) > args.threshold
                stale = (t0 - last) >= args.refresh
                if not ((moved and t0 >= next_try[side]) or stale):
                    continue
                delivered = True
                if args.dry_run:
                    print(f"[dry] {side}: rgb{rgb} ({n} samples) mean={mean}")
                else:
                    p0 = time.monotonic()
                    try:
                        post(args.base, side, rgb, args.timeout, bright=args.brightness or None)
                        posts += 1
                    except (
                        urllib.error.URLError,
                        OSError,
                        http.client.HTTPException,
                        UnicodeError,
                    ) as e:
                        fails += 1
                        delivered = False
                        print(f"  post {side} failed: {type(e).__name__}: {e}", flush=True)
                    post_ms.append((time.monotonic() - p0) * 1000)
                if delivered:
                    sent[side] = rgb
                    next_try[side] = 0.0
                else:
                    next_try[side] = time.monotonic() + 0.5
                last_post[side] = t0

            ticks += 1
            now = time.monotonic()
            if args.once or (deadline is not None and now >= deadline):
                break
            if (now - t_status) >= args.status_every:
                t_status = now
                desc = " ".join(f"{s}=rgb{rgb}" for s, rgb, _n, _m in frame_data)
                rate = ticks / max(0.001, now - t_begin)
                print(
                    f"[{time.strftime('%H:%M:%S')}] {desc} | {rate:.1f} fps | "
                    f"posts={posts} fails={fails}",
                    flush=True,
                )
            dt_sleep = args.interval - (time.monotonic() - t0)
            if dt_sleep > 0:
                time.sleep(dt_sleep)
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        caps.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
