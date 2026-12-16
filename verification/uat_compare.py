"""Field-by-field comparison of the production UAT decoders with the dump978 oracle.

Expected values come only from the oracle row. A discrepancy is either explained by an entry in
verification/adjudications.json (matched by the predicates below, each tied to an entry id) or it is a failure.
"""
import math

import uat as production_uat  # production Python decoder (driver only)
from harness import c_decode_uat

AG_GROUND = 2


def _py_view(r):
    if r is None:
        return None
    return {
        "payload_type": r.payload_type, "qualifier": r.qualifier, "address": r.address,
        "has_pos": r.lat is not None, "lat": r.lat, "lon": r.lon,
        "has_alt": r.alt_ft is not None, "alt_geo": bool(r.alt_geo), "alt_ft": r.alt_ft,
        "has_alt2": r.alt2_ft is not None, "alt2_ft": r.alt2_ft,
        "nic": r.nic, "airground": r.airground,
        "has_gs": r.gs_kt is not None, "gs_kt": r.gs_kt,
        "has_trk": r.track_deg is not None, "track_deg": r.track_deg, "track_type": r.track_type,
        "has_vs": r.vs_fpm is not None, "vs_fpm": r.vs_fpm,
        "has_ms": bool(r.has_ms), "emitter": r.emitter, "callsign": r.callsign, "emergency": r.emergency,
        "nacp": r.nacp, "callsign_is_flight_id": bool(r.callsign_is_flight_id),
    }


def _c_view(r):
    if r is None:
        return None
    return {
        "payload_type": r.payload_type, "qualifier": r.qualifier, "address": r.address,
        "has_pos": bool(r.has_pos), "lat": r.lat, "lon": r.lon,
        "has_alt": bool(r.has_alt), "alt_geo": bool(r.alt_geo), "alt_ft": r.alt_ft,
        "has_alt2": bool(r.has_alt2), "alt2_ft": r.alt2_ft,
        "nic": r.nic, "airground": r.airground,
        "has_gs": bool(r.has_gs), "gs_kt": r.gs_kt,
        "has_trk": bool(r.has_trk), "track_deg": r.track_deg, "track_type": r.track_type,
        "has_vs": bool(r.has_vs), "vs_fpm": r.vs_fpm,
        "has_ms": bool(r.has_ms), "emitter": r.emitter, "callsign": r.callsign.decode().rstrip(),
        "emergency": r.emergency, "nacp": r.nacp, "callsign_is_flight_id": bool(r.callsign_is_flight_id),
    }


def production_views(payload):
    return {"c": _c_view(c_decode_uat(payload)), "python": _py_view(production_uat.decode_mdb(payload))}


def expected_from_oracle(o):
    """What a correct decoder reports, derived from the dump978 row only."""
    e = {"payload_type": o["mdb_type"], "qualifier": o["address_qualifier"], "address": o["address"],
         "has_pos": bool(o["position_valid"]), "nic": o["nic"], "airground": o["airground_state"]}
    if o["position_valid"]:
        e["lat"], e["lon"] = o["lat"], o["lon"]
    e["has_alt"] = o["altitude_type"] != 0
    if e["has_alt"]:
        e["alt_ft"], e["alt_geo"] = o["altitude"], o["altitude_type"] == 2
    ag = o["airground_state"]
    if ag in (0, 1):
        both = bool(o["ns_vel_valid"] and o["ew_vel_valid"])
        e["has_gs"] = both
        if both:
            ns, ew = o["ns_vel"], o["ew_vel"]
            e["gs_kt"] = math.hypot(ns, ew)
            e["has_trk"] = bool(ns or ew)
            if ns or ew:
                e["track_deg"] = math.degrees(math.atan2(ew, ns)) % 360.0
                e["track_type"] = 1
        else:
            e["has_trk"] = False
        e["has_vs"] = o["vert_rate_source"] != 0
        if e["has_vs"]:
            e["vs_fpm"] = o["vert_rate"]
    elif ag == AG_GROUND:
        e["has_gs"] = bool(o["speed_valid"])
        if o["speed_valid"]:
            e["gs_kt"] = float(o["speed"])
        e["has_trk"] = o["track_type"] != 0
        if e["has_trk"]:
            e["track_type"] = o["track_type"]
            e["track_floor"] = o["track"]   # dump978 truncates (raw * 360 / 512) to whole degrees
    else:
        e["has_gs"] = e["has_trk"] = False
    e["has_ms"] = bool(o["has_ms"])
    if o["has_ms"]:
        e["emitter"], e["emergency"], e["nacp"] = o["emitter_category"], o["emergency_status"], o["nac_p"]
        e["callsign"] = o["callsign"].rstrip()
        if o["callsign_type"]:
            e["callsign_is_flight_id"] = o["callsign_type"] == 1
    e["has_alt2"] = bool(o["has_auxsv"]) and o["sec_altitude_type"] != 0
    if e["has_alt2"]:
        e["alt2_ft"] = o["sec_altitude"]
    return e


def diff(expected, got):
    """Names of fields where a production view disagrees with the oracle-derived expectation."""
    if got is None:
        return ["rejected"]
    bad = []
    for key, want in expected.items():
        if key == "track_floor":
            if not got["has_trk"] or math.floor(got["track_deg"] + 1e-9) != want:
                bad.append("track_deg")
        elif isinstance(want, float):
            if got.get(key) is None or not math.isclose(got[key], want, rel_tol=0, abs_tol=1e-9):
                bad.append(key)
        elif got.get(key) != want:
            bad.append(key)
    return bad


# ------------------------------------------------------------------ adjudications (ids in adjudications.json)
def explain(payload, oracle, field):
    """The adjudications.json id that explains this discrepancy, or None."""
    ptype, long = payload[0] >> 3, len(payload) == 34
    if field == "rejected":
        if ptype > 10:
            return "UAT-RESERVED-PAYLOAD-TYPE"
        if long != (ptype != 0):
            return "UAT-LENGTH-TYPE-MISMATCH"
    if field in ("has_pos", "lat", "lon") and oracle["position_valid"]:
        raw_zero = payload[4:9] == b"\0\0\0\0\0" and payload[9] & 0xFE == 0
        if raw_zero and oracle["nic"] != 0:
            return "UAT-ZERO-POSITION-WITH-NIC"
    if field in ("has_gs", "gs_kt") and oracle["airground_state"] == AG_GROUND:
        raw_gs = ((payload[12] & 0x1F) << 6) | (payload[13] >> 2)
        if raw_gs & 0x3FF == 0 and raw_gs:
            return "UAT-GROUND-SPEED-SPARE-BIT"
    if field in ("has_ms", "emitter", "emergency", "nacp", "callsign", "callsign_is_flight_id") and not long:
        return None
    return None
