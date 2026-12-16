"""GDL90 reader written only from the GDL 90 Data Interface Specification, 560-1058-00 Rev A (see
verification/sources.json, "gdl90-icd"). Section numbers below refer to that document.

Independence rule: this module must not import or copy anything from the production code (gdl90.py,
bridge.py, uat.py, sim.py, core/, tests/). verification/tests/test_independence.py enforces the import rule.
It decodes raw field codes and keeps them alongside the scaled values, so tests can compare exact codes.
"""
from dataclasses import dataclass

FLAG = 0x7E
ESCAPE = 0x7D


def _crc_table():
    # §2.2.3 crcInit(); "int" is 16 bits in the ICD, so every step is masked to 16 bits.
    table = []
    for i in range(256):
        crc = (i << 8) & 0xFFFF
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
        table.append(crc)
    return table


_TABLE = _crc_table()


def fcs(block: bytes) -> int:
    """§2.2.3 crcCompute()."""
    crc = 0
    for byte in block:
        crc = (_TABLE[crc >> 8] ^ (crc << 8) ^ byte) & 0xFFFF
    return crc


class FrameError(ValueError):
    pass


def split_frames(stream: bytes) -> list[bytes]:
    """§2.2.1 reception steps 1-2: the bytes between Flag Bytes, empty runs dropped (back-to-back flags)."""
    if not stream or stream[0] != FLAG or stream[-1] != FLAG:
        raise FrameError("stream must start and end with a Flag Byte")
    return [part for part in stream[1:-1].split(bytes([FLAG])) if part]


def unstuff(body: bytes) -> bytes:
    """§2.2.1 reception step 3: drop each Control-Escape and XOR the next byte with 0x20; the result must be
    0x7D or 0x7E."""
    out = bytearray()
    i = 0
    while i < len(body):
        b = body[i]
        if b == ESCAPE:
            if i + 1 >= len(body):
                raise FrameError("Control-Escape at the end of a frame")
            b = body[i + 1] ^ 0x20
            if b not in (FLAG, ESCAPE):
                raise FrameError(f"escaped byte 0x{b:02X} is neither 0x7D nor 0x7E")
            i += 1
        out.append(b)
        i += 1
    return bytes(out)


def message(frame_body: bytes) -> bytes:
    """§2.2.1 step 4 and §2.2.2: unstuff, check the FCS (least significant byte first), check the Message ID
    range. Returns the clear message (Message ID first, FCS removed)."""
    clear = unstuff(frame_body)
    if len(clear) < 3:
        raise FrameError("frame shorter than a Message ID and FCS")
    data, got = clear[:-2], clear[-2] | (clear[-1] << 8)
    if fcs(data) != got:
        raise FrameError(f"FCS 0x{got:04X} does not match 0x{fcs(data):04X}")
    if data[0] & 0x80:
        raise FrameError("Message ID outside 0-127")
    return data


def messages(stream: bytes) -> list[bytes]:
    return [message(body) for body in split_frames(stream)]


def stuff(data: bytes) -> bytes:
    """§2.2.1 transmit steps 2-4, for building test input only."""
    clear = data + bytes((fcs(data) & 0xFF, fcs(data) >> 8))
    out = bytearray([FLAG])
    for b in clear:
        if b in (FLAG, ESCAPE):
            out += bytes((ESCAPE, b ^ 0x20))
        else:
            out.append(b)
    out.append(FLAG)
    return bytes(out)


@dataclass
class Heartbeat:
    """§3.1, Table 3."""
    gps_pos_valid: bool
    maint_required: bool
    ident: bool
    addr_type_talkback: bool
    gps_batt_low: bool
    ratcs: bool
    uat_initialized: bool
    csa_requested: bool
    csa_not_available: bool
    utc_ok: bool
    timestamp_s: int
    uplink_count: int
    basic_long_count: int


def heartbeat(msg: bytes) -> Heartbeat:
    if len(msg) != 7 or msg[0] != 0:
        raise FrameError("a Heartbeat is Message ID 0 and 7 bytes")
    s1, s2 = msg[1], msg[2]
    return Heartbeat(
        gps_pos_valid=bool(s1 & 0x80), maint_required=bool(s1 & 0x40), ident=bool(s1 & 0x20),
        addr_type_talkback=bool(s1 & 0x10), gps_batt_low=bool(s1 & 0x08), ratcs=bool(s1 & 0x04),
        uat_initialized=bool(s1 & 0x01), csa_requested=bool(s2 & 0x40), csa_not_available=bool(s2 & 0x20),
        utc_ok=bool(s2 & 0x01),
        # §3.1.3: bit 16 in Status Byte 2 bit 7, bits 15-0 least significant byte first
        timestamp_s=((s2 >> 7) << 16) | msg[3] | (msg[4] << 8),
        # §3.1.4
        uplink_count=msg[5] >> 3, basic_long_count=((msg[5] & 0x03) << 8) | msg[6])


@dataclass
class Report:
    """§3.5.1, Figure 2 and Table 8. Raw codes keep the exact transmitted values."""
    message_id: int
    alert_status: int
    address_type: int
    address: int
    lat_code: int          # 24-bit two's complement
    lon_code: int
    alt_code: int          # 12 bits; 0xFFF invalid
    misc: int              # 4 bits, Table 9
    nic: int
    nacp: int
    hvel_code: int         # 12 bits; 0xFFF unavailable
    vvel_code: int         # 12 bits; 0x800 unavailable
    track_code: int        # 8 bits
    emitter: int
    callsign_raw: bytes    # 8 bytes
    emergency: int
    spare: int

    # Scaled values, from the formulas in Table 8 and §3.5.1.3 to §3.5.1.9
    @staticmethod
    def _signed24(code):
        return code - (1 << 24) if code & 0x800000 else code

    @property
    def lat(self):
        return self._signed24(self.lat_code) * 180.0 / (1 << 23)

    @property
    def lon(self):
        return self._signed24(self.lon_code) * 180.0 / (1 << 23)

    @property
    def position_valid(self):
        # §3.5.1.3: no valid position has latitude, longitude and NIC all zero
        return not (self.lat_code == 0 and self.lon_code == 0 and self.nic == 0)

    @property
    def altitude_ft(self):
        return None if self.alt_code == 0xFFF else self.alt_code * 25 - 1000

    @property
    def airborne(self):
        return bool(self.misc & 0x8)

    @property
    def extrapolated(self):
        return bool(self.misc & 0x4)

    @property
    def track_kind(self):
        return ("invalid", "true track", "magnetic heading", "true heading")[self.misc & 0x3]

    @property
    def track_deg(self):
        return None if self.misc & 0x3 == 0 else self.track_code * 360.0 / 256

    @property
    def hvel_kt(self):
        return None if self.hvel_code == 0xFFF else self.hvel_code

    @property
    def vvel_fpm(self):
        if self.vvel_code == 0x800:
            return None
        signed = self.vvel_code - 0x1000 if self.vvel_code & 0x800 else self.vvel_code
        return signed * 64

    @property
    def callsign(self):
        return self.callsign_raw.decode("ascii").rstrip(" ")


def report(msg: bytes) -> Report:
    """Traffic Report (ID 20, §3.5) or Ownship Report (ID 10, §3.4): Message ID plus 27 bytes."""
    if len(msg) != 28 or msg[0] not in (10, 20):
        raise FrameError("a Traffic or Ownship Report is Message ID 10 or 20 and 28 bytes")
    d = msg[1:]
    return Report(
        message_id=msg[0], alert_status=d[0] >> 4, address_type=d[0] & 0xF,
        address=(d[1] << 16) | (d[2] << 8) | d[3],
        lat_code=(d[4] << 16) | (d[5] << 8) | d[6], lon_code=(d[7] << 16) | (d[8] << 8) | d[9],
        alt_code=(d[10] << 4) | (d[11] >> 4), misc=d[11] & 0xF, nic=d[12] >> 4, nacp=d[12] & 0xF,
        hvel_code=(d[13] << 4) | (d[14] >> 4), vvel_code=((d[14] & 0xF) << 8) | d[15],
        track_code=d[16], emitter=d[17], callsign_raw=bytes(d[18:26]), emergency=d[26] >> 4, spare=d[26] & 0xF)


def callsign_is_valid(raw: bytes) -> bool:
    """§3.5.1.11: '0'-'9', 'A'-'Z', and Space only as a trailing pad (or for an unavailable character)."""
    return all(chr(c).isdigit() or "A" <= chr(c) <= "Z" or c == 0x20 for c in raw)
