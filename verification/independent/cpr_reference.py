"""CPR (Compact Position Reporting) decoding, written from the algorithm of DO-260B Appendix A and ICAO Annex 10
Vol IV as published openly in J. Sun, The 1090 Megahertz Riddle (verification/sources.json, "1090-riddle"),
chapters "Airborne position" and "Surface position". Used as an oracle for expected positions; cross-checked
against pyModeS in verification/checks/test_p4_cpr.py.

Exactness: YZ and XZ are 17-bit fractions, the zone sizes are rational, and references are binary doubles, so
every floor argument is evaluated with exact rational arithmetic (fractions.Fraction). Only NL(lat) needs
transcendental functions; it uses the closed-form transition latitudes and is exact for any latitude farther
than 1e-9 degrees from a transition (every CPR-coded latitude used in the checks is far farther; the checks
assert that margin).

NL special cases (Riddle, "NL" function; DO-260B A.1.7.2.d): NL(0) = 59, NL(+/-87) = 2, NL(lat) = 1 for
|lat| > 87, otherwise floor(2 pi / arccos(1 - (1 - cos(pi / (2 NZ))) / cos^2(pi / 180 |lat|))).

Independence rule: no imports from production code (enforced by test_independence.py).
"""
import math
from fractions import Fraction

NZ = 15
BITS = 1 << 17


def transition_lat(n):
    """The latitude (degrees, positive) where the closed-form NL drops from n to n - 1, for n in 2..59:
    the solution of 2 pi / arccos(1 - a / cos^2(lat)) = n, a = 1 - cos(pi / (2 NZ))."""
    a = 1 - math.cos(math.pi / (2 * NZ))
    return math.degrees(math.acos(math.sqrt(a / (1 - math.cos(2 * math.pi / n)))))


TRANSITIONS = {n: transition_lat(n) for n in range(2, 60)}
TRANSITIONS[2] = 87.0   # exact: cos^2(87 deg) = sin^2(3 deg) = (1 - cos(pi / 30)) / 2


def nl(lat):
    """Number of longitude zones. The closed form gives n exactly at the transition latitude t(n) and n - 1 just
    above it, so NL(lat) is the largest n with |lat| <= t(n); |lat| > 87 gives 1."""
    x = abs(float(lat))
    if x > 87.0:
        return 1
    return max(n for n, t in TRANSITIONS.items() if x <= t)


def margin_to_transition(lat):
    """Distance in degrees from lat to the nearest NL transition (for asserting the oracle is exact there)."""
    x = abs(float(lat))
    return min(abs(x - t) for t in TRANSITIONS.values())


def _floor(q):
    return math.floor(q)   # exact on Fraction


def _mod(a, n):
    return a % n           # Python integer modulo is the floor modulo


def global_airborne(yz0, xz0, yz1, xz1, newest_odd):
    """Even (yz0, xz0) and odd (yz1, xz1) 17-bit codes. Returns (lat, lon) in degrees, lon in [-180, 180), or
    None when the pair straddles an NL boundary. newest_odd: the odd message is the more recent one."""
    YZ0, XZ0, YZ1, XZ1 = (Fraction(v, BITS) for v in (yz0, xz0, yz1, xz1))
    dlat0, dlat1 = Fraction(360, 60), Fraction(360, 59)
    j = _floor(59 * YZ0 - 60 * YZ1 + Fraction(1, 2))
    lat0 = dlat0 * (_mod(j, 60) + YZ0)
    lat1 = dlat1 * (_mod(j, 59) + YZ1)
    if lat0 >= 270:
        lat0 -= 360
    if lat1 >= 270:
        lat1 -= 360
    if nl(lat0) != nl(lat1):
        return None
    lat = lat1 if newest_odd else lat0
    n = nl(lat)
    ni = max(n - 1, 1) if newest_odd else max(n, 1)
    m = _floor(XZ0 * (n - 1) - XZ1 * n + Fraction(1, 2))
    lon = Fraction(360, ni) * (_mod(m, ni) + (XZ1 if newest_odd else XZ0))
    if lon >= 180:
        lon -= 360
    return float(lat), float(lon)


def local(yz, xz, odd, lat_ref, lon_ref, span=360):
    """Locally unambiguous decoding of one message against a reference (span 360 airborne, 90 surface)."""
    YZ, XZ = Fraction(yz, BITS), Fraction(xz, BITS)
    lat_ref, lon_ref = Fraction(lat_ref), Fraction(lon_ref)
    dlat = Fraction(span, 60 - odd)
    j = _floor(lat_ref / dlat) + _floor((lat_ref % dlat) / dlat - YZ + Fraction(1, 2))
    lat = dlat * (j + YZ)
    ni = nl(lat) - odd
    dlon = Fraction(span, ni) if ni > 0 else Fraction(span)
    m = _floor(lon_ref / dlon) + _floor((lon_ref % dlon) / dlon - XZ + Fraction(1, 2))
    lon = dlon * (m + XZ)
    return float(lat), float(lon)


def global_surface(yz0, xz0, yz1, xz1, newest_odd, lat_ref, lon_ref):
    """Surface pair (90-degree zones). The pair gives a latitude in [0, 90) and four longitudes 90 degrees apart;
    the reference picks the hemisphere (lat or lat - 90) and the longitude nearest to it. None when the pair
    straddles an NL boundary."""
    YZ0, XZ0, YZ1, XZ1 = (Fraction(v, BITS) for v in (yz0, xz0, yz1, xz1))
    dlat0, dlat1 = Fraction(90, 60), Fraction(90, 59)
    j = _floor(59 * YZ0 - 60 * YZ1 + Fraction(1, 2))
    lat0 = dlat0 * (_mod(j, 60) + YZ0)
    lat1 = dlat1 * (_mod(j, 59) + YZ1)
    # hemisphere: the candidate nearer the reference
    lat0 = min((lat0, lat0 - 90), key=lambda c: abs(c - Fraction(lat_ref)))
    lat1 = min((lat1, lat1 - 90), key=lambda c: abs(c - Fraction(lat_ref)))
    if nl(lat0) != nl(lat1):
        return None
    lat = lat1 if newest_odd else lat0
    n = nl(lat)
    ni = max(n - 1, 1) if newest_odd else max(n, 1)
    m = _floor(XZ0 * (n - 1) - XZ1 * n + Fraction(1, 2))
    lon = Fraction(90, ni) * (_mod(m, ni) + (XZ1 if newest_odd else XZ0))
    cands = [lon + 90 * k for k in range(4)]
    lon = min(cands, key=lambda c: abs(((c - Fraction(lon_ref)) + 180) % 360 - 180))
    lon = (lon + 180) % 360 - 180
    return float(lat), float(lon)


def grid_lat(z, yz, odd, span=360):
    """The latitude a code yz in zone z stands for: dlat * (z + yz / 2^17)."""
    return float(Fraction(span, 60 - odd) * (z + Fraction(yz, BITS)))


def encode_lat(lat, odd, span=360):
    """Nearest 17-bit YZ code for a latitude (Riddle's encoding: the fraction of the zone, rounded)."""
    dlat = Fraction(span, 60 - odd)
    lat = Fraction(lat)
    return math.floor(BITS * ((lat % dlat) / dlat) + Fraction(1, 2)) % BITS


def encode_lon(lon, rlat, odd, span=360):
    """Nearest 17-bit XZ code for a longitude, in the zones of the latitude the receiver will decode (rlat)."""
    ni = nl(rlat) - odd
    dlon = Fraction(span, ni) if ni > 0 else Fraction(span)
    lon = Fraction(lon)
    return math.floor(BITS * ((lon % dlon) / dlon) + Fraction(1, 2)) % BITS


def grid_neighbours(t, odd, span=360):
    """The two coded latitudes on either side of t (t > 0, not itself on the grid): (below, above), each as
    (zone, yz, lat)."""
    dlat = Fraction(span, 60 - odd)
    q = Fraction(t) / dlat
    z = math.floor(q)
    k = math.floor((q - z) * BITS)
    below = (z, k, float(dlat * (z + Fraction(k, BITS))))
    k2 = k + 1
    z2 = z + k2 // BITS
    k2 %= BITS
    above = (z2, k2, float(dlat * (z2 + Fraction(k2, BITS))))
    return below, above


def snap_lat(lat, odd, span=360):
    """The coded latitude nearest lat: dlat * (z + k / 2^17)."""
    dlat = Fraction(span, 60 - odd)
    q = Fraction(lat) / dlat
    z = math.floor(q)
    k = math.floor((q - z) * BITS + Fraction(1, 2))
    return float(dlat * (z + Fraction(k, BITS)))
