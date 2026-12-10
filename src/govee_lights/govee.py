"""Govee H6008 BLE GATT 0x33 frame builders and characteristic UUIDs.

Verified against the H6008 firmware:
    service 00010203-0405-0607-0809-0a0b0c0d1910
      write-without-response  00010203-0405-0607-0809-0a0b0c0d2b11
      notify                  00010203-0405-0607-0809-0a0b0c0d2b10

Frame format: 20 bytes,
    [0]=0x33  [1]=command  [2..18]=args  [19]=XOR of bytes 0..18
"""

from __future__ import annotations

SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
WRITE_CHAR = "00010203-0405-0607-0809-0a0b0c0d2b11"
NOTIFY_CHAR = "00010203-0405-0607-0809-0a0b0c0d2b10"

CMD_POWER = 0x01
CMD_TEMP = 0x02
CMD_BRIGHTNESS = 0x04
CMD_RGB = 0x05
CMD_KEEPALIVE = 0xAA

CCT_MIN_K = 2700
CCT_MAX_K = 6500


def frame(cmd: int, *args: int) -> bytes:
    """Build a 20-byte Govee 0x33 packet with trailing XOR checksum."""
    body = bytes([0x33, cmd]) + bytes(args)
    body = body[:19].ljust(19, b"\x00")
    chk = 0
    for b in body:
        chk ^= b
    return body + bytes([chk])


def f_power(on: bool) -> bytes:
    return frame(CMD_POWER, 0x01 if on else 0x00)


def f_brightness(pct: int) -> bytes:
    return frame(CMD_BRIGHTNESS, max(0, min(100, int(pct))))


def f_rgb(r: int, g: int, b: int) -> bytes:
    return frame(CMD_RGB, 0x0D, int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF)


def f_cct(kelvin: int) -> bytes:
    """White-light mode at a colour temperature (2700-6500K, big-endian).

    Frame: 33 05 0D 00 00 00 <K_hi> <K_lo> 00 00 00 ... XOR
    """
    k = max(CCT_MIN_K, min(CCT_MAX_K, int(kelvin)))
    return frame(
        CMD_RGB,
        0x0D,
        0x00,
        0x00,
        0x00,
        (k >> 8) & 0xFF,
        k & 0xFF,
        0x00,
        0x00,
        0x00,
    )


def f_temp(kelvin: int) -> bytes:
    return f_cct(kelvin)


def f_keepalive() -> bytes:
    return frame(CMD_KEEPALIVE, 0x01)
