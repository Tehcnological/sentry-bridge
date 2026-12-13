"""GDL90 output against the GDL 90 ICD Rev A (verification/vectors/gdl90_icd_rev_a.json).

Expected bytes come from the ICD's own examples and tables; production output is read with the ICD-based
reader in verification/independent/gdl90_reader.py, never with gdl90.py. The C encoder has no direct entry
point, so it is driven end to end: a UAT payload (meaning confirmed by dump978) goes in, and the Traffic
Report that sb_tick emits is compared with the ICD.
"""
import math
import random
import unittest
from fractions import Fraction

import pyModeS as pms

import harness
from independent import adsb_builder as adsb
from independent import gdl90_reader as icd
from independent.uat_builder import Payload, pack, signed11

V = harness.vectors("gdl90_icd_rev_a.json")
LSB = 180.0 / (1 << 23)


def hexbytes(text):
    return bytes.fromhex(text.replace(" ", ""))


def code_to_deg(code):
    return (code - (1 << 24) if code & 0x800000 else code) * LSB


def table12_payload(alt_raw=241, vv=0x400 | 2, airground=0, vel_a=signed11(87), vel_b=signed11(87)):
    """UAT input whose dump978 reading is the Table 12 aircraft, with latitude and longitude as the exact
    Table 12 codes (UAT and GDL90 share the 360/2^24 resolution), so no rounding rule is involved."""
    lat_code, lon_code = 0x1FEF15, 0xA88978
    return pack(Payload(mdb_type=1, qualifier=0, address=0xAB4549, lat_raw=lat_code, lon_raw=lon_code,
                        alt_raw=alt_raw, nic=10, airground=airground, vel_a=vel_a, vel_b=vel_b, vv_raw=vv,
                        byte16_low=0x8, emitter=1, callsign="N825V", nacp=9, capability_flags=0x02))


def table12_payload_with(**changes):
    fields = dict(mdb_type=1, qualifier=0, address=0xAB4549, lat_raw=0x1FEF15, lon_raw=0xA88978, alt_raw=241, nic=10,
                  airground=0, vel_a=signed11(87), vel_b=signed11(87), vv_raw=0x402, byte16_low=0x8, emitter=1,
                  callsign="N825V", nacp=9, capability_flags=0x02)
    fields.update(changes)
    return pack(Payload(**fields))


def run_bridges(payload, now=100.0):
    out = {}
    for name, b in harness.both_bridges().items():
        b.feed(harness.sentry_uat_datagram(payload), harness.SENTRY, now)
        out[name] = harness.reports(b.tick(now + 0.5))
    return out


class TestReaderAgainstIcdExamples(unittest.TestCase):
    """The independent reader must reproduce the ICD's own worked examples before it judges anything."""

    def test_heartbeat_example(self):
        msg, = icd.messages(hexbytes(V["framing"]["heartbeat_example"]["stream"]))
        hb = icd.heartbeat(msg)
        self.assertTrue(hb.gps_pos_valid and hb.uat_initialized and hb.utc_ok)
        self.assertEqual(hb.timestamp_s, 0xD0DB)

    def test_byte_stuffing_examples(self):
        a, b, c = V["framing"]["byte_stuffing_examples"]["cases"]
        self.assertTrue(icd.stuff(hexbytes(a["clear_prefix"]) + b"\x00").startswith(hexbytes(a["stuffed_prefix"])))
        self.assertTrue(icd.stuff(hexbytes(b["clear_prefix"]) + b"\x00").startswith(hexbytes(b["stuffed_prefix"])))
        # find a message whose FCS is 0x7E7D (sent 7D 7E, least significant byte first)
        msg = next(bytes([0x50, i, j]) for i in range(256) for j in range(256) if icd.fcs(bytes([0x50, i, j])) == 0x7E7D)
        self.assertTrue(icd.stuff(msg).endswith(hexbytes(c["stuffed_suffix"])))

    def test_message_count_example(self):
        e = V["heartbeat"]["message_counts_example"]
        msg = bytes([0, 0x81, 0x01, 0, 0, int(e["byte6"], 16), int(e["byte7"], 16)])
        hb = icd.heartbeat(msg)
        self.assertEqual((hb.uplink_count, hb.basic_long_count), (e["uplink"], e["basic_long"]))

    def test_table12_example(self):
        r = icd.report(hexbytes(V["traffic_report_example"]["message"]))
        s = V["traffic_report_example"]["stated"]
        self.assertEqual((r.alert_status, r.address), (0, int(s["address_hex"], 16)))
        self.assertEqual(r.address, int(s["address_octal"], 8))
        self.assertLess(abs(r.lat - s["latitude"]), LSB)
        self.assertLess(abs(r.lon - s["longitude"]), LSB)
        self.assertEqual((r.altitude_ft, r.airborne, r.track_kind), (s["altitude_ft"], True, "true track"))
        self.assertEqual((r.nic, r.nacp, r.hvel_kt, r.track_deg, r.vvel_fpm), (10, 9, 123, 45.0, 64))
        self.assertEqual((r.emitter, r.callsign, r.emergency), (1, s["callsign"], 0))

    def test_value_examples(self):
        for case in V["altitude_examples"]["cases"]:
            code, msg = int(case["code"], 16), bytearray(28)
            msg[0], msg[11], msg[12] = 20, code >> 4, (code & 0xF) << 4
            self.assertEqual(icd.report(bytes(msg)).altitude_ft, case["feet"])
        vv_defined = {c["code"]: c["fpm"] for c in V["vertical_velocity_examples"]["cases"] if not isinstance(c["fpm"], str)}
        for code, fpm in vv_defined.items():
            v = int(code, 16)
            msg = bytearray(28)
            msg[0], msg[15], msg[16] = 20, v >> 8, v & 0xFF
            self.assertEqual(icd.report(bytes(msg)).vvel_fpm, fpm, code)


class TestPythonEncoderAgainstIcd(unittest.TestCase):
    """gdl90.encode_report and gdl90.frame (production) against ICD bytes."""

    def encode(self, **kw):
        import gdl90
        fields = dict(address=0xAB4549, lat=code_to_deg(0x1FEF15), lon=code_to_deg(0xA88978), alt_ft=5000,
                      airborne=True, nic=10, nacp=9, gs_kt=123, vs_fpm=64, track_deg=45.0, track_type=1,
                      emitter=1, callsign="N825V")
        fields.update(kw)
        msg, = icd.messages(gdl90.encode_report(gdl90.Report(**fields)))
        return msg

    def test_table12_byte_for_byte(self):
        self.assertEqual(self.encode().hex(" ").upper(), V["traffic_report_example"]["message"])

    def test_stated_decimal_position_is_within_one_code(self):
        """Adjudication GDL90-LATLON-ROUNDING: from the stated decimals the ICD example truncates; production
        rounds. Every other byte must match exactly; latitude and longitude within one code."""
        s = V["traffic_report_example"]["stated"]
        got, want = self.encode(lat=s["latitude"], lon=s["longitude"]), hexbytes(V["traffic_report_example"]["message"])
        self.assertEqual(got[:5] + got[11:], want[:5] + want[11:])
        for lo, hi in ((5, 8), (8, 11)):
            self.assertLessEqual(abs(int.from_bytes(got[lo:hi], "big") - int.from_bytes(want[lo:hi], "big")), 1)

    def test_position_examples(self):
        for case in V["latitude_longitude_examples"]["cases"]:
            deg = {"+LSB": LSB, "-LSB": -LSB, "180-LSB": 180 - LSB}.get(case["degrees"], case["degrees"])
            msg = self.encode(lat=deg if abs(deg) <= 90 else 0.0, lon=deg)
            self.assertEqual(msg[8:11].hex().upper(), case["code"], case)
            if abs(deg) <= 90:
                self.assertEqual(msg[5:8].hex().upper(), case["code"], case)

    def test_altitude_examples(self):
        for case in V["altitude_examples"]["cases"]:
            r = icd.report(self.encode(alt_ft=case["feet"]))
            self.assertEqual(f"{r.alt_code:03X}", case["code"], case)

    def test_vertical_velocity_examples(self):
        values = {0: "000", 64: "001", -64: "FFF", 32576: "1FD", 40000: "1FE", -32576: "E03", -40000: "E02", None: "800"}
        for fpm, code in values.items():
            self.assertEqual(f"{icd.report(self.encode(vs_fpm=fpm)).vvel_code:03X}", code, fpm)

    def test_horizontal_velocity_limits(self):
        v = V["horizontal_velocity"]
        self.assertEqual(f"{icd.report(self.encode(gs_kt=None)).hvel_code:03X}", v["unavailable_code"])
        for kt in (v["hold_from_kt"], 5000):
            self.assertEqual(f"{icd.report(self.encode(gs_kt=kt)).hvel_code:03X}", v["hold_code"])

    def test_track_north_and_south(self):
        self.assertEqual(icd.report(self.encode(track_deg=0.0)).track_code, V["track"]["north_code"])
        self.assertEqual(icd.report(self.encode(track_deg=180.0)).track_code, V["track"]["south_code"])

    def test_no_position_zeroes_latitude_longitude_and_nic(self):
        r = icd.report(self.encode(lat=None, lon=None))
        self.assertEqual((r.lat_code, r.lon_code, r.nic), (0, 0, 0))
        self.assertFalse(r.position_valid)

    def test_callsign_characters(self):
        r = icd.report(self.encode(callsign="n825-v"))
        self.assertTrue(icd.callsign_is_valid(r.callsign_raw), r.callsign_raw)

    def test_heartbeat_and_framing(self):
        import gdl90
        stream = hexbytes(V["framing"]["heartbeat_example"]["stream"])
        self.assertEqual(gdl90.frame(stream[1:-3]), stream)
        hb = icd.heartbeat(icd.messages(gdl90.encode_heartbeat(True, 0x10005))[0])
        self.assertEqual((hb.timestamp_s, hb.gps_pos_valid, hb.utc_ok, hb.uat_initialized), (0x10005, True, True, True))


class TestBridgesAgainstIcd(unittest.TestCase):
    """Python reference and C core, end to end from a UAT input to the Traffic Report they emit."""

    def test_input_is_the_table12_aircraft_per_dump978(self):
        o, = harness.dump978([table12_payload()])
        self.assertEqual((o["address"], o["altitude"], o["altitude_type"], o["nic"], o["nac_p"]), (0xAB4549, 5000, 1, 10, 9))
        self.assertEqual((o["ns_vel"], o["ew_vel"], o["vert_rate"], o["emitter_category"], o["callsign"]), (87, 87, 64, 1, "N825V"))

    def test_table12_byte_for_byte(self):
        want = hexbytes(V["traffic_report_example"]["message"])
        for name, reps in run_bridges(table12_payload()).items():
            self.assertEqual(len(reps), 1, name)
            r = reps[0]
            got = bytes([20, r.alert_status << 4 | r.address_type]) + r.address.to_bytes(3, "big")
            self.assertEqual(r.message_id, 20, name)
            self.assertEqual(got, want[:5], name)
            for field, lo, hi in (("lat", 5, 8), ("lon", 8, 11)):
                self.assertEqual(getattr(r, f"{field}_code"), int.from_bytes(want[lo:hi], "big"), (name, field))
            self.assertEqual((r.alt_code, r.misc, r.nic, r.nacp), (0x0F0, 0x9, 10, 9), name)
            self.assertEqual((r.hvel_code, r.vvel_code, r.track_code, r.emitter), (0x07B, 0x001, 0x20, 1), name)
            self.assertEqual((r.callsign_raw, r.emergency, r.spare), (b"N825V   ", 0, 0), name)

    def test_altitude_examples_end_to_end(self):
        # UAT altitude code n means (n - 1) * 25 - 1000 ft (confirmed per input by dump978 below)
        for case in V["altitude_examples"]["cases"]:
            raw = 0 if case["feet"] is None else (case["feet"] + 1000) // 25 + 1
            o, = harness.dump978([table12_payload(alt_raw=raw)])
            self.assertEqual(o["altitude"] if o["altitude_type"] else None, case["feet"])
            for name, reps in run_bridges(table12_payload(alt_raw=raw)).items():
                self.assertEqual(f"{reps[0].alt_code:03X}", case["code"], (name, case))

    def test_vertical_velocity_end_to_end(self):
        def vv(fpm64):   # vertical rate code: 0x400 barometric source, 0x200 sign, magnitude + 1
            return 0x400 | signed11(fpm64, sign_bit=0x200)
        for code, fpm in ((vv(0), 0), (vv(-1), -64), (vv(509), 32576), (vv(-509), -32576), (0, None)):
            o, = harness.dump978([table12_payload(vv=code)])
            self.assertEqual(o["vert_rate"] if o["vert_rate_source"] else None, fpm)
            want = 0x800 if fpm is None else (fpm // 64) & 0xFFF
            for name, reps in run_bridges(table12_payload(vv=code)).items():
                self.assertEqual(reps[0].vvel_code, want, (name, fpm))

    def test_ground_state_sets_on_ground_and_track(self):
        # on ground: speed code 21 (20 kt), true heading type 3 with angle code 300 (300 * 360 / 512 degrees)
        payload = table12_payload(airground=2, vel_a=21, vel_b=(3 << 9) | 300)
        o, = harness.dump978([payload])
        self.assertEqual((o["airground_state"], o["speed"], o["track_type"]), (2, 20, 3))
        for name, reps in run_bridges(payload).items():
            r = reps[0]
            self.assertFalse(r.airborne, name)
            self.assertEqual(r.track_kind, "true heading", name)
            self.assertEqual(r.hvel_code, 20, name)
            self.assertLessEqual(abs(r.track_deg - 300 * 360 / 512), 360 / 512, name)

    def test_reserved_integrity_codes_never_reach_the_efb(self):
        # ICD Table 10: NIC and NACp 12-15 are unused. UAT carries 4-bit fields, so a source can send them.
        for code in range(12, 16):
            p = pack(Payload(mdb_type=1, address=0xAB4549, lat_raw=0x1FEF15, lon_raw=0xA88978, alt_raw=241,
                             nic=code, airground=0, vel_a=signed11(87), vel_b=signed11(87), vv_raw=0x402,
                             emitter=1, callsign="N825V", nacp=code))
            o, = harness.dump978([p])
            self.assertEqual((o["nic"], o["nac_p"]), (code, code))
            for name, reps in run_bridges(p).items():
                self.assertEqual(len(reps), 1, (name, code))
                # sent as 0, "unknown" (owner-approved fix e47b2fe); any other value would claim a containment bound
                self.assertEqual((reps[0].nic, reps[0].nacp), (0, 0), (name, code))
                self.assertTrue(reps[0].position_valid, (name, code))

    def test_reserved_emergency_code_never_reaches_the_efb(self):
        # ICD 3.5.1.12: emergency/priority 0-6 defined, 7-15 reserved; UAT carries 3 bits, so 7 can arrive.
        for code in range(8):
            p = table12_payload_with(emergency=code)
            o, = harness.dump978([p])
            self.assertEqual(o["emergency_status"], code)
            for name, reps in run_bridges(p).items():
                self.assertEqual(reps[0].emergency, code if code <= 6 else 0, (name, code))

    def test_every_output_frame_is_well_formed(self):
        for name, b in harness.both_bridges().items():
            for t in range(5):
                b.feed(harness.sentry_uat_datagram(table12_payload()), harness.SENTRY, 100.0 + t)
                for r in harness.reports(b.tick(100.5 + t)):
                    self.assertTrue(icd.callsign_is_valid(r.callsign_raw), name)
                    self.assertLessEqual(r.nic, 11, name)
                    self.assertLessEqual(r.nacp, 11, name)
                    self.assertLessEqual(r.emitter, 39, name)


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------------ coordinate quantization
# Section 3.5.1.3 defines latitude and longitude as 24-bit two's complement semicircles (LSB 180/2^23 degrees,
# "approximately 2.14577e-5 degrees") with no rounding rule; the worked example (3.5.2) truncates toward zero.
# Owner decision 2026-12-11: keep round-to-nearest provisionally (adjudication GDL90-LATLON-ROUNDING). These
# checks hold every encoder to the nearest code, computed here with exact rational arithmetic: an error of at
# most half a code, ties to either neighbour, longitude compared modulo 360 degrees.
LSB_EXACT = Fraction(180, 1 << 23)


def nearest_codes(deg):
    """Every 24-bit code at the minimum angular distance from deg (two at an exact tie)."""
    units = Fraction(deg) / LSB_EXACT
    lo = units.numerator // units.denominator
    cands = {lo: units - lo, lo + 1: lo + 1 - units}
    best = min(cands.values())
    return {k & 0xFFFFFF for k, d in cands.items() if d == best}


def angular_error_codes(code, deg, modulo):
    signed = code - (1 << 24) if code & 0x800000 else code
    err = Fraction(deg) / LSB_EXACT - signed
    if modulo:
        err = (err + (1 << 23)) % (1 << 24) - (1 << 23)
    return abs(err)


BOUNDARY_DEGREES = [
    0.0, float(LSB_EXACT / 4), -float(LSB_EXACT / 4), float(LSB_EXACT * 3 / 4), -float(LSB_EXACT * 3 / 4),
    float(LSB_EXACT / 2), -float(LSB_EXACT / 2), float(LSB_EXACT * 3 / 2), -float(LSB_EXACT * 3 / 2),
    45.0, -45.0, 90.0, -90.0, 90.0 - float(LSB_EXACT / 4), -90.0 + float(LSB_EXACT / 4),
    44.90708, -44.90708, 33.4342, -111.9876, 1e-9, -1e-9,
]
BOUNDARY_LONGITUDES = BOUNDARY_DEGREES + [
    -180.0, 180.0 - float(LSB_EXACT), 180.0 - float(LSB_EXACT / 4), 180.0 - float(LSB_EXACT * 3 / 4),
    -180.0 + float(LSB_EXACT / 4), -122.99488, 122.99488, 179.9999999, -179.9999999,
]


class TestBridgeFieldLimitsEndToEnd(unittest.TestCase):
    """Field limits of a Traffic Report from both bridges, for inputs that reach them: horizontal velocity holds
    at the hold code (vectors: horizontal_velocity) for a UAT supersonic aircraft faster than it; the call sign
    holds only '0'-'9', 'A'-'Z' and space (3.5.1.11) when a 1090ES identification carries the '#' of an
    unavailable character, and keeps every letter and digit in order."""

    def test_supersonic_uat_speed_holds_at_the_hold_code(self):
        v = V["horizontal_velocity"]
        for i, (north, east) in enumerate(((1000, 1000), (1000, 0), (-700, 900))):
            payload = pack(Payload(mdb_type=1, address=0xD20000 + i, lat_raw=0x1FEF15, lon_raw=0xA88978, alt_raw=241,
                                   nic=8, airground=1, vel_a=signed11(north), vel_b=signed11(east), vv_raw=0,
                                   emitter=1, callsign="FAST", nacp=9))
            o, = harness.dump978([payload])
            kt = math.hypot(o["ns_vel"], o["ew_vel"])
            want = v["hold_code"] if kt >= v["hold_from_kt"] else f"{round(kt):03X}"
            for name, b in harness.both_bridges().items():
                b.feed(harness.sentry_uat_datagram(payload), harness.SENTRY, 10.0)
                r, = [r for r in harness.reports(b.tick(10.5)) if r.address == 0xD20000 + i]
                self.assertEqual(f"{r.hvel_code:03X}", want, (name, north, east, kt))

    def test_unavailable_callsign_characters_never_reach_the_efb(self):
        """Changed in the closure phase (open item O2): the target is placed by an even/odd position pair, since
        one position message no longer places a new 1090ES target against a reference."""
        for i, cs in enumerate(("AB#CD#12", "#N825V##", "########", "A1B2C3D4")):
            want = "".join(c for c in cs if c.isalnum())
            for name, b in harness.both_bridges(ref=(44.9, -123.0)).items():
                icao = 0xD30000 + i
                ident = harness.sentry_modes_datagram(adsb.df17(icao, adsb.identification_me(4, 1, cs)))
                b.feed(ident, harness.SENTRY, 10.0)
                for odd in (1, 0):
                    pos = harness.sentry_modes_datagram(adsb.df17(icao, adsb.airborne_position_me(44.9, -123.0, 5000, odd)))
                    b.feed(pos, harness.SENTRY, 10.1)
                r, = [r for r in harness.reports(b.tick(10.5)) if r.address == icao]
                self.assertTrue(icd.callsign_is_valid(r.callsign_raw), (name, cs, r.callsign_raw))
                self.assertEqual(r.callsign_raw.decode().rstrip(" "), want, (name, cs))


class TestTrackQuantization(unittest.TestCase):
    """ICD 3.5.1.8: track or heading is an 8-bit angular weighted binary, 360/256 degrees per code. As for
    latitude and longitude (SPECIFICATION-DECISIONS.md section 1), no rounding rule is stated; the decision
    applied is the nearest code, so every encoder is within half a code. Expected codes come from exact
    rational arithmetic; values within 1e-6 of a half code are skipped (either neighbour)."""

    LSB = Fraction(360, 256)

    def nearest(self, deg):
        q = Fraction(deg) % 360 / self.LSB
        lo = math.floor(q)
        if abs((q - lo) - Fraction(1, 2)) < Fraction(1, 10**6):
            return None
        return (lo + (1 if q - lo > Fraction(1, 2) else 0)) % 256

    def test_python_encoder(self):
        import gdl90
        for k in (0, 1, 63, 64, 127, 128, 255):
            for frac in (0, 0.2, 0.49, 0.51, 0.8):
                deg = float((k + Fraction(frac)) * self.LSB)
                want = self.nearest(deg)
                msg, = icd.messages(gdl90.encode_report(gdl90.Report(address=1, lat=40.0, lon=-100.0, alt_ft=5000,
                                                                     track_deg=deg, track_type=1)))
                self.assertEqual(icd.report(msg).track_code, want, deg)

    def test_both_bridges_end_to_end(self):
        """UAT airborne velocity: the true track is atan2(east, north) of the reported components."""
        rng = random.Random(20261212)
        cases = [(rng.randint(-600, 600), rng.randint(-600, 600)) for _ in range(120)] + [(1, 0), (0, 1), (-1, 0), (1, -1)]
        for i, (north, east) in enumerate(cases):
            if north == east == 0:
                continue
            payload = pack(Payload(mdb_type=1, address=0xD10000 + i, lat_raw=0x1FEF15, lon_raw=0xA88978, alt_raw=241,
                                   nic=8, airground=0, vel_a=signed11(north), vel_b=signed11(east), vv_raw=0,
                                   emitter=1, callsign="TRK", nacp=9))
            o, = harness.dump978([payload])
            deg = math.degrees(math.atan2(o["ew_vel"], o["ns_vel"])) % 360
            q = deg / 1.40625
            if abs(q - math.floor(q) - 0.5) < 1e-6:
                continue
            want = round(q) % 256
            for name, b in harness.both_bridges().items():
                b.feed(harness.sentry_uat_datagram(payload), harness.SENTRY, 10.0)
                r, = [r for r in harness.reports(b.tick(10.5)) if r.address == 0xD10000 + i]
                self.assertEqual(r.track_code, want, (name, north, east, deg))


class TestCoordinateQuantization(unittest.TestCase):
    def encode(self, lat, lon):
        import gdl90
        msg, = icd.messages(gdl90.encode_report(gdl90.Report(
            address=0xABCDEF, lat=lat, lon=lon, alt_ft=5000, airborne=True, nic=8, nacp=8, gs_kt=100, vs_fpm=0,
            track_deg=0.0, track_type=1, emitter=1, callsign="TEST")))
        return icd.report(msg)

    def test_self_check_of_the_expected_codes(self):
        """The rational arithmetic above, on values whose code the ICD states (3.5.1.3 examples)."""
        self.assertEqual(nearest_codes(45.0), {0x200000})
        self.assertEqual(nearest_codes(-45.0), {0xE00000})
        self.assertEqual(nearest_codes(-180.0), {0x800000})
        self.assertEqual(nearest_codes(180 - float(LSB_EXACT)), {0x7FFFFF})
        self.assertEqual(nearest_codes(-float(LSB_EXACT)), {0xFFFFFF})
        self.assertEqual(nearest_codes(float(LSB_EXACT / 2)), {0, 1})
        self.assertEqual(nearest_codes(44.90708), {0x1FEF16})   # the example's 0x1FEF15 is truncation

    def test_python_encoder_takes_the_nearest_code(self):
        bad = []
        for deg in BOUNDARY_DEGREES:
            r = self.encode(deg, 0.0)
            if r.lat_code not in nearest_codes(deg):
                bad.append(("lat", deg, hex(r.lat_code), sorted(map(hex, nearest_codes(deg)))))
        for deg in BOUNDARY_LONGITUDES:
            r = self.encode(0.0, deg)
            if angular_error_codes(r.lon_code, deg, modulo=True) > Fraction(1, 2):
                bad.append(("lon", deg, hex(r.lon_code), sorted(map(hex, nearest_codes(deg)))))
        self.assertEqual(bad, [])

    def test_bridges_report_cpr_positions_to_the_nearest_code(self):
        """Arbitrary positions through the 1090ES path of both bridges: pyModeS decodes the built CPR pair
        (independent of both implementations), and the reported code must be within half a code of it."""
        rng = random.Random(20261211)
        cases = [(rng.uniform(-80, 80), rng.uniform(-180, 180)) for _ in range(150)]
        cases += [(0.0001, 179.9999), (-0.0001, -179.9999), (85.0, 0.00001), (-85.0, -0.00001)]
        for name in ("python", "c"):
            bad = []
            for i, (lat, lon) in enumerate(cases):
                icao = 0xC00000 + i
                even, odd = (adsb.df17(icao, adsb.airborne_position_me(lat, lon, 4500, o)) for o in (0, 1))
                truth = pms.adsb.position(even.hex(), odd.hex(), 0, 1)
                b = harness.both_bridges()[name]
                b.feed(harness.sentry_modes_datagram(even), harness.SENTRY, 10.0)
                b.feed(harness.sentry_modes_datagram(odd), harness.SENTRY, 10.1)
                reps = [r for r in harness.reports(b.tick(11.0)) if r.address == icao]
                if truth is None or len(reps) != 1:
                    bad.append((i, lat, lon, truth, len(reps)))
                    continue
                r = reps[0]
                e_lat = angular_error_codes(r.lat_code, truth[0], modulo=False)
                e_lon = angular_error_codes(r.lon_code, truth[1], modulo=True)
                if max(e_lat, e_lon) > Fraction(1, 2) + Fraction(1, 10**6):
                    bad.append((i, truth, float(e_lat), float(e_lon)))
            self.assertEqual(bad, [], name)


class TestPythonHeartbeatAndDecoder(unittest.TestCase):
    """gdl90.encode_heartbeat and the decoders bridge.py uses for the Sentry's own GDL90 output, against the
    ICD (sections 3.1 and 3.5) and the ICD-based reader."""

    def test_heartbeat_fields(self):
        import gdl90
        for gps in (True, False):
            for uat in (True, False):
                for ts in (0, 1, 0xFFFF, 0x10000, 0x10005, 86399):
                    hb = icd.heartbeat(icd.messages(gdl90.encode_heartbeat(gps, ts, uat))[0])
                    self.assertEqual((hb.gps_pos_valid, hb.uat_initialized, hb.timestamp_s), (gps, uat, ts))
                    self.assertTrue(hb.utc_ok)
                    self.assertFalse(hb.maint_required or hb.ident or hb.gps_batt_low or hb.addr_type_talkback)
                    # the encoder is given no message counts, so it must not report any (3.1.4)
                    self.assertEqual((hb.uplink_count, hb.basic_long_count), (0, 0))
        # seconds since UTC midnight (3.1.3)
        hb = icd.heartbeat(icd.messages(gdl90.encode_heartbeat(True, 86400 * 3 + 0x10007))[0])
        self.assertEqual(hb.timestamp_s, 0x10007)

    def test_heartbeat_decoder(self):
        import gdl90
        msg = icd.messages(hexbytes(V["framing"]["heartbeat_example"]["stream"]))[0]
        for m in (msg, bytes([0, 0x81, 0xC1, 0x34, 0x12, 0, 0]), bytes([0, 0x48, 0x80, 0xFF, 0xFF, 0, 0])):
            want, got = icd.heartbeat(m), gdl90.decode_heartbeat(m)
            self.assertEqual((got["gps_pos_valid"], got["maint_req"], got["gps_batt_low"], got["uat_initialized"],
                              got["utc_ok"], got["timestamp_s"]),
                             (want.gps_pos_valid, want.maint_required, want.gps_batt_low, want.uat_initialized,
                              want.utc_ok, want.timestamp_s), m.hex())

    def test_report_decoder_on_table12(self):
        import gdl90
        s = V["traffic_report_example"]["stated"]
        r = gdl90.decode_report(hexbytes(V["traffic_report_example"]["message"]))
        self.assertEqual((r.address, r.alt_ft, r.airborne, r.nic, r.nacp, r.gs_kt, r.vs_fpm, r.emitter, r.callsign,
                          r.emergency, r.track_type, r.alert, r.addr_type),
                         (int(s["address_hex"], 16), s["altitude_ft"], s["airborne"], s["nic"], s["nacp"],
                          s["horizontal_velocity_kt"], s["vertical_velocity_fpm"], 1, s["callsign"], s["emergency"], 1, 0, 0))
        self.assertLess(abs(r.lat - s["latitude"]), 2 * LSB)
        self.assertLess(abs(r.lon - s["longitude"]), 2 * LSB)
        self.assertAlmostEqual(r.track_deg, s["track_deg"], delta=360 / 256)

    def test_report_decoder_last_bytes(self):
        """An eight-character call sign (bytes 20-27) and the emergency code (byte 28 high nibble)."""
        import gdl90
        m = bytearray(hexbytes(V["traffic_report_example"]["message"]))
        m[19:27] = b"ABCD1234"
        m[27] = 0x30
        r, ref = gdl90.decode_report(bytes(m)), icd.report(bytes(m))
        self.assertEqual((r.callsign, r.emergency), ("ABCD1234", 3))
        self.assertEqual((ref.callsign_raw, ref.emergency), (b"ABCD1234", 3))

    def test_one_missing_coordinate_is_no_position(self):
        """3.5.1.3: a target with no valid position has latitude, longitude and NIC all zero."""
        enc = TestPythonEncoderAgainstIcd.encode
        for lat, lon in ((None, 10.0), (10.0, None)):
            r = icd.report(enc(self, lat=lat, lon=lon))
            self.assertEqual((r.lat_code, r.lon_code, r.nic), (0, 0, 0), (lat, lon))

    def test_no_track_is_track_type_zero_end_to_end(self):
        """Table 9: misc tt = 0 when track/heading is not valid. A 1090ES target with a position and no
        velocity message has no track."""
        even, odd = (adsb.df17(0xC0FFEE, adsb.airborne_position_me(33.5, -112.0, 4500, o)) for o in (0, 1))
        for name, b in harness.both_bridges().items():
            b.feed(harness.sentry_modes_datagram(even), harness.SENTRY, 10.0)
            b.feed(harness.sentry_modes_datagram(odd), harness.SENTRY, 10.1)
            r, = [r for r in harness.reports(b.tick(11.0)) if r.address == 0xC0FFEE]
            self.assertEqual((r.misc & 3, r.track_code), (0, 0), name)

    def test_positions_near_the_poles_and_antimeridian_end_to_end(self):
        """Latitudes up to +/-90 and longitudes up to +/-180 are valid (3.5.1.3); pyModeS gives the truth."""
        for name in ("python", "c"):
            for i, (lat, lon) in enumerate(((89.3, 20.0), (-89.3, -20.0), (10.0, 179.6), (-10.0, -179.6))):
                b = harness.both_bridges()[name]
                icao = 0xC1C100 + i
                even, odd = (adsb.df17(icao, adsb.airborne_position_me(lat, lon, 4500, o)) for o in (0, 1))
                truth = pms.adsb.position(even.hex(), odd.hex(), 0, 1)
                b.feed(harness.sentry_modes_datagram(even), harness.SENTRY, 10.0)
                b.feed(harness.sentry_modes_datagram(odd), harness.SENTRY, 10.1)
                reps = [r for r in harness.reports(b.tick(11.0)) if r.address == icao]
                self.assertEqual(len(reps), 1, (name, lat, lon))
                self.assertLessEqual(angular_error_codes(reps[0].lat_code, truth[0], False), Fraction(1, 2) + Fraction(1, 10**6))
                self.assertLessEqual(angular_error_codes(reps[0].lon_code, truth[1], True), Fraction(1, 2) + Fraction(1, 10**6))


class TestPythonEncoderFieldLimits(unittest.TestCase):
    """gdl90.encode_report and decode_report at the edges of their fields (ICD 3.5.1)."""

    def encode(self, **kw):
        return TestPythonEncoderAgainstIcd.encode(self, **kw)

    def test_highest_defined_integrity_and_emergency_codes_pass_unchanged(self):
        for nic, nacp in ((11, 11), (11, 0), (0, 11), (1, 1)):
            r = icd.report(self.encode(nic=nic, nacp=nacp))
            self.assertEqual((r.nic, r.nacp), (nic, nacp))
        for code in range(16):
            self.assertEqual(icd.report(self.encode(emergency=code)).emergency, code if code <= 6 else 0, code)
        for code in range(12, 16):
            self.assertEqual((icd.report(self.encode(nic=code, nacp=code)).nic,
                              icd.report(self.encode(nic=code, nacp=code)).nacp), (0, 0), code)

    def test_alert_and_address_type_nibbles(self):
        import gdl90
        for alert, at in ((1, 0), (0, 2), (1, 3), (1, 5)):
            m = self.encode(alert=alert, addr_type=at)
            r = icd.report(m)
            self.assertEqual((r.alert_status, r.address_type, r.address), (alert, at, 0xAB4549))
            d = gdl90.decode_report(m)
            self.assertEqual((d.alert, d.addr_type, d.address), (alert, at, 0xAB4549))

    def test_altitude_takes_the_nearest_25_ft_code(self):
        """3.5.1.4: 25 ft resolution, offset 1,000 ft; between codes the nearest (the rounding decision of
        SPECIFICATION-DECISIONS.md section 1 applied to altitude)."""
        for feet in (5012, 5013, 4987, 4988, -1000, -988, 101337, 0, 24):
            code = icd.report(self.encode(alt_ft=feet)).alt_code
            self.assertLessEqual(abs(code * 25 - 1000 - feet), 12.5, feet)

    def test_callsign_is_eight_characters_and_the_message_28_bytes(self):
        for cs in ("ABCDEFGHIJ", "N825V", "", "ab-cd efgh 12"):
            m = self.encode(callsign=cs)
            self.assertEqual(len(m), 28, cs)
            r = icd.report(m)
            want = "".join(c for c in cs.upper() if c.isalnum())[:8]
            self.assertEqual(r.callsign_raw, want.ljust(8).encode(), cs)

    def test_decoder_rejects_a_short_report(self):
        import gdl90
        with self.assertRaises(ValueError):
            gdl90.decode_report(hexbytes(V["traffic_report_example"]["message"])[:27])

    def test_entropy_is_shannon_entropy_in_bits(self):
        """gdl90.entropy (capture.py's encrypted-payload diagnostic): H = -sum p log2 p over byte values."""
        import gdl90
        for data, want in ((b"", 0.0), (b"aaaa", 0.0), (b"ab", 1.0), (b"aabb", 1.0), (bytes(range(256)), 8.0),
                           (b"aaab", -(0.75 * math.log2(0.75) + 0.25 * math.log2(0.25)))):
            self.assertAlmostEqual(gdl90.entropy(data), want, places=12, msg=data[:8])
