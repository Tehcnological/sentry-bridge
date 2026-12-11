"""Builder for 1090ES test inputs (DF17 airborne and surface position, identification), from the formulas in
J. Sun, The 1090 Megahertz Riddle (verification/sources.json, "1090-riddle"). Every message this module makes
is decoded with pyModeS in verification/checks/test_modes_oracle.py before the result is trusted; the
expected values in tests come from pyModeS or the cited tables, never from this module.

Independence rule: no imports from production code (enforced by test_independence.py).
"""
import math

NZ = 15
CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"


def _nl(lat):
    if lat == 0:
        return 59
    if abs(lat) == 87:
        return 2
    if abs(lat) > 87:
        return 1
    a = 1 - math.cos(math.pi / (2 * NZ))
    b = math.cos(math.pi / 180 * abs(lat)) ** 2
    return int(math.floor(2 * math.pi / math.acos(1 - a / b)))


def cpr_airborne(lat, lon, odd):
    """17-bit YZ and XZ for an airborne position (CPR, 2^17 bins)."""
    dlat = 360.0 / (4 * NZ - odd)
    yz = math.floor((1 << 17) * (lat % dlat) / dlat + 0.5)
    rlat = dlat * (yz / (1 << 17) + math.floor(lat / dlat))
    dlon = 360.0 / max(_nl(rlat) - odd, 1)
    xz = math.floor((1 << 17) * (lon % dlon) / dlon + 0.5)
    return yz & 0x1FFFF, xz & 0x1FFFF


def altitude_code(feet):
    """12-bit altitude with the Q bit set (25 ft steps)."""
    n = (feet + 1000) // 25
    return ((n & 0x7F0) << 1) | 0x10 | (n & 0x0F)


def airborne_position_me(lat, lon, feet, odd, tc=11):
    yz, xz = cpr_airborne(lat, lon, odd)
    value = tc << 51 | altitude_code(feet) << 36 | odd << 34 | yz << 17 | xz
    return value.to_bytes(7, "big")


def cpr_surface(lat, lon, odd):
    """17-bit YZ and XZ for a surface position: the airborne formulas with 90-degree zones."""
    dlat = 90.0 / (4 * NZ - odd)
    yz = math.floor((1 << 17) * (lat % dlat) / dlat + 0.5)
    rlat = dlat * (yz / (1 << 17) + math.floor(lat / dlat))
    dlon = 90.0 / max(_nl(rlat) - odd, 1)
    xz = math.floor((1 << 17) * (lon % dlon) / dlon + 0.5)
    return yz & 0x1FFFF, xz & 0x1FFFF


# Surface movement (ground speed) quantization: (first code, lowest speed in kt, step in kt) per range
MOVEMENT = [(2, 0.125, 0.125), (9, 1.0, 0.25), (13, 2.0, 0.5), (39, 15.0, 1.0), (94, 70.0, 2.0), (109, 100.0, 5.0)]


def movement_code(kt):
    """7-bit movement field: 1 stopped, 2-123 by the ranges above, 124 for 175 kt or more."""
    if kt < 0.125:
        return 1
    if kt >= 175:
        return 124
    code = 1
    for first, low, step in MOVEMENT:
        if kt >= low:
            code = first + int((kt - low) // step)
    return code


def surface_position_me(lat, lon, odd, kt=None, track=None, tc=7):
    """Surface position, type code 5-8. kt None: no movement information; track None: track not valid."""
    yz, xz = cpr_surface(lat, lon, odd)
    mov = 0 if kt is None else movement_code(kt)
    status, trk = (0, 0) if track is None else (1, int(track % 360 * 128 / 360) & 0x7F)
    value = tc << 51 | mov << 44 | status << 43 | trk << 36 | odd << 34 | yz << 17 | xz
    return value.to_bytes(7, "big")


def identification_me(tc, ca, callsign):
    value = tc << 3 | ca
    for ch in (callsign.upper() + " " * 8)[:8]:
        value = value << 6 | CHARSET.index(ch)
    return value.to_bytes(7, "big")


def crc24(data: bytes) -> int:
    """Mode S parity, generator 0x1FFF409, over the first 88 bits (for DF17 the result is the parity field)."""
    crc = 0
    for byte in data:
        crc ^= byte << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1FFF409
    return crc & 0xFFFFFF


def df17(icao, me, ca=5, df=17):
    first11 = bytes([df << 3 | ca]) + icao.to_bytes(3, "big") + me
    return first11 + crc24(first11).to_bytes(3, "big")
