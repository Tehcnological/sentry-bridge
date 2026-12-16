"""Independent 1090ES evidence.

1. Emitter category: every TC 1-4 / CA 0-7 combination, expected GDL90 code from EASA CS-ACNS Table 13 and the
   GDL90 ICD Table 11 (verification/vectors/adsb_emitter_categories.json), through the C decoder API and end to
   end through both bridges, read back with the ICD reader.
2. The production C decoder against pyModeS, message by message, on every DF17/18 message of the sanitized
   recording and on built messages. (bridge.py decodes 1090ES with pyModeS itself, so the parity tests already
   compare C with pyModeS through the bridge; this checks the C decoder directly, field by field.)
"""
import gzip
import unittest

import pyModeS as pms

import harness
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import gdl90_reader as icd

EMITTER = {(m["tc"], m["ca"]): m["gdl90"] for m in harness.vectors("adsb_emitter_categories.json")["mapping"]}
ORIGIN = (33.5, -112.0)


def identification(icao, tc, ca, callsign="TEST1"):
    return adsb.df17(icao, adsb.identification_me(tc, ca, callsign))


def positions(icao, lat, lon, feet):
    return [adsb.df17(icao, adsb.airborne_position_me(lat, lon, feet, odd)) for odd in (0, 1)]


def recorded_modes():
    path = harness.ROOT / "tests" / "data" / "compat-sanitized.txt.gz"
    out = []
    for line in gzip.decompress(path.read_bytes()).decode().splitlines():
        if line.startswith("#"):
            continue
        for msg in icd.messages(bytes.fromhex(line.split()[1])):
            if msg[0] == 0x21 and len(msg) == 18:
                out.append(msg[4:])
    return out


class TestBuilderAgainstPyModeS(unittest.TestCase):
    def test_identification_and_position_read_back(self):
        msg = identification(0xA1B2C3, 3, 2, "N825V")
        self.assertEqual(pms.crc(msg.hex()), 0)
        self.assertEqual((pms.adsb.typecode(msg.hex()), pms.adsb.category(msg.hex())), (3, 2))
        self.assertEqual(pms.adsb.callsign(msg.hex()).strip("_ "), "N825V")
        even, odd = positions(0xA1B2C3, *ORIGIN, 4500)
        lat, lon = pms.adsb.position(even.hex(), odd.hex(), 0, 1)
        self.assertLess(abs(lat - ORIGIN[0]), 1e-4)
        self.assertLess(abs(lon - ORIGIN[1]), 1e-4)
        self.assertEqual(pms.adsb.altitude(even.hex()), 4500)


class TestEmitterCategory(unittest.TestCase):
    def test_every_combination_is_what_pymodes_reads(self):
        for (tc, ca) in EMITTER:
            m = identification(0xA00000 + tc * 8 + ca, tc, ca).hex()
            self.assertEqual((pms.adsb.typecode(m), pms.adsb.category(m)), (tc, ca))

    def test_c_decoder(self):
        bad = []
        for (tc, ca), want in sorted(EMITTER.items()):
            r = harness.c_decode_modes(identification(0xA00000 + tc * 8 + ca, tc, ca))
            if r is None or r.emitter != want:
                bad.append(((tc, ca), want, r and r.emitter))
        self.assertEqual(bad, [], "(tc, ca), CS-ACNS/ICD code, production code")

    def test_both_bridges_end_to_end(self):
        bad = []
        for name in ("python", "c"):
            for (tc, ca), want in sorted(EMITTER.items()):
                b = harness.both_bridges()[name]
                icao = 0xA00000 + tc * 8 + ca
                even, odd = positions(icao, *ORIGIN, 4500)
                for t, msg in enumerate((identification(icao, tc, ca), even, odd)):
                    b.feed(harness.sentry_modes_datagram(msg), harness.SENTRY, 10.0 + t * 0.1)
                reps = [r for r in harness.reports(b.tick(11.0)) if r.address == icao]
                got = reps[0].emitter if reps else None
                if got != want:
                    bad.append((name, (tc, ca), want, got))
        self.assertEqual(bad, [], "(implementation, (tc, ca), CS-ACNS/ICD code, reported code)")


def _c_cpr_global(even, odd):
    import ctypes
    lib = harness.lib()
    lib.sbd_cpr_global.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
                                   ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lat, lon = ctypes.c_double(), ctypes.c_double()
    ok = lib.sbd_cpr_global(even, odd, 0.0, 1.0, ctypes.byref(lat), ctypes.byref(lon))
    return (lat.value, lon.value) if ok else None


def _c_cpr_local(msg, ref):
    import ctypes
    lib = harness.lib()
    lib.sbd_cpr_local.argtypes = [ctypes.c_char_p, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                  ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    lat, lon = ctypes.c_double(), ctypes.c_double()
    lib.sbd_cpr_local(msg, 360.0, ref[0], ref[1], ctypes.byref(lat), ctypes.byref(lon))
    return lat.value, ((lon.value + 180) % 360) - 180


class TestCprAgainstPyModeS(unittest.TestCase):
    """Global and local CPR decoding in the C core against pyModeS, including the polar zones and both sides
    of NL transition latitudes, where a wrong zone count moves an aircraft by whole zones."""

    LATS = ([86.9, 87.0, 87.0001, 87.5, 88.0, 89.0, 89.9] + [-87.5, -89.0] +
            [t + d for t in (10.47047130, 59.95459277, 72.89759183, 80.42020473, 86.53536998)
             for d in (-0.0005, 0.0005)] + [0.0, 0.0001, 45.0, -45.0])

    def test_global_pairs(self):
        bad = []
        for lat in self.LATS:
            for lon in (-179.9, -100.0, 0.0, 0.05, 45.0, 120.5, 179.9):
                even, odd = positions(0x123456, lat, lon, 4500)
                want = pms.adsb.position(even.hex(), odd.hex(), 0, 1)
                got = _c_cpr_global(even, odd)
                if want is None or want[0] is None:
                    if got is not None:
                        bad.append((lat, lon, "pyModeS rejects the pair", got))
                    continue
                wlon = ((want[1] + 180) % 360) - 180
                if got is None or abs(got[0] - want[0]) > 1e-6 or abs(((got[1] - wlon + 180) % 360) - 180) > 1e-6:
                    bad.append((lat, lon, want, got))
        self.assertEqual(bad, [])

    def test_local_decode(self):
        bad = []
        for lat in self.LATS:
            for lon in (-120.0, 0.0, 77.7):
                ref = (lat - 0.3 if lat > 0 else lat + 0.3, lon + 0.2)
                for msg in positions(0x123456, lat, lon, 4500):
                    want = pms.adsb.position_with_ref(msg.hex(), *ref)
                    if 87 < abs(want[0]) <= 87 + 1e-08 + 1e-05 * 87:
                        # pyModeS gives NL 2 in this band (its isclose tolerance); DO-260B A.1.7.2 gives NL 1
                        # (open item O3, closure phase): the exact CPR oracle decides here
                        me = int.from_bytes(msg[4:11], "big")
                        want = cpr.local((me >> 17) & 0x1FFFF, me & 0x1FFFF, (me >> 34) & 1, *ref)
                    got = _c_cpr_local(msg, ref)
                    wlon = ((want[1] + 180) % 360) - 180
                    if abs(got[0] - want[0]) > 1e-6 or abs(((got[1] - wlon + 180) % 360) - 180) > 1e-6:
                        bad.append((lat, lon, want, got))
        self.assertEqual(bad, [])


class TestSurfaceTrafficEndToEnd(unittest.TestCase):
    """Surface position messages (TC 5-8) through both bridges: reported on the ground (ICD Table 9 misc bit
    3 clear), position, ground speed and true track as pyModeS reads the same messages; the SBS feed's MSG,2
    carries the ground speed and the JSON feed the track."""

    def test_surface_targets(self):
        import bridge
        when = "2026/12/11,10:00:00.000"
        lat, lon, ref = 33.4300, -112.0100, (33.4, -112.0)
        for name in ("python", "c"):
            for k, (kt, trk) in enumerate(((10.0, 45.5), (40.0, 300.0), (0.5, 90.0))):
                b = harness.both_bridges(ref=ref)[name]
                icao = 0x6543A0 + k
                msgs = [adsb.df17(icao, adsb.surface_position_me(lat, lon, odd, kt, trk)) for odd in (0, 1)]
                for i, m in enumerate(msgs):
                    b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0 + i * 0.1)
                want_pos = pms.adsb.surface_position_with_ref(msgs[1].hex(), *ref)
                want_spd, want_trk, _, _ = pms.adsb.surface_velocity(msgs[1].hex())
                reps = [r for r in harness.reports(b.tick(10.5)) if r.address == icao]
                self.assertEqual(len(reps), 1, (name, kt))
                r = reps[0]
                self.assertFalse(r.airborne, (name, kt))
                self.assertLess(abs(r.lat - want_pos[0]), 3e-5, (name, kt))
                self.assertLess(abs(r.lon - want_pos[1]), 3e-5, (name, kt))
                self.assertEqual(r.hvel_code, round(want_spd), (name, kt))
                self.assertEqual(r.misc & 3, 1, (name, kt))                        # true track
                self.assertLessEqual(abs((r.track_code * 360 / 256 - want_trk + 180) % 360 - 180), 360 / 512 + 1e-9)
                if name == "python":
                    sbs = "".join(bridge.sbs_lines(t, 10.5, b.stale_s, when) for t in b.targets.values())
                    js = "".join(bridge.target_json(t, 10.5, b.stale_s) for t in b.targets.values())
                else:
                    slot, sbs, js = 0, "", ""
                    while b.lib.sb_target_at(b.buf, slot):
                        a, j = b.feeds(slot, 10.5, when)
                        sbs, js, slot = sbs + a, js + j, slot + 1
                self.assertIn(f'"track":{want_trk:.1f}', js, (name, kt))               # degrees in 0-360
                msg2 = [line.split(",") for line in sbs.split("\r\n") if line.startswith("MSG,2,")]
                self.assertEqual(len(msg2), 1, (name, sbs))
                self.assertEqual(int(msg2[0][12]), round(want_spd), (name, kt))      # field 13: GroundSpeed
                self.assertEqual(msg2[0][21], "-1", (name, kt))                       # field 22: IsOnGround


class TestCDecoderAgainstPyModeS(unittest.TestCase):
    def check(self, msg):
        h = msg.hex()
        r = harness.c_decode_modes(msg)
        if pms.crc(h) != 0:
            return ["accepted bad parity"] if r is not None else []
        df = pms.df(h)
        if df not in (17, 18):
            return ["accepted non-DF17/18"] if r is not None else []
        if r is None:
            return []   # DF18 control fields the decoder declines; covered by tests/test_traffic_semantics.py
        bad = []
        tc = pms.adsb.typecode(h)
        if (r.df, r.tc, r.icao) != (df, tc, int(pms.icao(h), 16)):
            bad.append("header")
        if 1 <= tc <= 4 and r.callsign.decode() != pms.adsb.callsign(h).replace("_", "").strip():
            bad.append("callsign")
        if 9 <= tc <= 18:
            alt = pms.adsb.altitude(h)
            if (alt is None) != (not r.has_alt) or (alt is not None and r.alt_ft != alt):
                bad.append("altitude")
            if r.cpr_odd != pms.adsb.oe_flag(h):
                bad.append("cpr_odd")
        if 5 <= tc <= 8:
            spd, trk, _, _ = pms.adsb.surface_velocity(h)
            if not r.surface or r.has_alt or r.cpr_odd != pms.adsb.oe_flag(h):
                bad.append("surface flags")
            if (spd is None) == bool(r.vel.has_spd) or (spd is not None and abs(r.vel.spd - spd) > 0.01):
                bad.append("surface speed")
            if (trk is None) == bool(r.vel.has_trk) or (trk is not None and abs((r.vel.trk - trk + 180) % 360 - 180) > 0.01):
                bad.append("surface track")
        if 9 <= tc <= 18 or 20 <= tc <= 22:
            if r.surface:
                bad.append("airborne marked surface")
        if tc == 19:
            spd, trk, vr, kind = pms.adsb.velocity(h)
            if spd is not None and (not r.vel.has_spd or abs(r.vel.spd - spd) > 0.5):
                bad.append("speed")
            if trk is not None and (not r.vel.has_trk or abs((r.vel.trk - trk + 180) % 360 - 180) > 0.01):
                bad.append("track")
            if vr is not None and (not r.vel.has_vs or r.vel.vs != vr):
                bad.append("vertical rate")
            if (kind == "GS") != bool(r.vel.gs_type):
                bad.append("velocity type")
        return bad

    def test_recorded_messages(self):
        msgs = recorded_modes()
        self.assertGreater(len(msgs), 8000)
        bad = [(m.hex(), b) for m in msgs for b in [self.check(m)] if b]
        self.assertEqual(bad, [], f"{len(bad)} disagreements")

    def test_public_and_built_messages(self):
        public = ["8D4840D6202CC371C32CE0576098", "8D485020994409940838175B284F",
                  "8D40621D58C382D690C8AC2863A7", "8D40621D58C386435CC412692AD6"]
        built = [identification(0xABCDEF, tc, ca, cs) for tc in range(1, 5) for ca in range(8)
                 for cs in ("A", "N825V", "UAL123", "12345678")]
        built += [m for lat in (-60.0, -1.0, 0.0, 33.5, 52.3, 86.9) for lon in (-179.5, -112.0, 0.0, 3.9, 179.5)
                  for feet in (-1000, 0, 4500, 38000) for m in positions(0x123456, lat, lon, feet)]
        built += [adsb.df17(0x654321, adsb.surface_position_me(33.43, -112.01, odd, kt, trk, tc=tc))
                  for tc in (5, 6, 7, 8) for odd in (0, 1)
                  for kt, trk in ((None, None), (0.0, 0.0), (0.05, 10.0), (0.5, 90.0), (1.5, 180.0), (10.0, 45.5),
                                  (40.0, 300.0), (85.0, 1.0), (140.0, 359.0), (200.0, 200.0), (12.0, None))]
        built += [adsb.df17(0x123457, adsb.airborne_position_me(33.5, -112.0, 4500, odd, tc=tc))
                  for tc in (9, 10, 17, 18, 20, 21, 22) for odd in (0, 1)]
        bad = [(m, b) for m in public + [x.hex().upper() for x in built] for b in [self.check(bytes.fromhex(m))] if b]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
