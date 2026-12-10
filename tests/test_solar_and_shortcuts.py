from __future__ import annotations

import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

from govee_lights.ctl import should_fire_off_at
from govee_lights.shortcuts import build_shortcuts_zip_bytes
from govee_lights.solar import evaluate_astral_due, sunrise_sunset_local

# Make clients/windows importable on Linux for weighted_mean tests
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "clients" / "windows"))
import screen_ambient as sa  # noqa: E402


class SolarAndShortcutsTest(unittest.TestCase):
    def test_sunrise_sunset_equinox_sanity(self) -> None:
        tz = ZoneInfo("Europe/London")
        sr, ss = sunrise_sunset_local(dt.date(2026, 3, 21), 51.5074, -0.1278, tz)
        assert sr is not None and ss is not None
        self.assertGreaterEqual(sr.hour, 6)
        self.assertLessEqual(sr.hour, 8)
        self.assertGreaterEqual(ss.hour, 18)
        self.assertLessEqual(ss.hour, 20)

    def test_astral_due_fires_once_per_day(self) -> None:
        tz = ZoneInfo("Europe/London")
        day = dt.date(2026, 6, 21)
        sr, ss = sunrise_sunset_local(day, 51.5074, -0.1278, tz)
        assert sr is not None and ss is not None
        target = sr + dt.timedelta(minutes=180, seconds=30)

        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "astral-state.json"
            first = evaluate_astral_due(target, 51.5074, -0.1278, sf, sunrise_offset_min=180)
            second = evaluate_astral_due(
                target + dt.timedelta(minutes=1), 51.5074, -0.1278, sf, sunrise_offset_min=180
            )
            self.assertEqual(first, ["sunrise"])
            self.assertEqual(second, [])

    def test_off_at_fires_once_per_local_day(self) -> None:
        tz = ZoneInfo("Europe/London")
        at_4am = dt.datetime(2026, 6, 21, 4, 0, 10, tzinfo=tz)
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "off-state.json"
            self.assertFalse(
                should_fire_off_at(dt.datetime(2026, 6, 21, 3, 59, tzinfo=tz), "04:00", sf)
            )
            self.assertTrue(should_fire_off_at(at_4am, "04:00", sf))
            self.assertFalse(should_fire_off_at(at_4am + dt.timedelta(minutes=2), "04:00", sf))

    def test_shortcuts_zip_schema(self) -> None:
        blob = build_shortcuts_zip_bytes("http://198.51.100.10:8900")
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertEqual(zf.namelist(), ["shortcuts.json"])
            doc = json.loads(zf.read("shortcuts.json"))
        self.assertEqual(doc["version"], 92)
        self.assertEqual(doc["categories"][0]["name"], "Lights")
        self.assertTrue(
            all(
                s["url"].startswith("http://198.51.100.10:8900/")
                for s in doc["categories"][0]["shortcuts"]
            )
        )

    def test_screen_ambient_weighted_mean(self) -> None:
        pixels = [(60, 60, 60)] * 900 + [(255, 120, 20)] * 100
        rs = bytes(p[0] for p in pixels)
        gs = bytes(p[1] for p in pixels)
        bs = bytes(p[2] for p in pixels)
        plain = (sum(rs) // len(rs), sum(gs) // len(gs), sum(bs) // len(bs))
        dom = sa.weighted_mean(rs, gs, bs)
        assert dom is not None
        self.assertGreater(dom[0], plain[0])


if __name__ == "__main__":
    unittest.main()
