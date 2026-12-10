"""CLI control client & astral schedule tick runner for govee-lights."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import urllib.parse
import urllib.request
from pathlib import Path

from .solar import evaluate_astral_due


def _default_base_url() -> str:
    explicit = os.environ.get("GOVEE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = os.environ.get("GOVEE_BIND_HOST", "127.0.0.1").strip()
    port = os.environ.get("GOVEE_PORT", "8900").strip()
    return f"http://{host}:{port}"


def _post(
    base_url: str, path: str, params: dict[str, str] | None = None, timeout: float = 10.0
) -> str:
    qs = f"?{urllib.parse.urlencode(params)}" if params else ""
    req = urllib.request.Request(f"{base_url.rstrip('/')}{path}{qs}", method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8").strip()


def _get(base_url: str, path: str, timeout: float = 10.0) -> str:
    with urllib.request.urlopen(f"{base_url.rstrip('/')}{path}", timeout=timeout) as resp:
        return resp.read().decode("utf-8").strip()


def run_astral_tick(base_url: str) -> int:
    lat_raw = os.environ.get("GOVEE_LATITUDE", "").strip()
    lon_raw = os.environ.get("GOVEE_LONGITUDE", "").strip()
    if not lat_raw or not lon_raw:
        print("astral-tick: GOVEE_LATITUDE/GOVEE_LONGITUDE not set; skipping")
        return 0

    lat, lon = float(lat_raw), float(lon_raw)
    state_dir = Path(os.environ.get("GOVEE_STATE_DIR", "/var/lib/govee-lights"))
    sr_off = int(os.environ.get("GOVEE_SUNRISE_OFFSET_MIN", "180"))
    ss_off = int(os.environ.get("GOVEE_SUNSET_OFFSET_MIN", "165"))
    now = dt.datetime.now().astimezone()

    due = evaluate_astral_due(
        now=now,
        latitude=lat,
        longitude=lon,
        state_file=state_dir / "astral-state.json",
        sunrise_offset_min=sr_off,
        sunset_offset_min=ss_off,
    )
    for event in due:
        if event == "sunrise":
            kelvin = os.environ.get("GOVEE_SUNRISE_KELVIN", "4000")
            bright = os.environ.get("GOVEE_SUNRISE_BRIGHTNESS", "85")
            _post(base_url, "/temp", {"k": kelvin})
            _post(base_url, "/brightness", {"value": bright})
            print(f"astral-tick: fired sunrise ({kelvin}K, {bright}%)")
        elif event == "sunset":
            raw_rgb = os.environ.get("GOVEE_SUNSET_RGB", "255,0,255")
            r, g, b = [x.strip() for x in raw_rgb.split(",")]
            bright = os.environ.get("GOVEE_SUNSET_BRIGHTNESS", "100")
            _post(
                base_url,
                "/colour",
                {"r": r, "g": g, "b": b, "bright": bright, "on": "on", "label": "schedule"},
            )
            print(f"astral-tick: fired sunset (rgb={r},{g},{b}, {bright}%)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Control a running govee-lights service")
    ap.add_argument("--base-url", default=_default_base_url())
    ap.add_argument("--side", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("on")
    sub.add_parser("off")
    sub.add_parser("state")
    sub.add_parser("reprobe")
    sub.add_parser("astral-tick")
    p_br = sub.add_parser("brightness")
    p_br.add_argument("value", type=int)
    p_tmp = sub.add_parser("temp")
    p_tmp.add_argument("kelvin", type=int)
    p_rgb = sub.add_parser("colour")
    p_rgb.add_argument("r", type=int)
    p_rgb.add_argument("g", type=int)
    p_rgb.add_argument("b", type=int)
    p_rgb.add_argument("--bright", type=int, default=None)
    p_sc = sub.add_parser("scene")
    p_sc.add_argument("name")

    args = ap.parse_args()
    extra = {"side": args.side} if args.side else {}

    if args.cmd == "astral-tick":
        return run_astral_tick(args.base_url)
    if args.cmd == "state":
        print(_get(args.base_url, "/state"))
    elif args.cmd == "reprobe":
        print(_post(args.base_url, "/reprobe"))
    elif args.cmd == "on":
        print(_post(args.base_url, "/on", extra))
    elif args.cmd == "off":
        print(_post(args.base_url, "/off", extra))
    elif args.cmd == "brightness":
        print(_post(args.base_url, "/brightness", {**extra, "value": str(args.value)}))
    elif args.cmd == "temp":
        print(_post(args.base_url, "/temp", {**extra, "k": str(args.kelvin)}))
    elif args.cmd == "colour":
        params = {**extra, "r": str(args.r), "g": str(args.g), "b": str(args.b)}
        if args.bright is not None:
            params["bright"] = str(args.bright)
        print(_post(args.base_url, "/colour", params))
    elif args.cmd == "scene":
        print(_post(args.base_url, "/scene", {"name": args.name}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
