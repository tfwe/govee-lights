"""Govee LAN API client — local UDP control with real state readback.

Fixed protocol ports:
  * discovery multicast -> 239.255.255.250:4001, listen on 4002
  * control/status      -> <device>:4003, source port 4003
"""

from __future__ import annotations

import json
import socket
import time
from typing import Any

MCAST = "239.255.255.250"
PORT_DISCOVERY = 4001
PORT_LISTEN = 4002
PORT_CONTROL = 4003


class LanPortBusy(RuntimeError):
    pass


def _sock(
    bind_port: int | None = None,
    timeout: float = 3.0,
    reuse: bool = True,
) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if reuse:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if bind_port is not None:
        try:
            s.bind(("", bind_port))
        except OSError as e:
            s.close()
            raise LanPortBusy(
                f"UDP {bind_port} is already held by another process ({e})"
            ) from e
    s.settimeout(timeout)
    return s


def discover(timeout: float = 6.0) -> dict[str, dict[str, Any]]:
    """Multicast scan; returns {ip: {sku, device, ip}} for every device that answers."""
    s = _sock(PORT_LISTEN, timeout=1.0)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    out: dict[str, dict[str, Any]] = {}
    try:
        scan_msg = {"msg": {"cmd": "scan", "data": {"account_topic": "reserve"}}}
        payload = json.dumps(scan_msg).encode()
        s.sendto(payload, (MCAST, PORT_DISCOVERY))
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                data, addr = s.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                j = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                continue
            m = j.get("msg", {})
            if m.get("cmd") == "scan":
                d = m.get("data", {})
                ip = d.get("ip", addr[0])
                out[ip] = {
                    "ip": ip,
                    "sku": d.get("sku"),
                    "device": d.get("device"),
                }
    finally:
        s.close()
    return out


def _cmd(
    ip: str,
    cmd: str,
    data: dict[str, Any],
    timeout: float = 0.8,
    tries: int = 1,
) -> dict[str, Any] | None:
    """Send one control command and return the parsed reply (may be None)."""
    payload = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
    last: Exception | None = None
    for _ in range(tries):
        s = _sock(PORT_CONTROL, timeout=timeout)
        try:
            s.sendto(payload, (ip, PORT_CONTROL))
            data_in, _ = s.recvfrom(8192)
            return json.loads(data_in.decode("utf-8", "replace"))
        except socket.timeout:
            last = None
        except OSError as e:
            last = e
        finally:
            s.close()
    if isinstance(last, Exception):
        raise last
    return None


def status(ip: str, timeout: float = 1.5, tries: int = 1) -> dict[str, Any] | None:
    """Measured device state, or None if it didn't answer."""
    r = _cmd(ip, "devStatus", {}, timeout=timeout, tries=tries)
    if not r:
        return None
    d = r.get("msg", {}).get("data", {})
    if not d:
        return None
    return {
        "on": bool(d.get("onOff")),
        "brightness": d.get("brightness"),
        "color": d.get("color"),
        "colorTemInKelvin": d.get("colorTemInKelvin"),
    }


def on(ip: str) -> dict[str, Any] | None:
    return _cmd(ip, "turn", {"value": 1})


def off(ip: str) -> dict[str, Any] | None:
    return _cmd(ip, "turn", {"value": 0})


def brightness(ip: str, pct: int) -> dict[str, Any] | None:
    return _cmd(ip, "brightness", {"value": max(1, min(100, int(pct)))})


def colour(ip: str, r: int, g: int, b: int) -> dict[str, Any] | None:
    return _cmd(
        ip,
        "colorwc",
        {
            "color": {"r": int(r), "g": int(g), "b": int(b)},
            "colorTemInKelvin": 0,
        },
    )


def colour_temp(ip: str, kelvin: int) -> dict[str, Any] | None:
    return _cmd(
        ip,
        "colorwc",
        {
            "color": {"r": 0, "g": 0, "b": 0},
            "colorTemInKelvin": max(2000, min(9000, int(kelvin))),
        },
    )
