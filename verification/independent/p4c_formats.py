"""Independent helpers for the pass-4 feature checks (callouts, feeds, flight log), written from the cited
specifications only:

- GDL 90 Data Interface Specification 560-1058-00 Rev A (sources.json "gdl90-icd"): the Ownship Report (3.4)
  has the Traffic Report layout (3.5.1, Table 8) with Message ID 10.
- 1090ES ME fields as published in J. Sun, The 1090 Megahertz Riddle (sources.json "1090-riddle"):
  identification (TC 1-4, 6-bit characters), airborne velocity (TC 19, subtype 1), position flags.
- GPX 1.1 schema (http://www.topografix.com/GPX/1/1/gpx.xsd): element order and simple types of gpxType,
  trkType, trksegType and wptType, as far as the exporter can use them.
- OGC KML 2.2 (OGC 07-147r2): kml:coordinates tuples "lon,lat[,alt]" without spaces inside a tuple,
  longitude kml:angle180, latitude kml:angle90, altitude in metres; a kml:LineString has two or more tuples.
- Distance metric: SPECIFICATION-DECISIONS.md section 6 item 1, great-circle distance by the haversine formula on a
  sphere of radius 3440.065 NM.

Independence rule: no imports from production code (enforced by test_independence.py).
"""
import math
import re
import xml.etree.ElementTree as ET

from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import gdl90_reader as icd

EARTH_NM = 3440.065   # SPECIFICATION-DECISIONS.md section 6: 6371 km
SIDE_MARGIN_NM = 1e-9  # boundary cases closer than this to a limit are skipped (rounding of either side)


# ------------------------------------------------------------------ spherical geometry
def dist_nm(a, b):
    """Haversine (the documented metric)."""
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_NM * math.asin(math.sqrt(h))


def dist_nm_atan2(a, b):
    """The same great-circle distance by the atan2 (Vincenty, sphere) form: a numerical cross-check."""
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.hypot(math.cos(p2) * math.sin(dl), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))
    x = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return EARTH_NM * math.atan2(y, x)


# ------------------------------------------------------------------ exact position grids
# GDL90 latitude/longitude (ICD 3.5.1.3, 24-bit semicircles) and UAT latitude/longitude (dump978 / Decoder-Spec:
# raw * 360 / 2^24) share one grid: n * 360 / 2^24 degrees, exact in binary floating point.
DEG = 360 / (1 << 24)
NM_PER_LAT_CODE = math.radians(DEG) * EARTH_NM


def deg_code(deg):
    return round(deg / DEG)


def code_point(codes):
    return codes[0] * DEG, codes[1] * DEG


def nearest_sides(own_codes, limit_nm, bearing, rows=200):
    """The grid points nearest a distance limit on each side, near a bearing from ownship: for each latitude code
    within `rows` of the limit circle at that bearing, the two longitude codes either side of the circle; of all
    of them, the farthest point inside (distance <= limit) and the nearest point outside (> limit). Points within
    SIDE_MARGIN_NM of the limit are left out (too close to call) and counted.
    Returns ((below codes, distance), (above codes, distance), number left out)."""
    own = code_point(own_codes)
    coslat = math.cos(math.radians(own[0]))
    north = limit_nm * math.cos(math.radians(bearing)) / NM_PER_LAT_CODE
    east_sign = 1 if math.sin(math.radians(bearing)) >= 0 else -1
    best_below, best_above, left_out = None, None, 0
    for i in range(round(north) - rows, round(north) + rows + 1):
        def d(j):
            return dist_nm(own, code_point((own_codes[0] + i, own_codes[1] + east_sign * j)))
        if d(0) > limit_nm:
            continue                                  # this latitude row does not cross the circle
        rest = (limit_nm / NM_PER_LAT_CODE) ** 2 - i * i
        j = max(int(math.sqrt(max(rest, 0)) / coslat), 0)
        while j > 0 and d(j) > limit_nm:
            j -= 1
        while d(j + 1) <= limit_nm:
            j += 1
        for jj in (j, j + 1):
            dist = d(jj)
            codes = (own_codes[0] + i, own_codes[1] + east_sign * jj)
            assert abs(dist - dist_nm_atan2(own, code_point(codes))) < 1e-11, "metric cross-check"
            if abs(dist - limit_nm) < SIDE_MARGIN_NM:
                left_out += 1
            elif dist <= limit_nm and (best_below is None or dist > best_below[1]):
                best_below = (codes, dist)
            elif dist > limit_nm and (best_above is None or dist < best_above[1]):
                best_above = (codes, dist)
    return best_below, best_above, left_out


def airborne_me_codes(yz, xz, odd, feet, tc=11):
    """Airborne position ME with given 17-bit CPR codes (layout as adsb_builder.airborne_position_me)."""
    value = tc << 51 | adsb.altitude_code(feet) << 36 | odd << 34 | (yz & 0x1FFFF) << 17 | (xz & 0x1FFFF)
    return value.to_bytes(7, "big")


def cpr_nearest_sides(own_point, near_point, limit_nm, span=12):
    """For a 1090ES even/odd pair (odd received last, so the odd codes give the position), the odd codes nearest a
    distance limit from own_point on each side: the even codes of near_point and odd YZ and XZ codes within
    `span` of near_point's, decoded with the exact CPR reference decoder (pairs that do not decode are not used).
    Returns ((codes, position, distance) below, (...) above, number left out within SIDE_MARGIN_NM)."""
    yz0, xz0 = adsb.cpr_airborne(*near_point, 0)
    yz1, xz1 = adsb.cpr_airborne(*near_point, 1)
    best_below, best_above, left_out = None, None, 0
    for k in range(-span, span + 1):
        for m in range(-span, span + 1):
            if not (0 <= yz1 + k < 1 << 17 and 0 <= xz1 + m < 1 << 17):
                continue
            pos = cpr.global_airborne(yz0, xz0, yz1 + k, xz1 + m, True)
            if pos is None:
                continue
            row = (((yz0, xz0), (yz1 + k, xz1 + m)), pos, dist_nm(own_point, pos))
            if abs(row[2] - limit_nm) < SIDE_MARGIN_NM:
                left_out += 1
            elif row[2] <= limit_nm and (best_below is None or row[2] > best_below[2]):
                best_below = row
            elif row[2] > limit_nm and (best_above is None or row[2] < best_above[2]):
                best_above = row
    return best_below, best_above, left_out


def bearing_deg(a, b):
    p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                   math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) % 360


def offset(origin, bearing, nm):
    d, b = nm / EARTH_NM, math.radians(bearing)
    p1, l1 = math.radians(origin[0]), math.radians(origin[1])
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


# ------------------------------------------------------------------ GDL90 Ownship Report (ICD 3.4, Table 8)
def semicircle24(deg):
    return round(deg / (180 / (1 << 23))) & 0xFFFFFF


def ownship_report(lat, lon, alt_ft=5000, track=0.0, track_type=1, nic=8, nacp=9, airborne=True,
                   address=0xABCDEF, codes=None):
    """Framed Ownship Report. alt_ft None: altitude code 0xFFF (invalid, ICD 3.5.1.4). track_type: misc bits 1-0
    (0 not valid, 1 true track, 2 magnetic heading, 3 true heading). airborne: misc bit 3. codes: exact signed
    (latitude, longitude) codes instead of lat and lon."""
    lat_code, lon_code = codes if codes is not None else (semicircle24(lat), semicircle24(lon))
    m = bytearray(28)
    m[0] = 10
    m[2:5] = address.to_bytes(3, "big")
    m[5:8], m[8:11] = (lat_code & 0xFFFFFF).to_bytes(3, "big"), (lon_code & 0xFFFFFF).to_bytes(3, "big")
    code = 0xFFF if alt_ft is None else (alt_ft + 1000) // 25
    misc = (0x8 if airborne else 0) | (track_type & 3)
    m[11], m[12] = code >> 4, (code & 0xF) << 4 | misc
    m[13] = (nic & 0xF) << 4 | (nacp & 0xF)
    m[14], m[15], m[16] = 0xFF, 0xF8, 0x00          # horizontal velocity 0xFFF (no data), vertical 0x800 (no data)
    m[17] = round(track * 256 / 360) & 0xFF
    m[19:27] = b"OWN     "
    return icd.stuff(bytes(m))


# ------------------------------------------------------------------ 1090ES ME fields (ME bit 0 = most significant)
def put(value, first, last, field):
    width = last - first + 1
    assert 0 <= field < (1 << width)
    mask = ((1 << width) - 1) << (55 - last)
    return (value & ~mask) | field << (55 - last)


def identification_me_codes(codes, tc=4, ca=0):
    """TC 1-4 identification with eight raw 6-bit character codes (1-26 A-Z, 32 space, 48-57 0-9)."""
    assert len(codes) == 8
    v = put(put(0, 0, 4, tc), 5, 7, ca)
    for i, c in enumerate(codes):
        v = put(v, 8 + 6 * i, 13 + 6 * i, c)
    return v.to_bytes(7, "big")


def chars(text):
    """6-bit codes for A-Z, 0-9 and space."""
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(ord(ch) - 64)
        elif ch == " ":
            out.append(32)
        else:
            assert ch.isdigit(), ch
            out.append(ord(ch))
    return out


def velocity_me(north_kt, east_kt, vr_fpm=None):
    """Airborne velocity TC 19 subtype 1 (subsonic ground speed). Components in whole knots (magnitude + 1 in
    the 10-bit fields; sign bit 1 = west / south); vr_fpm a multiple of 64 or None (field 0: not available).
    north_kt and east_kt None: both velocity fields 0 (no velocity information available)."""
    v = put(put(0, 0, 4, 19), 5, 7, 1)
    if north_kt is not None:
        v = put(v, 13, 13, 1 if east_kt < 0 else 0)
        v = put(v, 14, 23, abs(east_kt) + 1)
        v = put(v, 24, 24, 1 if north_kt < 0 else 0)
        v = put(v, 25, 34, abs(north_kt) + 1)
    v = put(v, 35, 35, 1)                          # vertical rate source: barometric
    if vr_fpm is not None:
        assert vr_fpm % 64 == 0
        v = put(v, 36, 36, 1 if vr_fpm < 0 else 0)
        v = put(v, 37, 45, abs(vr_fpm) // 64 + 1)
    return v.to_bytes(7, "big")


def with_me_bit(me, bit, value):
    return put(int.from_bytes(me, "big"), bit, bit, value).to_bytes(7, "big")


# ------------------------------------------------------------------ XML Schema simple types
DECIMAL = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)\Z")                 # xsd:decimal: no exponent
DOUBLE = re.compile(r"[+-]?((\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?|INF|NaN)\Z")
DATETIME = re.compile(r"-?\d{4,}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?\Z")

GPX_NS = "http://www.topografix.com/GPX/1/1"
KML_NS = "http://www.opengis.net/kml/2.2"
GPX_ORDER = {
    "gpx": ["metadata", "wpt", "rte", "trk", "extensions"],
    "trk": ["name", "cmt", "desc", "src", "link", "number", "type", "extensions", "trkseg"],
    "trkseg": ["trkpt", "extensions"],
    "trkpt": ["ele", "time", "magvar", "geoidheight", "name", "cmt", "desc", "src", "link", "sym", "type", "fix",
              "sat", "hdop", "vdop", "pdop", "ageofdgpsdata", "dgpsid", "extensions"],
}
GPX_REPEATABLE = {"wpt", "rte", "trk", "link", "trkseg", "trkpt"}


def _local(tag, ns):
    prefix = "{" + ns + "}"
    return tag[len(prefix):] if tag.startswith(prefix) else None


def _check_sequence(elem, kind, errors):
    order = GPX_ORDER[kind]
    last, seen = -1, set()
    for child in elem:
        name = _local(child.tag, GPX_NS)
        if name is None or name not in order:
            errors.append(f"{kind}: unexpected child {child.tag}")
            continue
        rank = order.index(name)
        if rank < last:
            errors.append(f"{kind}: {name} out of schema order")
        if name in seen and name not in GPX_REPEATABLE:
            errors.append(f"{kind}: more than one {name}")
        seen.add(name)
        last = rank


def validate_gpx(text):
    """GPX 1.1 schema rules the exporter can break. Returns a list of violations (empty when valid)."""
    errors = []
    root = ET.fromstring(text)
    if root.tag != "{" + GPX_NS + "}gpx":
        return [f"root element {root.tag}"]
    if root.get("version") != "1.1":
        errors.append(f"version {root.get('version')!r}")
    if not root.get("creator"):
        errors.append("creator attribute is required")
    _check_sequence(root, "gpx", errors)
    for trk in root.findall("{%s}trk" % GPX_NS):
        _check_sequence(trk, "trk", errors)
        number = trk.findtext("{%s}number" % GPX_NS)
        if number is not None and not number.isdigit():
            errors.append(f"trk number {number!r}")
        for seg in trk.findall("{%s}trkseg" % GPX_NS):
            _check_sequence(seg, "trkseg", errors)
            for pt in seg.findall("{%s}trkpt" % GPX_NS):
                _check_sequence(pt, "trkpt", errors)
                lat, lon = pt.get("lat"), pt.get("lon")
                if lat is None or not DECIMAL.match(lat) or not -90 <= float(lat) <= 90:
                    errors.append(f"trkpt lat {lat!r} (latitudeType: decimal -90..90)")
                if lon is None or not DECIMAL.match(lon) or not -180 <= float(lon) < 180:
                    errors.append(f"trkpt lon {lon!r} (longitudeType: decimal, -180 <= lon < 180)")
                ele = pt.findtext("{%s}ele" % GPX_NS)
                if ele is not None and not DECIMAL.match(ele.strip()):
                    errors.append(f"ele {ele!r} (xsd:decimal)")
                when = pt.findtext("{%s}time" % GPX_NS)
                if when is not None and not DATETIME.match(when.strip()):
                    errors.append(f"time {when!r} (xsd:dateTime)")
    return errors


def kml_tuples(coordinates_text):
    """kml:coordinates: tuples separated by whitespace, values separated by commas, no spaces inside a tuple."""
    return [t.split(",") for t in coordinates_text.split()]


def validate_kml(text):
    """KML 2.2 rules the exporter can break. Returns (violations, list of (parent tag, tuples))."""
    errors, found = [], []
    root = ET.fromstring(text)
    if root.tag != "{" + KML_NS + "}kml":
        return [f"root element {root.tag}"], found
    parents = {c: p for p in root.iter() for c in p}
    for coords in root.iter("{%s}coordinates" % KML_NS):
        tuples = kml_tuples(coords.text or "")
        parent = parents[coords].tag
        for t in tuples:
            if len(t) not in (2, 3) or not all(DOUBLE.match(v) for v in t):
                errors.append(f"coordinate tuple {','.join(t)!r}")
                continue
            lon, lat = float(t[0]), float(t[1])
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                errors.append(f"coordinate out of range {','.join(t)!r}")
        if parent == "{%s}LineString" % KML_NS and len(tuples) < 2:
            errors.append(f"LineString with {len(tuples)} coordinate tuple(s); KML 2.2 requires two or more")
        found.append((parent, tuples))
    for when in root.iter("{%s}when" % KML_NS):
        if not DATETIME.match((when.text or "").strip()):
            errors.append(f"when {when.text!r} (xsd:dateTime)")
    return errors, found
