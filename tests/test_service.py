from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from govee_lights.config import load_service_config
from govee_lights.service import Controller, load_web_app_html

SAMPLE_DEVICES = {
    "left": {"ip": "192.0.2.10", "ble": "00:11:22:33:44:55"},
    "right": {"ip": "192.0.2.11", "ble": "00:11:22:33:44:66"},
}


class ConfigValidationTest(unittest.TestCase):
    def test_rejects_wildcard_bind_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dev_file = Path(td) / "devices.json"
            dev_file.write_text(json.dumps(SAMPLE_DEVICES), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_service_config(
                    {"GOVEE_BIND_HOST": "0.0.0.0", "GOVEE_DEVICES_FILE": str(dev_file)}
                )

    def test_accepts_explicit_bind_host(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dev_file = Path(td) / "devices.json"
            dev_file.write_text(json.dumps(SAMPLE_DEVICES), encoding="utf-8")
            cfg = load_service_config(
                {"GOVEE_BIND_HOST": "127.0.0.1", "GOVEE_DEVICES_FILE": str(dev_file)}
            )
            self.assertEqual(cfg.bind_host, "127.0.0.1")
            self.assertEqual(cfg.port, 8900)
            self.assertEqual(set(cfg.devices), {"left", "right"})


class ControllerModeExclusivityTest(unittest.TestCase):
    def test_rgb_and_temp_are_mutually_exclusive_and_deduped(self) -> None:
        ctrl = Controller(SAMPLE_DEVICES)
        sent_frames: list[tuple[str, bytes]] = []

        async def fake_write(key: str, packet: bytes) -> bool:
            sent_frames.append((key, packet))
            return True

        async def run_flow() -> None:
            with patch.object(ctrl, "_write", side_effect=fake_write):
                # 1. Sunrise 4000K + 85%
                await ctrl._push("left", on=True, temp=4000, brightness=85)
                snap = ctrl.snapshot()["devices"]["left"]
                self.assertEqual(snap["mode"], "temp")
                self.assertEqual(snap["temp"], 4000)
                self.assertIsNone(snap["rgb"])
                self.assertEqual(snap["brightness"], 85)

                # 2. Sunset magenta clears remembered temp
                await ctrl._push("left", on=True, rgb=(255, 0, 255), brightness=100)
                snap = ctrl.snapshot()["devices"]["left"]
                self.assertEqual(snap["mode"], "rgb")
                self.assertEqual(snap["rgb"], {"r": 255, "g": 0, "b": 255})
                self.assertIsNone(snap["temp"])

                # 3. Sunrise 4000K after magenta MUST NOT be deduped
                before = len(sent_frames)
                await ctrl._push("left", on=True, temp=4000, brightness=85)
                self.assertGreater(len(sent_frames), before)
                snap = ctrl.snapshot()["devices"]["left"]
                self.assertEqual(snap["mode"], "temp")
                self.assertEqual(snap["temp"], 4000)
                self.assertIsNone(snap["rgb"])

                # 4. Repeating identical temp IS deduped
                before = len(sent_frames)
                await ctrl._push("left", on=True, temp=4000, brightness=85)
                self.assertEqual(len(sent_frames), before)

        asyncio.run(run_flow())

    def test_queue_coalesces_by_kind_target_label(self) -> None:
        ctrl = Controller(SAMPLE_DEVICES)
        applied: list[tuple[str | None, dict[str, object]]] = []

        async def fake_apply_set(fields: dict[str, object], target: str | None = None) -> None:
            applied.append((target, fields))

        async def run_flow() -> None:
            for r in (10, 20, 30, 40):
                ctrl.submit(
                    {
                        "kind": "set",
                        "target": "left",
                        "label": "screen",
                        "fields": {"rgb": (r, 0, 0)},
                    }
                )
            with patch.object(ctrl, "_apply_set", side_effect=fake_apply_set):
                await ctrl._drain_commands()

        asyncio.run(run_flow())
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0], ("left", {"rgb": (40, 0, 0)}))

    def test_web_app_asset_packaged(self) -> None:
        html = load_web_app_html()
        self.assertIn("Govee LAN/BLE service", html)
        self.assertIn("/state", html)


if __name__ == "__main__":
    unittest.main()
