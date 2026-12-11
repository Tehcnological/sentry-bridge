"""Bit packer for UAT ADS-B payloads, used only to make test inputs.

It places raw field codes at the bit positions that the independent dump978 decoder reads (see
verification/sources.json, "dump978"). It knows nothing about scaling: tests choose raw codes and take the
meaning of every packed payload from the dump978 oracle, never from this module or the production code.
verification/tests/test_uat_oracle.py checks the packer against the oracle before using it.

Independence rule: no imports from production code (enforced by test_independence.py).
"""
from dataclasses import dataclass, field

BASE40 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ  .."


@dataclass
class Payload:
    mdb_type: int = 1
    qualifier: int = 0
    address: int = 0xA0B1C2
    lat_raw: int = 0          # 23 bits
    lon_raw: int = 0          # 24 bits
    alt_geo: int = 0          # 1 bit
    alt_raw: int = 0          # 12 bits; 0 = no altitude
    nic: int = 0              # 4 bits
    airground: int = 0        # 2 bits
    vel_a: int = 0            # 11 bits: N/S velocity (airborne) or ground speed (on ground)
    vel_b: int = 0            # 11 bits: E/W velocity (airborne) or track type and angle (on ground)
    vv_raw: int = 0           # 11 bits (airborne) or ground dimensions bits (on ground)
    byte16_low: int = 0       # 4 bits: UTC coupled / TIS-B site ID
    long: bool = True
    # mode status (types 1 and 3)
    emitter: int = 0
    callsign: str = ""
    emergency: int = 0
    uat_version: int = 2
    sil: int = 0
    mso: int = 0
    nacp: int = 0
    nacv: int = 0
    nic_baro: int = 0
    capability_flags: int = 0x02   # byte 26; 0x02 = call sign (not squawk)
    # auxiliary state vector (types 1, 2, 5, 6)
    sec_alt_raw: int = 0
    extra: dict = field(default_factory=dict)  # byte index -> value, for reserved bits


def _base40_pair(a, b, c):
    return BASE40.index(a) * 1600 + BASE40.index(b) * 40 + BASE40.index(c)


def pack(p: Payload) -> bytes:
    m = bytearray(34 if p.long else 18)
    m[0] = (p.mdb_type & 0x1F) << 3 | (p.qualifier & 7)
    m[1:4] = (p.address & 0xFFFFFF).to_bytes(3, "big")
    lat, lon = p.lat_raw & 0x7FFFFF, p.lon_raw & 0xFFFFFF
    m[4], m[5] = lat >> 15, (lat >> 7) & 0xFF
    m[6] = ((lat & 0x7F) << 1) | (lon >> 23)
    m[7], m[8] = (lon >> 15) & 0xFF, (lon >> 7) & 0xFF
    m[9] = ((lon & 0x7F) << 1) | (p.alt_geo & 1)
    m[10] = (p.alt_raw >> 4) & 0xFF
    m[11] = ((p.alt_raw & 0xF) << 4) | (p.nic & 0xF)
    a, b, v = p.vel_a & 0x7FF, p.vel_b & 0x7FF, p.vv_raw & 0x7FF
    m[12] = (p.airground & 3) << 6 | (a >> 6)
    m[13] = ((a & 0x3F) << 2) | (b >> 9)
    m[14] = (b >> 1) & 0xFF
    m[15] = ((b & 1) << 7) | (v >> 4)
    m[16] = ((v & 0xF) << 4) | (p.byte16_low & 0xF)
    if p.long:
        text = (p.callsign.upper() + " " * 8)[:8]
        e = p.emitter % 40
        v1 = e * 1600 + BASE40.index(text[0]) * 40 + BASE40.index(text[1])
        m[17:19] = v1.to_bytes(2, "big")
        m[19:21] = _base40_pair(*text[2:5]).to_bytes(2, "big")
        m[21:23] = _base40_pair(*text[5:8]).to_bytes(2, "big")
        m[23] = (p.emergency & 7) << 5 | (p.uat_version & 7) << 2 | (p.sil & 3)
        m[24] = (p.mso & 0x3F) << 2
        m[25] = (p.nacp & 0xF) << 4 | (p.nacv & 7) << 1 | (p.nic_baro & 1)
        m[26] = p.capability_flags & 0xFF
        m[29] = (p.sec_alt_raw >> 4) & 0xFF
        m[30] = (p.sec_alt_raw & 0xF) << 4
    for index, value in p.extra.items():
        m[index] = value
    return bytes(m)


def signed11(value: int, sign_bit: int = 0x400) -> int:
    """An 11-bit sign-and-magnitude velocity code: magnitude + 1 in the low 10 bits, 0 = unavailable."""
    return (sign_bit if value < 0 else 0) | (abs(value) + 1)
