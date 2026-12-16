"""Constructed UAT payloads that reach the states the recorded corpus lacks: ground state with each track type
and angles past 180 degrees, supersonic, reserved air/ground, every payload type, every emitter and emergency
code, altitude and velocity edges. Only raw codes are chosen here; meanings come from the dump978 oracle."""
import itertools
import random

from independent.uat_builder import Payload, pack, signed11


def cases():
    out = []
    base = dict(address=0xA1B2C3, lat_raw=0x1FEF15, lon_raw=0xA88978, alt_raw=241, nic=8, callsign="N825V",
                nacp=9, emitter=1)
    # air/ground states with velocity codes, including sign bits, zero, unavailable and the 10-bit maximum
    vel_codes = [0, signed11(0), signed11(1), signed11(-1), signed11(87), signed11(-87), signed11(1022),
                 signed11(-1022), 0x400]
    for ag in (0, 1, 3):
        for a, b in itertools.product(vel_codes, repeat=2):
            out.append(Payload(**base, airground=ag, vel_a=a, vel_b=b, vv_raw=0x400 | 0x200 | 3))
    # ground: speed codes and every track type with angles including > 180 degrees
    for gs in (0, 1, 2, 120, 0x3FF, 0x400, 0x401):
        for tt in range(4):
            for angle in (0, 1, 127, 255, 256, 300, 511):
                out.append(Payload(**base, airground=2, vel_a=gs, vel_b=(tt << 9) | angle, vv_raw=0x5A))
    # vertical rate codes
    for vv in (0, 1, 2, 0x1FF, 0x200, 0x201, 0x3FF, 0x400, 0x401, 0x5FF, 0x600, 0x601, 0x7FF):
        out.append(Payload(**base, airground=0, vel_a=signed11(100), vel_b=signed11(-50), vv_raw=vv))
    # altitude codes, primary type, secondary altitude
    for alt, geo, sec in itertools.product((0, 1, 2, 40, 41, 241, 0xFFE, 0xFFF), (0, 1), (0, 1, 241, 0xFFF)):
        out.append(Payload(**base | {"alt_raw": alt}, alt_geo=geo, sec_alt_raw=sec))
    # positions: zero, edges, southern/western hemispheres, NIC with and without a position
    for lat, lon, nic in itertools.product((0, 1, 0x3FFFFF, 0x400000, 0x400001, 0x7FFFFF),
                                           (0, 1, 0x7FFFFF, 0x800000, 0x800001, 0xFFFFFF), (0, 1, 11, 15)):
        out.append(Payload(**base | {"lat_raw": lat, "lon_raw": lon, "nic": nic}))
    # payload types and qualifiers, long and basic
    for ptype in range(32):
        for long in (True, False):
            for q in range(8):
                out.append(Payload(**base, mdb_type=ptype, long=long, qualifier=q))
    # mode status: every emitter, emergency, NACp, callsign type, call sign alphabet
    for e in range(40):
        out.append(Payload(**base | {"emitter": e}))
    for em, nacp in itertools.product(range(8), range(16)):
        out.append(Payload(**base | {"nacp": nacp}, emergency=em))
    for flags, cs in itertools.product((0x00, 0x02), ("", "A", "N825V", "ABCDEFGH", "12345678", "UAL1    ")):
        out.append(Payload(**base | {"callsign": cs}, capability_flags=flags))
    # seeded random raw payloads over the whole field space
    rng = random.Random(20261211)
    for _ in range(3000):
        long = rng.random() < 0.7
        out.append(Payload(mdb_type=rng.randrange(11) if long else 0, long=long, qualifier=rng.randrange(8),
                           address=rng.randrange(1 << 24), lat_raw=rng.randrange(1 << 23),
                           lon_raw=rng.randrange(1 << 24), alt_geo=rng.randrange(2), alt_raw=rng.randrange(1 << 12),
                           nic=rng.randrange(16), airground=rng.randrange(4), vel_a=rng.randrange(1 << 11),
                           vel_b=rng.randrange(1 << 11), vv_raw=rng.randrange(1 << 11),
                           byte16_low=rng.randrange(16), emitter=rng.randrange(40),
                           callsign="".join(rng.choice("ABCXYZ0189 ") for _ in range(8)).rstrip(),
                           emergency=rng.randrange(8), nacp=rng.randrange(16),
                           capability_flags=rng.randrange(256), sec_alt_raw=rng.randrange(1 << 12)))
    return [pack(p) for p in out]
