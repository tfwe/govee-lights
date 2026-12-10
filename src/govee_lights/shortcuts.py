"""Generate shortcuts.zip for Android HTTP Shortcuts (schema v92) dynamically."""

from __future__ import annotations

import argparse
import io
import json
import os
import uuid
import zipfile
from pathlib import Path
from typing import Any

NS = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")


def nsid(name: str) -> str:
    return str(uuid.uuid5(NS, "govee-lights/" + name))


def build_shortcuts_doc(base_url: str) -> dict[str, Any]:
    host = base_url.rstrip("/")
    entries = [
        ("All on", f"{host}/on"),
        ("All off", f"{host}/off"),
        ("Candlelight", f"{host}/scene?name=candle"),
        ("Warm white", f"{host}/scene?name=warm"),
        ("Chase", f"{host}/scene?name=chase"),
        ("Bright 100", f"{host}/brightness?value=100"),
        ("Bright 30", f"{host}/brightness?value=30"),
    ]
    shortcuts = [
        {
            "id": nsid(name),
            "name": name,
            "method": "POST",
            "url": url,
            "launcherShortcut": True,
            "hidden": False,
            "waitForInternet": False,
            "responseHandling": {
                "uiType": "toast",
                "successOutput": "none",
                "failureOutput": "simple",
            },
        }
        for name, url in entries
    ]
    return {
        "version": 92,
        "compatibilityVersion": 90,
        "createdAt": "2026-11-08T00:00:00Z",
        "categories": [
            {
                "id": nsid("category/Lights"),
                "name": "Lights",
                "shortcuts": shortcuts,
            }
        ],
    }


def build_shortcuts_zip_bytes(base_url: str) -> bytes:
    buf = io.BytesIO()
    doc = build_shortcuts_doc(base_url)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("shortcuts.json", json.dumps(doc, indent=2))
    return buf.getvalue()


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate HTTP Shortcuts shortcuts.zip")
    ap.add_argument(
        "--base-url",
        default=os.environ.get("GOVEE_PUBLIC_URL", ""),
        help="Base URL for shortcuts (defaults to $GOVEE_PUBLIC_URL)",
    )
    ap.add_argument("-o", "--output", default="shortcuts.zip", help="Output zip path")
    args = ap.parse_args()
    if not args.base_url:
        raise SystemExit("ERROR: --base-url or GOVEE_PUBLIC_URL is required")
    out = Path(args.output)
    out.write_bytes(build_shortcuts_zip_bytes(args.base_url))
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
