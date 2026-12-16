"""Govee light service — single owner of all bulbs, HTTP API, and web panel."""

from __future__ import annotations

import asyncio
import colorsys
import http.server
import importlib.resources
import json
import math
import os
import queue
import random
import signal
import socketserver
import threading
import time
import traceback
import urllib.parse
from collections.abc import Callable
from typing import Any

from bleak import BleakClient, BleakScanner

from . import lan
from .config import ServiceConfig, load_service_config
from .govee import (
    NOTIFY_CHAR,
    WRITE_CHAR,
    f_brightness,
    f_cct,
    f_keepalive,
    f_power,
    f_rgb,
)
from .shortcuts import build_shortcuts_zip_bytes

HZ = 10
PUSH_HZ_BLE = 10.0
PUSH_HZ_LAN = 30.0
REPEAT_AFTER = 8.0
CANDLE = (255, 147, 41)
WARM_RGB = (255, 170, 110)

ANIMATED = {"candle", "fire", "breathe", "rainbow", "chase"}
PRESET_WARM = {"on": True, "brightness": 60, "temp": 2700}
PRESET_OFF = {"on": False}
PRESET_DAYLIGHT = {"on": True, "brightness": 100, "temp": 6500}
PRESETS = {"warm": PRESET_WARM, "off": PRESET_OFF, "daylight": PRESET_DAYLIGHT}


def hsv(h: float, s: float = 1.0, v: float = 1.0) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return int(r * 255), int(g * 255), int(b * 255)


class Flicker:
    """Mean-reverting random walk with gusts; dips travel redder, like a flame."""

    def __init__(self, seed: int) -> None:
        self.v = 0.94
        self.rng = random.Random(seed)

    def step(self) -> tuple[int, int, int]:
        self.v += (0.94 - self.v) * 0.22 + self.rng.gauss(0, 0.040)
        if self.rng.random() < 0.045:
            self.v -= self.rng.uniform(0.18, 0.42)
        self.v = max(0.45, min(1.0, self.v))
        f = self.v
        return (int(CANDLE[0] * f), int(CANDLE[1] * f**1.15), int(CANDLE[2] * f**1.35))


class Fire:
    """Bigger swing, faster dynamics, gutters down to deep ember red."""

    def __init__(self, seed: int, mean: float = 0.86) -> None:
        self.v = mean
        self.mean = mean
        self.rng = random.Random(seed)

    def step(self) -> tuple[int, int, int]:
        self.v += (self.mean - self.v) * 0.34 + self.rng.gauss(0, 0.075)
        if self.rng.random() < 0.10:
            self.v -= self.rng.uniform(0.28, 0.62)
        if self.rng.random() < 0.03:
            self.v += self.rng.uniform(0.20, 0.45)
        self.v = max(0.22, min(1.15, self.v))
        f = self.v
        return (
            min(255, int(255 * f)),
            min(255, int(205 * f**1.4)),
            min(255, int(85 * f**2.6)),
        )


class Controller(threading.Thread):
    """Owns the bulbs. Commands in via queue, state out via locked snapshot."""

    def __init__(
        self,
        devices: dict[str, dict[str, str]],
        on_fatal: Callable[[BaseException], None] | None = None,
    ) -> None:
        super().__init__(daemon=True)
        self.devices = devices
        self._on_fatal = on_fatal
        self.fatal_error: BaseException | None = None
        self.q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.lock = threading.Lock()
        self.state: dict[str, dict[str, Any]] = {
            k: {
                "on": False,
                "brightness": None,
                "rgb": None,
                "temp": None,
                "mode": None,
                "transport": "?",
                "source": "unknown",
            }
            for k in self.devices
        }
        self.label = "static"
        self.anim: str | None = None
        self.scene_t = 0.0
        self.clients: dict[str, Any] = {}
        self.lan_ok = {k: False for k in self.devices}
        self.flick: dict[str, Flicker | Fire] = {}
        self.link = {k: False for k in self.devices}
        self.desired: dict[str, dict[str, Any]] = {k: {} for k in self.devices}
        self.acks = {k: 0 for k in self.devices}
        self.last_ack: dict[str, str | None] = {k: None for k in self.devices}
        self.last_write = {k: 0.0 for k in self.devices}
        self.next_try = {k: 0.0 for k in self.devices}
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = threading.Event()

    @staticmethod
    def mode_of(want: dict[str, Any]) -> str | None:
        if want.get("rgb") is not None:
            return "rgb"
        if want.get("temp") is not None:
            return "temp"
        return None

    def submit(self, cmd: dict[str, Any]) -> None:
        self.q.put(cmd)

    def stop(self) -> None:
        self._stop_event.set()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            for k in self.devices:
                want = self.desired[k]
                s = self.state[k]
                s["mode"] = self.mode_of(want)
                s["rgb"] = (
                    dict(zip("rgb", want["rgb"])) if want.get("rgb") is not None else None
                )
                s["temp"] = want.get("temp")
                s["link"] = self.link[k]
                s["acks"] = self.acks[k]
            return {
                "scene": self.label,
                "worker_alive": self.is_alive(),
                "devices": json.loads(json.dumps(self.state)),
            }

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        try:
            loop.run_until_complete(self._main())
        except Exception as exc:
            self.fatal_error = exc
            traceback.print_exc()
            if not self._stop_event.is_set() and self._on_fatal is not None:
                self._on_fatal(exc)
        finally:
            try:
                loop.run_until_complete(self._shutdown_clients())
            finally:
                loop.close()
                self.loop = None

    def reprobe(self) -> Any:
        if self.loop is None or self.loop.is_closed():
            return None
        return asyncio.run_coroutine_threadsafe(self._probe_lan(), self.loop)

    async def _shutdown_clients(self) -> None:
        for key, c in list(self.clients.items()):
            if c is not None:
                await self._drop_client(c)
            self.clients.pop(key, None)
            self.link[key] = False

    async def _main(self) -> None:
        await self._probe_lan()
        await self._connect_ble()
        keep = asyncio.create_task(self._keepalive())
        sup = asyncio.create_task(self._supervise())
        tick = 1.0 / HZ
        try:
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                await self._drain_commands()
                if self.anim:
                    await self._render_scene()
                await asyncio.sleep(max(0.0, tick - (time.monotonic() - t0)))
        finally:
            keep.cancel()
            sup.cancel()

    async def _probe_lan(self) -> None:
        loop = asyncio.get_event_loop()
        for key, d in self.devices.items():
            was_lan = self.lan_ok.get(key, False)
            ip = d.get("ip", "")
            st = (
                await loop.run_in_executor(None, lambda addr=ip: self._lan_status(addr))
                if ip
                else None
            )
            self.lan_ok[key] = st is not None
            with self.lock:
                self.state[key]["transport"] = "lan" if self.lan_ok[key] else "ble"
                if st:
                    self._absorb(key, st)
                else:
                    self.state[key]["source"] = "assumed"
            if self.lan_ok[key] and not was_lan and self.clients.get(key):
                await self._drop_client(self.clients[key])
                self.clients.pop(key, None)
                self.link[key] = False
                print(f"  [{key}] LAN available -> closed BLE link", flush=True)
                await self._reapply(key)
        print(
            "  transports: "
            + ", ".join(f"{k}={'lan' if v else 'ble'}" for k, v in self.lan_ok.items()),
            flush=True,
        )

    @staticmethod
    def _lan_status(ip: str) -> dict[str, Any] | None:
        try:
            return lan.status(ip)
        except Exception:
            return None

    def _absorb(self, key: str, st: dict[str, Any]) -> None:
        s = self.state[key]
        s["on"] = st.get("on")
        s["brightness"] = st.get("brightness")
        s["source"] = "measured"
        color, temp = st.get("color"), st.get("colorTemInKelvin")
        rgb = None
        if color:
            if isinstance(color, dict):
                rgb = (
                    int(color.get("r", 0)),
                    int(color.get("g", 0)),
                    int(color.get("b", 0)),
                )
            else:
                rgb = tuple(int(v) for v in color)
            if not any(rgb):
                rgb = None
        want = self.desired[key]
        if rgb is not None:
            want["rgb"], want["temp"] = rgb, None
        elif temp:
            want["temp"], want["rgb"] = int(temp), None

    async def _connect_ble(self) -> None:
        for key, d in self.devices.items():
            if self.lan_ok[key] or not d.get("ble"):
                continue
            try:
                dev = await BleakScanner.find_device_by_address(d["ble"], timeout=25.0)
                if dev is None:
                    print(f"  [{key}] BLE device not found", flush=True)
                    continue
                await self._attach(key, dev)
            except Exception as e:
                print(
                    f"  [{key}] initial BLE connect failed (supervisor will retry): "
                    f"{type(e).__name__}: {e}",
                    flush=True,
                )

    async def _keepalive(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(4)
            for c in list(self.clients.values()):
                if c and c.is_connected:
                    try:
                        await c.write_gatt_char(WRITE_CHAR, f_keepalive(), response=False)
                    except Exception:
                        pass

    async def _attach(self, key: str, dev: Any) -> None:
        c = BleakClient(dev, timeout=25.0)
        try:
            await c.connect()
        except BaseException:
            await self._drop_client(c)
            raise

        if os.environ.get("GOVEE_BLE_NOTIFY", "").strip() == "1":
            def cb(_sender: Any, data: bytearray) -> None:
                self.acks[key] += 1
                self.last_ack[key] = bytes(data).hex()

            try:
                await c.start_notify(NOTIFY_CHAR, cb)
            except Exception as e:
                print(f"  [{key}] notify subscribe failed: {type(e).__name__}: {e}", flush=True)
        self.clients[key] = c
        if not self.link[key]:
            self.link[key] = True
            print(f"  [{key}] BLE link up", flush=True)

    @staticmethod
    async def _drop_client(c: Any) -> None:
        """Release a client's D-Bus socket even when its bus is already dead."""
        try:
            await asyncio.wait_for(c.disconnect(), timeout=5)
        except Exception:
            pass
        bus = getattr(getattr(c, "_backend", None), "_bus", None)
        if bus is not None:
            try:
                bus.disconnect()
            except Exception:
                pass

    async def _supervise(self) -> None:
        fails = {k: 0 for k in self.devices}
        while not self._stop_event.is_set():
            await asyncio.sleep(5)
            for key, d in self.devices.items():
                if self.lan_ok[key] or not d.get("ble"):
                    continue
                c = self.clients.get(key)
                if c is not None and c.is_connected:
                    if self.link[key]:
                        fails[key] = 0
                        continue
                    print(
                        f"  [{key}] BLE client stale (claimed up, link down); reconnecting",
                        flush=True,
                    )
                    self.clients[key] = None
                    await self._drop_client(c)
                    self.link[key] = False
                if self.link[key]:
                    self.link[key] = False
                    print(f"  [{key}] BLE link lost", flush=True)
                if time.monotonic() < self.next_try[key]:
                    continue
                try:
                    dev = await BleakScanner.find_device_by_address(d["ble"], timeout=15.0)
                    if dev is None:
                        raise LookupError("not advertising")
                    await self._attach(key, dev)
                    fails[key] = 0
                    print(f"  [{key}] BLE reconnected; re-applying state", flush=True)
                    await self._reapply(key)
                except Exception as e:
                    fails[key] += 1
                    delay = min(60.0, 5.0 * 2 ** min(fails[key] - 1, 4))
                    self.next_try[key] = time.monotonic() + delay
                    print(
                        f"  [{key}] BLE reconnect failed: {type(e).__name__} "
                        f"(attempt {fails[key]}, next in {delay:.0f}s)",
                        flush=True,
                    )

    async def _reapply(self, key: str) -> None:
        fields = self.desired[key]
        if not fields:
            return
        await self._push(key, force=True, **fields)

    async def _write(self, key: str, packet: bytes) -> bool:
        c = self.clients.get(key)
        if not c or not c.is_connected:
            if self.link[key]:
                print(f"  [{key}] BLE link DOWN (write attempted)", flush=True)
            self.link[key] = False
            return False
        try:
            await c.write_gatt_char(WRITE_CHAR, packet, response=False)
            self.link[key] = True
            return True
        except Exception as e:
            if self.link[key]:
                print(
                    f"  [{key}] BLE write failed -> link DOWN: {type(e).__name__}: {e}",
                    flush=True,
                )
            self.link[key] = False
            return False

    async def _drain_commands(self) -> None:
        pending: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
        order: list[tuple[Any, Any, Any]] = []
        while True:
            try:
                cmd = self.q.get_nowait()
            except queue.Empty:
                break
            key = (cmd.get("kind"), cmd.get("target"), cmd.get("label") or cmd.get("name"))
            if key not in pending:
                order.append(key)
            pending[key] = cmd
        for key in order:
            cmd = pending[key]
            kind = cmd.get("kind")
            if kind == "scene":
                name = cmd["name"]
                if name in PRESETS:
                    self.anim = None
                    self.label = name
                    await self._apply_preset(name)
                elif name in ANIMATED:
                    self.anim = name
                    self.label = name
                    self.scene_t = 0.0
                    self.flick.clear()
                else:
                    print(f"  unknown scene {name!r}", flush=True)
            elif kind == "set":
                self.anim = None
                self.label = cmd.get("label", "static")
                await self._apply_set(cmd["fields"], target=cmd.get("target"))

    async def _apply_preset(self, name: str) -> None:
        await self._apply_set(dict(PRESETS[name]))

    async def _apply_set(self, fields: dict[str, Any], target: str | None = None) -> None:
        keys = [target] if target in self.devices else list(self.devices)
        await asyncio.gather(
            *[
                self._push(
                    key,
                    on=fields.get("on"),
                    brightness=fields.get("brightness"),
                    rgb=fields.get("rgb"),
                    temp=fields.get("temp"),
                )
                for key in keys
            ]
        )

    async def _push(
        self,
        key: str,
        on: bool | None = None,
        brightness: int | None = None,
        rgb: tuple[int, int, int] | None = None,
        temp: int | None = None,
        force: bool = False,
    ) -> None:
        if not force:
            want = self.desired[key]
            if on is not None and want.get("on") == bool(on):
                on = None
            if brightness is not None and want.get("brightness") == int(brightness):
                brightness = None
            if rgb is not None and want.get("rgb") == (int(rgb[0]), int(rgb[1]), int(rgb[2])):
                if time.monotonic() - self.last_write[key] < REPEAT_AFTER:
                    rgb = None
            if temp is not None and want.get("temp") == int(temp):
                temp = None
        if on is None and brightness is None and rgb is None and temp is None:
            return
        gap = 1.0 / (PUSH_HZ_LAN if self.lan_ok[key] else PUSH_HZ_BLE)
        wait = gap - (time.monotonic() - self.last_write[key])
        if wait > 0:
            await asyncio.sleep(wait)
        self.last_write[key] = time.monotonic()
        ip = self.devices[key].get("ip", "")
        print(
            f"  -> {key} transport={'lan' if self.lan_ok[key] else 'ble'} "
            f"on={on} bright={brightness} rgb={rgb} temp={temp}",
            flush=True,
        )
        written: set[str] = set()
        if self.lan_ok[key] and not self.clients.get(key) and ip:
            loop = asyncio.get_event_loop()
            if on is not None:
                fn = lan.on if on else lan.off
                await loop.run_in_executor(None, lambda f=fn, addr=ip: f(addr))
                written.add("on")
            if brightness is not None:
                br_val = int(brightness)
                await loop.run_in_executor(
                    None, lambda addr=ip, v=br_val: lan.brightness(addr, v)
                )
                written.add("brightness")
            if rgb is not None:
                rgb_val = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
                await loop.run_in_executor(
                    None, lambda addr=ip, c=rgb_val: lan.colour(addr, *c)
                )
                written.add("rgb")
            if temp is not None and rgb is None:
                t_val = int(temp)
                await loop.run_in_executor(
                    None, lambda addr=ip, v=t_val: lan.colour_temp(addr, v)
                )
                written.add("temp")
        else:
            ble_ops: list[tuple[str, bytes]] = []
            if on is not None:
                ble_ops.append(("on", f_power(bool(on))))
            if brightness is not None:
                ble_ops.append(("brightness", f_brightness(int(brightness))))
            if rgb is not None:
                ble_ops.append(("rgb", f_rgb(*rgb)))
            elif temp is not None:
                ble_ops.append(("temp", f_cct(int(temp))))
            for idx, (field_name, pkt) in enumerate(ble_ops):
                if idx > 0:
                    await asyncio.sleep(0.03)
                if await self._write(key, pkt):
                    written.add(field_name)
        with self.lock:
            want = self.desired[key]
            if "on" in written:
                want["on"] = bool(on)
            if "brightness" in written:
                want["brightness"] = int(brightness)
            if "rgb" in written:
                want["rgb"] = (int(rgb[0]), int(rgb[1]), int(rgb[2]))
                want["temp"] = None
            elif "temp" in written:
                want["temp"] = int(temp)
                want["rgb"] = None
            s = self.state[key]
            s["link"] = self.link[key]
            s["acks"] = self.acks[key]
            if "on" in written:
                s["on"] = bool(on)
            if "brightness" in written:
                s["brightness"] = int(brightness)
            s["source"] = "measured" if s["transport"] == "lan" else "assumed"

    async def _render_scene(self) -> None:
        t = self.scene_t
        self.scene_t += 1.0 / HZ
        for i, key in enumerate(sorted(self.devices)):
            rgb: tuple[int, int, int] | None = None
            on: bool | None = None
            br: int | None = None
            if self.anim == "candle":
                self.flick.setdefault(key, Flicker(i * 7919 + 13))
                rgb, br, on = self.flick[key].step(), 100, True
            elif self.anim == "fire":
                self.flick.setdefault(key, Fire(i * 7919 + 13))
                rgb, br, on = self.flick[key].step(), 100, True
            elif self.anim == "breathe":
                rgb, on = WARM_RGB, True
                br = int(4 + 96 * (0.5 - 0.5 * math.cos(2 * math.pi * (t / 4.0))))
            elif self.anim == "rainbow":
                rgb, br, on = hsv(t * 0.12 + 0.5 * i), 90, True
            elif self.anim == "chase":
                on = i == int(t * 4) % 2
                rgb, br = ((255, 60, 0) if on else (0, 0, 0)), 100
            await self._push(key, on=on, brightness=br, rgb=rgb)


PANEL = """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Lights</title><style>
:root{color-scheme:dark}
body{font:16px/1.5 system-ui,sans-serif;background:#111;color:#eee;
     margin:0;padding:18px;max-width:560px}
h1{font-size:19px;margin:0 0 4px}.sub{color:#888;font-size:13px;margin-bottom:16px}
.card{background:#1c1c1e;border-radius:12px;padding:14px;margin-bottom:14px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.pill{padding:9px 14px;border-radius:9px;background:#2c2c2e;border:1px solid #3a3a3c;
      color:#eee;font-size:14px;cursor:pointer}
.pill:active{background:#48484a}
.big{font-size:15px;padding:12px 16px}
.st{font-size:13px;color:#999;font-variant-numeric:tabular-nums}
input[type=range]{width:100%}
</style>
<h1>Lights</h1><div class=sub id=sub>loading&hellip;</div>
<div class=card><div class=row>
  <button class="pill big" onclick="s('/on')">All on</button>
  <button class="pill big" onclick="s('/off')">All off</button>
</div>
<div class=row><span class=st>Brightness</span><input type=range min=1 max=100 value=60
  oninput="d(this.value)" onchange="s('/brightness?value='+this.value)"></div>
</div>
<div class=card><div class=row><span class=st>Scenes</span></div><div class=row>
  <button class=pill onclick="s('/scene?name=fire')">Fire</button>
  <button class=pill onclick="s('/scene?name=candle')">Candlelight</button>
  <button class=pill onclick="s('/scene?name=warm')">Warm white</button>
  <button class=pill onclick="s('/scene?name=daylight')">Daylight</button>
  <button class=pill onclick="s('/scene?name=breathe')">Breathe</button>
  <button class=pill onclick="s('/scene?name=rainbow')">Rainbow</button>
  <button class=pill onclick="s('/scene?name=chase')">Chase</button>
</div></div>
<script>
function s(u){fetch(u,{method:'POST'}).then(r=>r.text()).then(load)}
let dt;function d(v){clearTimeout(dt);dt=setTimeout(load,300)}
function load(){fetch('/state').then(r=>r.json()).then(j=>{
  document.getElementById('sub').textContent='scene: '+j.scene+' \u00b7 '+Object.entries(j.devices)
    .map(([k,v])=>k+' '+(v.on?'on':'off')+(v.brightness?(' '+v.brightness+'%'):'')
      +(v.mode?(' /'+v.mode):'')+' ['+v.transport+'/'+v.source+']').join(' \u00b7 ');
})}
load();setInterval(load,5000);
</script>"""


def load_web_app_html() -> str:
    return (
        importlib.resources.files("govee_lights")
        .joinpath("web/index.html")
        .read_text(encoding="utf-8")
    )


def make_handler(
    ctrl: Controller, public_url: str | None = None
) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def _send(self, body: str | bytes, ctype: str = "text/plain", code: int = 200) -> None:
            b = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self) -> None:
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path in ("/", "/index.html"):
                return self._send(PANEL, "text/html; charset=utf-8")
            if u.path == "/state":
                return self._send(json.dumps(ctrl.snapshot()), "application/json")
            if u.path in ("/app", "/app/"):
                return self._send(load_web_app_html(), "text/html; charset=utf-8")
            if u.path == "/shortcuts.zip":
                if not public_url:
                    return self._send("GOVEE_PUBLIC_URL not configured", code=404)
                return self._send(build_shortcuts_zip_bytes(public_url), "application/zip")
            return self._act(u.path, q)

        def do_POST(self) -> None:
            u = urllib.parse.urlparse(self.path)
            return self._act(u.path, urllib.parse.parse_qs(u.query))

        @staticmethod
        def _target(q: dict[str, list[str]]) -> str | None:
            side = (q.get("side") or q.get("device") or [None])[0]
            if side is None:
                return None
            if side not in ctrl.devices:
                raise ValueError(
                    f"unknown device {side!r}; expected one of {list(ctrl.devices)}"
                )
            return side

        def _act(self, path: str, q: dict[str, list[str]]) -> None:
            if ctrl.fatal_error is not None or (
                ctrl.ident is not None and not ctrl.is_alive()
            ):
                return self._send("worker not running", code=503)
            try:
                tgt = self._target(q)
                print(f"  <- {self.command} {path} {q or ''}", flush=True)
                if path == "/on":
                    ctrl.submit(
                        {"kind": "set", "label": "on", "target": tgt, "fields": {"on": True}}
                    )
                elif path == "/off":
                    ctrl.submit(
                        {"kind": "set", "label": "off", "target": tgt, "fields": {"on": False}}
                    )
                elif path == "/brightness":
                    ctrl.submit(
                        {
                            "kind": "set",
                            "label": "static",
                            "target": tgt,
                            "fields": {"on": True, "brightness": int(q["value"][0])},
                        }
                    )
                elif path == "/colour":
                    rgb = tuple(int(q[k][0]) for k in ("r", "g", "b"))
                    if any(not 0 <= v <= 255 for v in rgb):
                        raise ValueError("r, g and b must each be 0-255")
                    power = q.get("on", ["on"])[0].strip().lower()
                    fields: dict[str, Any] = {"rgb": rgb}
                    if power == "keep":
                        pass
                    elif power in ("on", "1", "true", "yes"):
                        fields["on"] = True
                    elif power in ("off", "0", "false", "no"):
                        fields["on"] = False
                    else:
                        raise ValueError(f"on must be keep/on/off, not {power!r}")
                    if q.get("bright"):
                        bright = int(q["bright"][0])
                        if not 0 <= bright <= 100:
                            raise ValueError("bright must be 0-100")
                        fields["brightness"] = bright
                    ctrl.submit(
                        {
                            "kind": "set",
                            "label": q.get("label", ["colour"])[0],
                            "target": tgt,
                            "fields": fields,
                        }
                    )
                elif path == "/temp":
                    ctrl.submit(
                        {
                            "kind": "set",
                            "label": "white",
                            "target": tgt,
                            "fields": {"on": True, "temp": int(q["k"][0])},
                        }
                    )
                elif path == "/scene":
                    ctrl.submit({"kind": "scene", "name": q["name"][0]})
                elif path == "/reprobe":
                    fut = ctrl.reprobe()
                    if fut is None:
                        return self._send("worker not ready", code=503)
                    fut.result(timeout=20)
                    return self._send(
                        json.dumps(
                            {
                                "transports": {
                                    k: ("lan" if v else "ble") for k, v in ctrl.lan_ok.items()
                                }
                            }
                        ),
                        "application/json",
                    )
                else:
                    return self._send("not found", code=404)
                return self._send("ok")
            except (KeyError, ValueError) as e:
                return self._send(f"bad request: {e}", code=400)

    return Handler


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def run_server(cfg: ServiceConfig) -> int:
    fatal_exc: list[BaseException] = []
    srv_holder: list[Server] = []

    def _on_fatal(exc: BaseException) -> None:
        fatal_exc.append(exc)
        if srv_holder:
            threading.Thread(target=srv_holder[0].shutdown, daemon=True).start()

    ctrl = Controller(cfg.devices, on_fatal=_on_fatal)
    ctrl.start()
    time.sleep(1.0)
    srv = Server((cfg.bind_host, cfg.port), make_handler(ctrl, public_url=cfg.public_url))
    srv_holder.append(srv)

    def _handle_signal(_signum: int, _frame: Any) -> None:
        ctrl.stop()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    print(f"govee-lights listening on {cfg.bind_host}:{cfg.port}", flush=True)
    try:
        if not fatal_exc:
            srv.serve_forever()
    finally:
        ctrl.stop()
        srv.server_close()
    return 1 if fatal_exc else 0


def main() -> int:
    cfg = load_service_config()
    return run_server(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
