from __future__ import annotations

import unittest

from govee_lights.govee import f_brightness, f_cct, f_keepalive, f_power, f_rgb


def _valid_checksum(pkt: bytes) -> bool:
    assert len(pkt) == 20
    chk = 0
    for b in pkt[:19]:
        chk ^= b
    return pkt[19] == chk


class GoveeProtocolTest(unittest.TestCase):
    def test_power_frames(self) -> None:
        on_pkt = f_power(True)
        off_pkt = f_power(False)
        self.assertTrue(_valid_checksum(on_pkt))
        self.assertTrue(_valid_checksum(off_pkt))
        self.assertEqual(on_pkt[:3], bytes([0x33, 0x01, 0x01]))
        self.assertEqual(off_pkt[:3], bytes([0x33, 0x01, 0x00]))

    def test_brightness_clamping(self) -> None:
        self.assertEqual(f_brightness(-10)[:3], bytes([0x33, 0x04, 0x00]))
        self.assertEqual(f_brightness(85)[:3], bytes([0x33, 0x04, 85]))
        self.assertEqual(f_brightness(150)[:3], bytes([0x33, 0x04, 100]))
        self.assertTrue(_valid_checksum(f_brightness(85)))

    def test_rgb_frame(self) -> None:
        pkt = f_rgb(255, 0, 255)
        self.assertTrue(_valid_checksum(pkt))
        self.assertEqual(pkt[:6], bytes([0x33, 0x05, 0x0D, 255, 0, 255]))

    def test_cct_frame_and_clamping(self) -> None:
        pkt = f_cct(4000)
        self.assertTrue(_valid_checksum(pkt))
        expected = bytes([0x33, 0x05, 0x0D, 0, 0, 0, (4000 >> 8) & 0xFF, 4000 & 0xFF])
        self.assertEqual(pkt[:8], expected)
        self.assertEqual(f_cct(1000)[6:8], bytes([(2700 >> 8) & 0xFF, 2700 & 0xFF]))
        self.assertEqual(f_cct(9000)[6:8], bytes([(6500 >> 8) & 0xFF, 6500 & 0xFF]))

    def test_keepalive(self) -> None:
        pkt = f_keepalive()
        self.assertTrue(_valid_checksum(pkt))
        self.assertEqual(pkt[:3], bytes([0x33, 0xAA, 0x01]))


if __name__ == "__main__":
    unittest.main()
