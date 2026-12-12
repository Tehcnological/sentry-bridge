"""Shared drivers for the pass-4 checks test_p4_callouts, test_p4_feeds and test_p4_flightlog (author C).

Drivers only: they call the production code through verification/harness.py and tests/sbcore_ffi.py and never
compute expected values. Expected values come from verification/independent/p4c_formats.py and the checks.
"""
import ctypes
import math
from dataclasses import dataclass
from functools import lru_cache

import harness
from independent import adsb_builder as adsb
from independent import p4c_formats as F
from independent.uat_builder import Payload, pack, signed11

OWN = (33.5, -112.0)
WHEN = "2026/12/11,10:00:00.000"   # SBS fields 7-10 (date and time generated, logged)
NAMES = ("python", "c")


def new(name, **kw):
    return harness.python_bridge(**kw) if name == "python" else harness.c_bridge(**kw)


def before(t):
    """The double just below t: the nearest time a caller can pass on that side."""
    return math.nextafter(t, -math.inf)


def after(t):
    return math.nextafter(t, math.inf)


def around(t):
    """(time, expected inside) for the nearest time below, exactly at and the nearest above a limit time t, for a
    rule that includes its limit ("no older than", "within")."""
    return [(before(t), True), (t, True), (after(t), False)]


# ------------------------------------------------------------------ exact distance boundaries
@dataclass
class Side:
    distance: float
    tech: str          # "uat" (grid codes) or "1090" (CPR codes)
    codes: tuple
    point: tuple       # the position the codes decode to, from the specification

    def datagrams(self, icao, feet=5000):
        if self.tech == "uat":
            return [uat(icao, codes=self.codes, alt_raw=(feet + 1000) // 25 + 1)]
        return pair_codes(icao, self.codes, feet)


@dataclass
class Boundary:
    label: str
    own_codes: tuple
    below: Side
    above: Side


@lru_cache(maxsize=None)
def boundaries(limit_nm):
    """For a distance limit: the representable target positions nearest below and nearest above it, measured with
    the documented metric (SPECIFICATION-DECISIONS.md section 6) from an ownship position on the GDL90 grid. UAT
    targets (the same exact grid) near bearings 0, 90 and 225 from ownship at 33.5 N and 60 N; 1090ES even/odd
    pairs near bearing 0 (CPR grid). Returns (boundaries, candidates left out within 1e-9 NM of the limit)."""
    out, left_out = [], 0
    for own_at in ((33.5, -112.0), (60.0, 10.0)):
        oc = (F.deg_code(own_at[0]), F.deg_code(own_at[1]))
        for bearing in (0.0, 90.0, 225.0):
            rows = max(10, min(200, int(0.05 * limit_nm / F.NM_PER_LAT_CODE)))
            below, above, n = F.nearest_sides(oc, limit_nm, bearing, rows)
            left_out += n
            actual = F.bearing_deg(F.code_point(oc), F.code_point(below[0]))
            out.append(Boundary(f"UAT at {actual:.1f} deg from {own_at}", oc,
                                Side(below[1], "uat", below[0], F.code_point(below[0])),
                                Side(above[1], "uat", above[0], F.code_point(above[0]))))
            if bearing == 0.0:
                below, above, n = F.cpr_nearest_sides(F.code_point(oc), F.code_point(below[0]), limit_nm)
                left_out += n
                out.append(Boundary(f"1090ES at {F.bearing_deg(F.code_point(oc), below[1]):.1f} deg from {own_at}", oc, Side(below[2], "1090", below[0], below[1]),
                                    Side(above[2], "1090", above[0], above[1])))
    return out, left_out


def feed(b, datagrams, t, step=0.25):
    """Feed datagrams at t, t + step, ... (0.25 s steps keep every time exact in binary)."""
    for i, d in enumerate(datagrams):
        b.feed(d, harness.SENTRY, t + step * i)


def modes(icao, me, df=17, ca=5):
    return harness.sentry_modes_datagram(adsb.df17(icao, me, ca=ca, df=df))


def pair(icao, lat, lon, feet=5000, tc=11, df=17, ca=5, imf=0):
    """Even then odd airborne position (ME bit 7: IMF for TIS-B / ADS-R, single antenna flag for DF17)."""
    out = []
    for odd in (0, 1):
        me = F.with_me_bit(adsb.airborne_position_me(lat, lon, feet, odd, tc=tc), 7, imf)
        out.append(modes(icao, me, df=df, ca=ca))
    return out


def pair_without_altitude(icao, lat, lon):
    """TC 11 positions whose 12-bit altitude field (ME bits 8-19) is 0: altitude not available."""
    out = []
    for odd in (0, 1):
        me = int.from_bytes(adsb.airborne_position_me(lat, lon, 5000, odd), "big")
        out.append(modes(icao, F.put(me, 8, 19, 0).to_bytes(7, "big")))
    return out


def ident(icao, codes, df=17, ca=5):
    return modes(icao, F.identification_me_codes(codes), df=df, ca=ca)


def velocity(icao, north, east, vr=None):
    return modes(icao, F.velocity_me(north, east, vr))


def pair_codes(icao, codes, feet=5000):
    """Even then odd airborne position with exact CPR codes ((yz0, xz0), (yz1, xz1))."""
    return [modes(icao, F.airborne_me_codes(*codes[odd], odd, feet)) for odd in (0, 1)]


def uat(address, lat=None, lon=None, qualifier=0, alt_raw=241, callsign="UAT1", flight_id=True, codes=None, **kw):
    """UAT long ADS-B message (payload type 1) as a Sentry 0x24 datagram; field codes per uat_builder. codes: exact
    signed (latitude, longitude) codes on the n * 360 / 2^24 grid instead of lat and lon."""
    lat_code, lon_code = codes if codes is not None else (F.deg_code(lat), F.deg_code(lon))
    fields = dict(mdb_type=1, qualifier=qualifier, address=address, lat_raw=lat_code & 0x7FFFFF,
                  lon_raw=lon_code & 0xFFFFFF, alt_raw=alt_raw, nic=8, airground=0,
                  vel_a=signed11(100), vel_b=signed11(0), vv_raw=0, emitter=1, callsign=callsign, nacp=9,
                  capability_flags=0x02 if flight_id else 0x00)
    fields.update(kw)
    return harness.sentry_uat_datagram(pack(Payload(**fields)))


def own(lat=OWN[0], lon=OWN[1], **kw):
    return F.ownship_report(lat, lon, **kw)


def report_addresses(frames):
    return [r.address for r in harness.reports(frames) if r.message_id == 20]


# ------------------------------------------------------------------ feeds
def outputs(name, b, now, stale=None):
    """(sbs, json) for every table entry that writes something, through sbs_lines / target_json (Python) or
    sb_sbs_lines / sb_target_json (C) with the given stale_s (default: the bridge's)."""
    if name == "python":
        import bridge
        s = b.stale_s if stale is None else stale
        out = [(bridge.sbs_lines(t, now, s, WHEN), bridge.target_json(t, now, s)) for t in list(b.targets.values())]
    else:
        s = b._cfg.stale_s if stale is None else stale
        out, slot = [], 0
        sbs, js = ctypes.create_string_buffer(4096), ctypes.create_string_buffer(4096)
        while True:
            t = b.lib.sb_target_at(b.buf, slot)
            if not t:
                break
            n = b.lib.sb_sbs_lines(t, now, s, WHEN.encode(), sbs, 4096)
            m = b.lib.sb_target_json(t, now, s, js, 4096)
            assert n == len(sbs.value) and m == len(js.value), (n, m)
            out.append((sbs.value.decode(), js.value.decode()))
            slot += 1
    return [o for o in out if o[0] or o[1]]


def sbs_records(sbs):
    """{message type: fields} of CRLF-terminated SBS lines."""
    assert sbs.endswith("\r\n") and "\n" not in sbs.replace("\r\n", ""), repr(sbs)
    recs = {}
    for line in sbs[:-2].split("\r\n"):
        f = line.split(",")
        recs[int(f[1])] = f
    return recs


def with_sentinel(cap, call):
    """Run call(buffer, cap) on a buffer of cap bytes followed by 16 guard bytes; returns (rc, raw bytes)."""
    raw = ctypes.create_string_buffer(b"\xAA" * (cap + 16), cap + 16)
    rc = call(raw, cap)
    return rc, raw.raw
