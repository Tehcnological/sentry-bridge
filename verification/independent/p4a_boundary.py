"""Exact-boundary inputs for the position-integrity checks (test_p4_*.py, pass 4 part A).

The metric is the one documented in verification/SPECIFICATION-DECISIONS.md section 6: great-circle distance on a
sphere of radius 3440.065 NM by the haversine formula, initial great-circle bearing. "Within X" includes X.

For a limit, the checks need the representable input nearest below it and nearest above it (UAT 24-bit codes,
1090ES 17-bit CPR codes). No such input lies exactly on an irrational distance limit; an input whose distance is
within EPS (1e-9 NM) of the limit is skipped, because floating-point differences between implementations could
legitimately decide it. straddle() reports how many it skipped.

Independence rule: no imports from production code (enforced by test_independence.py).
"""
import math

from independent import adsb_builder as adsb
from independent import cpr_reference as cpr

R_NM = 3440.065
EPS = 1e-9
UAT_LSB = 360.0 / (1 << 24)            # UAT and GDL90 position resolution, exact in binary (45 / 2^21)


def dist_nm(a, b):
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_NM * math.asin(math.sqrt(h))


def offset(origin, bearing, nm):
    """The point nm from origin on the given initial bearing (same sphere)."""
    d, b = nm / R_NM, math.radians(bearing)
    p1, l1 = math.radians(origin[0]), math.radians(origin[1])
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def code_pos(lat_code, lon_code):
    """A UAT or GDL90 position from signed codes (LSB 360 / 2^24 degrees; exact in binary)."""
    return lat_code * UAT_LSB, lon_code * UAT_LSB


def gdl90_quantized(pos):
    """Where a GDL90 Ownship Report built by rounding to the nearest code places ownship."""
    return code_pos(round(pos[0] / UAT_LSB), round(pos[1] / UAT_LSB))


def straddle(cands, ref, limit):
    """cands: iterable of (input, position). Returns (below, above, skipped): below is the input with the largest
    distance from ref <= limit - EPS, above the one with the smallest distance >= limit + EPS, each as
    (input, position, distance); skipped counts inputs within EPS of the limit."""
    below = above = None
    skipped = 0
    for inp, pos in cands:
        d = dist_nm(ref, pos)
        if abs(d - limit) < EPS:
            skipped += 1
        elif d < limit and (below is None or d > below[2]):
            below = (inp, pos, d)
        elif d > limit and (above is None or d < above[2]):
            above = (inp, pos, d)
    assert below and above, "the neighbourhood does not straddle the limit"
    return below, above, skipped


def uat_cands(nominal, span=3):
    """UAT code pairs around a nominal position, with their positions."""
    c0, c1 = round(nominal[0] / UAT_LSB), round(nominal[1] / UAT_LSB)
    for a in range(c0 - span, c0 + span + 1):
        for b in range(c1 - span, c1 + span + 1):
            yield (a, b), code_pos(a, b)


def cpr_local_cands(nominal, odd, ref, span=3, cpr_span=360):
    """1090ES CPR codes (yz, xz) around a nominal position, each with where it decodes against ref."""
    yz0, xz0 = (adsb.cpr_airborne if cpr_span == 360 else adsb.cpr_surface)(nominal[0], nominal[1], odd)
    for yz in range(yz0 - span, yz0 + span + 1):
        for xz in range(xz0 - span, xz0 + span + 1):
            yield (yz % (1 << 17), xz % (1 << 17)), cpr.local(yz % (1 << 17), xz % (1 << 17), odd, *ref, span=cpr_span)


def cpr_pair_cands(nominal, span=3):
    """Even/odd code pairs whose global decode (odd newest) is an odd-grid position around nominal: the odd codes
    vary, the even codes are those of the odd position itself. Returns ((even codes, odd codes), position)."""
    for (yz1, xz1), pos in cpr_local_cands(nominal, 1, nominal, span):
        even = adsb.cpr_airborne(pos[0], pos[1], 0)
        got = cpr.global_airborne(*even, yz1, xz1, True)
        if got is not None and abs(got[0] - pos[0]) < 1e-9 and abs((got[1] - pos[1] + 180) % 360 - 180) < 1e-9:
            yield (even, (yz1, xz1)), got


def airborne_msg(icao, yz, xz, odd, feet=7000, tc=11):
    """DF17 airborne position message from raw CPR codes."""
    me = (tc << 51 | adsb.altitude_code(feet) << 36 | odd << 34 | yz << 17 | xz).to_bytes(7, "big")
    return adsb.df17(icao, me)
