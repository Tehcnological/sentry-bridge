"""GDL90 output against the GDL 90 ICD Rev A (verification/vectors/gdl90_icd_rev_a.json).

Expected bytes come from the ICD's own examples and tables; production output is read with the ICD-based
reader in verification/independent/gdl90_reader.py, never with gdl90.py. The C encoder has no direct entry
point, so it is driven end to end: a UAT payload (meaning confirmed by dump978) goes in, and the Traffic
Report that sb_tick emits is compared with the ICD.
"""
import unittest

import harness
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
                self.assertLessEqual(reps[0].nic, 11, (name, code))
                self.assertLessEqual(reps[0].nacp, 11, (name, code))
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
