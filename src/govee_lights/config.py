"""Runtime configuration loader for govee-lights (zero Tier 1 data in code)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ServiceConfig:
    bind_host: str
    port: int
    devices: dict[str, dict[str, str]]
    public_url: str | None = None
    state_dir: Path = Path("/var/lib/govee-lights")


def load_devices(
    devices_file: str | Path | None = None,
    devices_json: str | None = None,
) -> dict[str, dict[str, str]]:
    """Load bulb definitions from a JSON file or JSON env string.

    Expected schema:
      {"left": {"ip": "...", "ble": "..."}, "right": {"ip": "...", "ble": "..."}}
    """
    raw: Any
    if devices_json:
        raw = json.loads(devices_json)
    elif devices_file:
        raw = json.loads(Path(devices_file).read_text(encoding="utf-8"))
    else:
        raise ValueError(
            "No device configuration provided: set GOVEE_DEVICES_FILE or GOVEE_DEVICES_JSON"
        )

    if not isinstance(raw, dict) or not raw:
        raise ValueError("Device configuration must be a non-empty JSON object")

    devices: dict[str, dict[str, str]] = {}
    for name, entry in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Device key must be a non-empty string")
        if not isinstance(entry, dict):
            raise ValueError(f"Device {name!r} must map to an object with 'ip' and 'ble'")
        ip = str(entry.get("ip", "")).strip()
        ble = str(entry.get("ble", "")).strip()
        if not ip and not ble:
            raise ValueError(f"Device {name!r} must specify at least one of 'ip' or 'ble'")
        devices[name] = {"ip": ip, "ble": ble}
    return devices


def load_service_config(env: dict[str, str] | None = None) -> ServiceConfig:
    """Build ServiceConfig from environment variables."""
    src = os.environ if env is None else env
    bind_host = src.get("GOVEE_BIND_HOST", "").strip()
    if not bind_host:
        raise ValueError(
            "GOVEE_BIND_HOST is required (set via sops-nix EnvironmentFile; never 0.0.0.0)"
        )
    if bind_host == "0.0.0.0" and src.get("GOVEE_ALLOW_WILDCARD_BIND", "") != "1":
        raise ValueError("Refusing to bind 0.0.0.0 (ADR D-54: bind to Tailscale IP or 127.0.0.1)")

    port = int(src.get("GOVEE_PORT", "8900"))
    devices = load_devices(
        devices_file=src.get("GOVEE_DEVICES_FILE") or None,
        devices_json=src.get("GOVEE_DEVICES_JSON") or None,
    )
    public_url = src.get("GOVEE_PUBLIC_URL", "").strip() or None
    if public_url is None and bind_host not in ("127.0.0.1", "localhost", "::1"):
        public_url = f"http://{bind_host}:{port}"
    state_dir = Path(src.get("GOVEE_STATE_DIR", "/var/lib/govee-lights"))
    return ServiceConfig(
        bind_host=bind_host,
        port=port,
        devices=devices,
        public_url=public_url,
        state_dir=state_dir,
    )
