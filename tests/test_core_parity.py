"""The C core must behave exactly like bridge.py: same traffic reports byte for byte, same relayed
frames, same counters, same mode decisions. Runs on simulated traffic (including a busy, lossy
scenario and UAT frames with injected byte errors), structured fuzz and random garbage.
Skips if no C compiler is available."""

import math
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import bridge  # noqa: E402
import gdl90  # noqa: E402
import sim  # noqa: E402
import uat  # noqa: E402
import sbcore_ffi  # noqa: E402
from tools import discovery  # noqa: E402

LIB = sbcore_ffi.load()
SENTRY = "192.168.4.1"
REF = sim.ORIGIN   # fallback CPR reference near the simulated traffic
UTC0 = 1_800_000_000   # wall clock for flight log lines: 2027-01-15T08:00:00Z
STAT_FIELDS = ["datagrams", "crc_bad", "modes_msgs", "modes_other", "pos_decoded", "pos_rejected", "sent",
               "uat_msgs", "uat_fixed", "uat_bad", "uat_skipped", "modes_bad_parity"]


def busy_traffic():
    """Many 1090 targets plus UAT, no ownship (global CPR only), dropped datagrams, irregular timing."""
    return sim.busy_datagrams(seconds=150)[0]


def uat_datagrams():
    s = sim.SimSentry(tracks=sim.uat_tracks(), seed=3, send_ownship=False)
    return [(1_700_000_000.0 + t, d) for t in range(180) for d in s.datagrams(float(t))], s


def describe(frames):
    rows = []
    for fr in sorted(frames):
        r = gdl90.decode_report(gdl90.parse(fr)[0].msg)
        rows.append(f"{r.address:06X} {r.callsign!r} {r.lat} {r.lon} alt={r.alt_ft} gs={r.gs_kt} "
                    f"trk={r.track_deg} vs={r.vs_fpm} nic={r.nic} nacp={r.nacp} air={r.airborne} "
                    f"tt={r.track_type} em={r.emitter} at={r.addr_type}")
    return "\n    ".join(rows)


@unittest.skipIf(LIB is None, "no C compiler available to build core/sbcore.c")
class TestParity(unittest.TestCase):
    def pair(self, **kw):
        py = bridge.Bridge(sentry_ip=kw.get("sentry_ip", SENTRY), ownship_icao=kw.get("ownship_icao"),
                           ref=kw.get("ref"), stale_s=kw.get("stale_s", 15.0), relay=kw.get("relay", False),
                           log=lambda m: None)
        c = sbcore_ffi.CBridge(LIB, **kw)
        return py, c

    def replay(self, datagrams, src=SENTRY, tick_every=1.0, **kw):
        """Feed (t, datagram) pairs to both; tick both on the same schedule; compare everything."""
        py, c = self.pair(**kw)
        next_tick = datagrams[0][0] + tick_every
        ticks = reports = 0
        log = ""
        for t, d in datagrams:
            while t >= next_tick:
                a, b = sorted(py.tick(next_tick)), sorted(c.tick(next_tick))
                if a != b:
                    self.fail(f"tick at +{next_tick - datagrams[0][0]:.0f} s differs\n  python:\n    "
                              f"{describe(a)}\n  c:\n    {describe(b)}")
                # Flight log lines: ownship first, then the table (C slot order, Python insertion order)
                utc = UTC0 + next_tick - datagrams[0][0]
                fa, fb = py.flight_points(next_tick, utc).splitlines(), c.flight_points(next_tick, utc).splitlines()
                self.assertEqual((fa[:1], sorted(fa[1:])), (fb[:1], sorted(fb[1:])), "flight log lines differ")
                log += c.flight_points(next_tick, utc)
                self.assertEqual(sorted(py.callouts(next_tick).splitlines()), sorted(c.callouts(next_tick).splitlines()),
                                 "traffic callouts differ")
                ticks += 1
                reports += len(a)
                next_tick += tick_every
            ra, rb = py.feed(d, src, t), c.feed(d, src, t)
            self.assertEqual(ra, rb, "relayed frames differ")
            self.assertEqual(py.wants_enable(t), c.wants_enable(t))
            self.assertEqual(py.mode, c.mode)
        self.assertEqual(py.stream_starts, c.stream_starts)
        # Same sectors, distances to the last few bits (math.sin(x) ** 2 and the CPR arithmetic round differently)
        for band, (a, b) in enumerate(zip(py.range_nm, c.range_nm)):
            self.assertEqual([bool(x) for x in a], [bool(x) for x in b], f"range band {band}")
            for x, y in zip(a, b):
                self.assertAlmostEqual(x, y, places=6, msg=f"range band {band}")
        for kml in (False, True):
            self.assertEqual(bridge.flight_export(log.encode(), kml), sbcore_ffi.flight_export(LIB, log.encode(), kml))
        self.flight_log = log
        cs = c.stats
        for f in STAT_FIELDS:
            self.assertEqual(getattr(py.stats, f), getattr(cs, f), f)
        for k, v in py.stats.frames.items():
            self.assertEqual(v, cs.frames[k], f"frame count 0x{k:02X}")
        return ticks, reports, py

    def test_sim_with_fix_and_relay(self):
        s = sim.SimSentry(gps_fix=True, fisb=True, opstatus=True)
        s.tracks[1].adsb_version = 0  # no NACp field: stays unknown
        dg = [(1_700_000_000.0 + t, d) for t in range(120) for d in s.datagrams(t)]
        ticks, reports, py = self.replay(dg, relay=True)
        self.assertGreater(reports, 500)
        self.assertEqual(py.stats.frames[gdl90.MSG_UPLINK], 120)
        self.assertEqual(sorted(t.nacp for t in py.targets.values()), [0, 9, 9, 9, 9])

    def test_range_plot(self):
        """Farthest direct position per 10-degree sector from the reference, per band. TIS-B and ADS-R are
        rebroadcast by ground stations, so their distance says nothing about the receiver: never counted."""
        lat0, lon0 = REF

        def at(bearing, nm):   # flat-earth offset, close enough at these distances
            return (lat0 + nm / 60 * math.cos(math.radians(bearing)),
                    lon0 + nm / 60 * math.sin(math.radians(bearing)) / math.cos(math.radians(lat0)))

        def adsb(addr, bearing, nm, first_byte, odd):
            me = sim.me_airborne_position(*at(bearing, nm), 5000, odd)
            return gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(addr, me, ca=first_byte & 7, df=first_byte >> 3))

        def uat_at(addr, bearing, nm, qualifier):
            p = sim.uat_payload(addr, *at(bearing, nm), 5000, 100, 90, 0, qualifier=qualifier)
            return sim.wrap_0x24(uat.rs_encode(p, uat.LONG_ROOTS))

        seq = []
        for sec in range(6):
            t = 1_700_000_000.0 + sec
            seq += [(t, adsb(0xA00001, 95, 30, 0x8D, sec % 2)),         # DF17, east: counted
                    (t + .1, adsb(0xA00002, 185, 50, 0x90, sec % 2)),   # DF18 CF0 (non-transponder): counted
                    (t + .2, adsb(0xA00003, 5, 60, 0x92, sec % 2)),     # DF18 CF2, TIS-B: not counted
                    (t + .3, adsb(0xA00004, 5, 70, 0x96, sec % 2)),     # DF18 CF6, ADS-R: not counted
                    (t + .4, uat_at(0xB00001, 275, 20, 0)),             # UAT ADS-B: counted
                    (t + .5, uat_at(0xB00002, 5, 40, 2)),               # UAT TIS-B: not counted
                    (t + .6, uat_at(0xB00003, 5, 45, 6))]               # UAT ADS-R: not counted
        ticks, reports, py = self.replay(seq, ref=REF)
        got = {(band, s): round(d) for band in (0, 1) for s, d in enumerate(py.range_nm[band]) if d}
        self.assertEqual(got, {(0, 9): 30, (0, 18): 50, (1, 27): 20})
        c = sbcore_ffi.CBridge(LIB, ref=REF)
        c.feed(seq[0][1], SENTRY, seq[0][0])
        c.feed(seq[7][1], SENTRY, seq[7][0])
        self.assertGreater(c.range_nm[0][9], 0)
        # Sector 36 does not exist: not band 1's sector 0, which follows band 0's last sector in memory
        c.feed(uat_at(0xB00009, 5, 20, 0), SENTRY, seq[7][0] + 0.1)
        self.assertGreater(c.range_nm[1][0], 0)
        self.assertEqual(LIB.sb_range_nm(c.buf, 0, 36), 0.0)
        LIB.sb_range_reset(c.buf)
        self.assertEqual(c.range_nm, [[0.0] * 36, [0.0] * 36])
        self.assertEqual((LIB.sb_range_nm(c.buf, 2, 0), LIB.sb_range_nm(c.buf, 0, 36), LIB.sb_range_nm(c.buf, -1, -1)),
                         (0.0, 0.0, 0.0))

    def test_flight_log(self):
        """Ownship and the traffic within 10 NM each second; GPX and KML exports of that log."""
        import xml.etree.ElementTree as ET
        s = sim.SimSentry(gps_fix=True)
        self.replay([(1_700_000_000.0 + t, d) for t in range(90) for d in s.datagrams(t)])
        rows = [line.split(",") for line in self.flight_log.splitlines()]
        own = {r[1]: r for r in rows if r[0] == "O"}
        traffic = [r for r in rows if r[0] == "T"]
        self.assertGreater(len(own), 80)
        self.assertTrue(traffic)
        for r in traffic:
            o = own[r[1]]
            self.assertLessEqual(bridge.dist_nm(float(o[2]), float(o[3]), float(r[4]), float(r[5])), bridge.FLIGHT_NM)
        count, first, gpx = bridge.flight_export(self.flight_log.encode(), False)
        self.assertEqual(first, int(rows[0][1]))
        ns = {"g": "http://www.topografix.com/GPX/1/1"}
        tracks = ET.fromstring(gpx).findall("g:trk", ns)
        self.assertEqual((len(tracks), tracks[0].find("g:name", ns).text), (count, "Ownship"))
        times = [p.find("g:time", ns).text for p in tracks[0].iter("{%s}trkpt" % ns["g"])]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), len(own))
        kml = ET.fromstring(bridge.flight_export(self.flight_log.encode(), True)[2])
        self.assertEqual(len(kml.findall(".//{http://www.opengis.net/kml/2.2}Placemark")), count)

        # Gaps split segments; malformed lines are skipped; a lone KML point is drawn twice; traffic waits for ownship
        log = "\n".join([
            "T,1800000000,A00001,,33.000000,-112.000000,1000",     # before any ownship line: left out
            "O,1800000000,33.000000,-112.000000,5500",
            "T,1800000000,A1B2C3,,33.010000,-112.010000,6000",
            "O,1800000001,33.000100,-112.000100,5500",
            "T,1800000001,A1B2C3,UAL123,33.010100,-112.010100,6000",
            "T,1800000001,~00ABCD,,33.020000,-112.020000,",
            "O,1800000100,33.100000,-112.100000,",                  # 99 s later: a new segment
            "X,1800000002,1,1", "O,1800000002,91.000000,0.000000,", "O,18000000x2,33,-112,", "O,1800000002,1e1,0,",
            "T,1800000002,a1b2c3,,33,-112,", "O,1800000002,33,-112,5,", "O,1800000002,33,-112,1234567",
            "O,946684799,33,-112,", "O,1800000002,nan,0,", "O,1800000002,33,-112,\0", "O,18000",
            "O,1800000003,33,-112,55",   # unterminated, as a crash can leave the last line: left out
        ]).encode()
        for impl in (bridge.flight_export, lambda data, kml: sbcore_ffi.flight_export(LIB, data, kml)):
            count, first, gpx = impl(log, False)
            self.assertEqual((count, first), (3, 1800000000))
            root = ET.fromstring(gpx)
            trk = root.findall("g:trk", ns)
            self.assertEqual([t.find("g:name", ns).text for t in trk], ["Ownship", "UAL123 A1B2C3", "~00ABCD"])
            self.assertEqual([len(t.findall("g:trkseg", ns)) for t in trk], [2, 1, 1])
            self.assertEqual(trk[0].find("g:trkseg/g:trkpt/g:time", ns).text, "2027-01-15T08:00:00Z")
            self.assertEqual(trk[0].find("g:trkseg/g:trkpt/g:ele", ns).text, "1676.4")
            self.assertIsNone(trk[2].find("g:trkseg/g:trkpt/g:ele", ns))
            k = impl(log, True)[2]
            self.assertIn("<altitudeMode>clampToGround</altitudeMode><coordinates>\n-112.020000,33.020000,0.0\n"
                          "-112.020000,33.020000,0.0\n</coordinates>", k)
            self.assertEqual(k.count("<altitudeMode>absolute</altitudeMode>"), 1)   # A1B2C3; ownship lost altitude once
            ET.fromstring(k)
            self.assertEqual(impl(b"T,1800000000,A1B2C3,,33,-112,\n", False), (0, 0, ""))
            self.assertEqual(impl(b"", True), (0, 0, ""))
        # Tracks past the limit are left out
        many = "O,1800000000,33,-112,\n" + "".join(f"T,1800000000,{i:06X},,33,-112,\n" for i in range(300))
        self.assertEqual(bridge.flight_export(many.encode(), False)[0], 1 + bridge.FLIGHT_MAX_AIRCRAFT)
        self.assertEqual(bridge.flight_export(many.encode(), True), sbcore_ffi.flight_export(LIB, many.encode(), True))

        # Whole lines only; nothing without a fix
        py, c = self.pair()
        for t in range(12):
            for d in s.datagrams(100 + t):
                py.feed(d, SENTRY, 2_000.0 + t)
                c.feed(d, SENTRY, 2_000.0 + t)
            py.tick(2_000.0 + t)
            c.tick(2_000.0 + t)
        full = c.flight_points(2_011.0, UTC0)
        # A clock outside the times the export reads (never set, or far off) writes nothing
        for utc in (0.0, bridge.FLIGHT_MIN_UTC - 0.5, float(bridge.FLIGHT_MAX_UTC), 1e300, float("nan")):
            self.assertEqual((py.flight_points(2_011.0, utc), c.flight_points(2_011.0, utc)), ("", ""), utc)
        self.assertTrue(py.flight_points(2_011.0, bridge.FLIGHT_MAX_UTC - 1) and c.flight_points(2_011.0, bridge.FLIGHT_MAX_UTC - 1))
        self.assertGreater(full.count("\n"), 1)
        first_line = full.split("\n")[0] + "\n"
        self.assertEqual(c.flight_points(2_011.0, UTC0, cap=len(first_line) + 1), first_line)
        self.assertEqual(c.flight_points(2_011.0, UTC0, cap=len(first_line)), "")
        self.assertEqual(c.flight_points(2_021.25, UTC0), "")   # fix older than 10 s (exactly 10 s is still used)
        self.assertTrue(c.flight_points(2_021.0, UTC0))
        self.assertEqual(sbcore_ffi.CBridge(LIB).flight_points(0.0, UTC0), "")

    def test_traffic_callouts(self):
        la, lo = sim.ORIGIN
        tracks = [sim.Track(0xA22222, "HEADON", la + 0.06, lo, 5000, 100, 180, 0),       # closes head-on, 500 ft below
                  sim.Track(0xA33333, "HIGH", la + 0.02, lo + 0.02, 6600, 0, 0, 0),         # 1100 ft above: never
                  sim.Track(0xADF00E, "SELF", la, lo, 5500, 100, 0, 0)]                   # own transponder: never
        s = sim.SimSentry(tracks=tracks)
        py, c = self.pair()
        said = []
        for t in range(150):
            for d in s.datagrams(t):
                py.feed(d, SENTRY, 3_000.0 + t)
                c.feed(d, SENTRY, 3_000.0 + t)
            py.tick(3_000.0 + t)
            c.tick(3_000.0 + t)
            a, b = py.callouts(3_000.0 + t), c.callouts(3_000.0 + t)
            self.assertEqual(sorted(a.splitlines()), sorted(b.splitlines()), t)
            said += [(t, line) for line in b.splitlines()]
        # Called once as it comes inside 2 NM; it passes behind and opens past 3 NM without coming back
        self.assertEqual(said, [(said[0][0], "Traffic, 12 o'clock, 2.0 miles, 500 feet below")], said)
        # Heard again after a silence long enough to lose both ownship and the target: called again
        py2, c2 = self.pair()
        again = []
        for t in range(60):
            if t < 31 or t > 50:   # called at about 29 s, then nothing heard from 31 to 50
                for d in s.datagrams(t):
                    py2.feed(d, SENTRY, 4_000.0 + t)
                    c2.feed(d, SENTRY, 4_000.0 + t)
            py2.tick(4_000.0 + t)
            c2.tick(4_000.0 + t)
            a, b = py2.callouts(4_000.0 + t), c2.callouts(4_000.0 + t)
            self.assertEqual(sorted(a.splitlines()), sorted(b.splitlines()), t)
            again += [t for line in b.splitlines() if "12 o'clock" in line]
        self.assertEqual(len(again), 2, again)
        # Without ownship's true track (none, or a magnetic heading) there is no clock position, so nothing is said
        for tt in (0, 2):
            own = gdl90.Report(address=0xADF00D, lat=la, lon=lo, alt_ft=5500, track_deg=None if tt == 0 else 10.0,
                               track_type=tt, nic=9)
            for impl in (py, c):
                impl.feed(gdl90.encode_report(own, gdl90.MSG_OWNSHIP), SENTRY, 3_150.0)
                self.assertEqual(impl.callouts(3_150.0), "", tt)
        # With an Ownship ICAO set, ownship's transponder is already filtered, so a target that close is called; a
        # buffer too small for its line writes nothing and leaves it for the next call
        py3, c3 = self.pair(ownship_icao=0xADF00D)
        for t in range(5):
            for d in s.datagrams(t):
                py3.feed(d, SENTRY, 5_000.0 + t)
                c3.feed(d, SENTRY, 5_000.0 + t)
            py3.tick(5_000.0 + t)
            c3.tick(5_000.0 + t)
        self.assertEqual(c3.callouts(5_004.0, cap=20), "")
        close = [impl.callouts(5_004.0) for impl in (py3, c3)]
        self.assertTrue(all(text.count("\n") == 1 and text.endswith("0.0 miles, same altitude\n") for text in close), close)

    def test_sim_no_fix(self):
        s = sim.SimSentry(gps_fix=False)
        dg = [(1_700_000_000.0 + t, d) for t in range(60) for d in s.datagrams(t)]
        self.replay(dg)
        # Without a fix the simulated ownship report claims no accuracy: gdl90.Report defaults to the ICD's unknown
        # NIC 0, NACp 0 and emitter category 0 (decided after the closure phase, G5)
        own = [gdl90.decode_report(f.msg) for _, d in dg[:4] for f in gdl90.parse(d) if f.msg_id == gdl90.MSG_OWNSHIP]
        self.assertTrue(own)
        self.assertEqual({(r.nic, r.nacp, r.emitter) for r in own}, {(0, 0, 0)})
        r = gdl90.decode_report(gdl90.parse(gdl90.encode_report(gdl90.Report(address=1, lat=40.0, lon=-100.0)))[0].msg)
        self.assertEqual((r.nic, r.nacp, r.emitter), (0, 0, 0))   # with a position too: only given values are claimed

    def test_busy_traffic_global_decode(self):
        ticks, reports, py = self.replay(busy_traffic())
        self.assertGreater(py.stats.pos_decoded, 1000)
        self.assertGreater(reports, 2000)

    def test_busy_traffic_with_fixed_reference(self):
        self.replay(busy_traffic(), ref=REF)

    def test_busy_traffic_ownship_filter_and_short_stale(self):
        self.replay(busy_traffic(), ownship_icao=0xA10000, stale_s=5.0)

    def test_uat_with_byte_errors(self):
        dg, s = uat_datagrams()
        ticks, reports, py = self.replay(dg)
        self.assertEqual(py.stats.uat_msgs, s.uat_sent["clean"] + s.uat_sent["correctable"])
        self.assertEqual(py.stats.uat_bad, s.uat_sent["uncorrectable"])
        self.assertGreater(reports, 200)

    def test_source_filter_and_any_source(self):
        dg = busy_traffic()[:200]
        self.replay(dg, src="192.168.4.7")                    # wrong source: everything ignored
        self.replay(dg, src="192.168.4.7", sentry_ip="")      # any source accepted

    def test_mode_watchdog(self):
        hb = gdl90.encode_heartbeat(True, 100)
        enc = gdl90.frame(bytes((0x26, 0x00)) + bytes(18))
        seq = []
        t = 1_700_000_000.0
        for frame, n, gap in ((enc, 70, 0), (hb, 30, 0), (enc, 30, 0), (hb, 10, 40), (enc, 50, 30), (hb, 5, 0)):
            t += gap
            for _ in range(n):
                seq.append((t, frame))
                t += 1.0
        self.replay(seq)

    def test_ownship_latitude_past_90_is_not_a_reference(self):
        for lat, ref in ((135.0, "ref=none"), (-120.0, "ref=none"), (REF[0], "ref=ownship")):
            own = gdl90.encode_report(gdl90.Report(address=0, lat=lat, lon=REF[1], alt_ft=4500, nic=8),
                                      gdl90.MSG_OWNSHIP)
            py, c = self.pair()
            py.feed(own, SENTRY, 1.0)
            c.feed(own, SENTRY, 1.0)
            self.assertEqual(py.own_lat is not None, ref == "ref=ownship", lat)
            self.assertIn(ref, c.summary(), lat)

    def test_structured_fuzz_every_message_type(self):
        """DF17/DF18 messages of every typecode for a few aircraft, so state builds up and every
        decode path (heading/airspeed velocity, surface, Gillham altitude, CPR, emitter) is compared."""
        rng = random.Random(77)
        icaos = [0xA00001, 0xA12345, 0xAB761C, 0xC0FFEE, 0x0D0FF3]
        tcs = list(range(1, 23)) + [19, 19, 19, 11, 11, 12, 20, 5, 6]
        for ref in (None, REF):
            seq = []
            t = 1_700_000_000.0
            for i in range(6000):
                if i % 40 == 0:   # ownship now and then, near the reference
                    own = gdl90.Report(address=0, lat=REF[0] + rng.uniform(-0.2, 0.2), lon=REF[1] + rng.uniform(-0.2, 0.2),
                                       alt_ft=rng.choice([None, 1300, 4500]), nic=rng.choice([0, 8, 9]))
                    seq.append((t, gdl90.encode_report(own, gdl90.MSG_OWNSHIP)))
                if rng.random() < 0.1:   # an even/odd pair at the aircraft's own spot (since O2 only a pair places it)
                    k, first = rng.randrange(len(icaos)), rng.randrange(2)
                    for odd in (first, 1 - first):
                        me = sim.me_airborne_position(REF[0] + 0.05 * k, REF[1], 3000, odd)
                        seq.append((t, gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(icaos[k], me))))
                        t += 0.05
                    continue
                tc = rng.choice(tcs)
                me0 = (tc << 3) | rng.randrange(8)
                if tc == 19 and rng.random() < 0.5:
                    me0 = (19 << 3) | rng.choice([3, 4])          # airspeed + heading subtypes
                df = rng.choice([0x8D, 0x8D, 0x8D, 0x90, 0x91, 0x92, 0x95])
                first11 = bytes([df]) + rng.choice(icaos).to_bytes(3, "big") + bytes([me0]) + \
                    bytes(rng.randrange(256) for _ in range(6))
                parity = sim.modes_parity(int.from_bytes(first11, "big"))
                if rng.random() < 0.1:   # some with broken parity, so the rejection path is compared too
                    parity ^= 1 << rng.randrange(24)
                body = first11 + parity.to_bytes(3, "big")
                seq.append((t, gdl90.frame(b"\x21\xff\xff\xff" + body)))
                t += rng.choice([0.05, 0.2, 0.5, 1.0, 3.0])
            ticks, reports, py = self.replay(seq, ref=ref)
            self.assertGreater(py.stats.pos_decoded, 50)
            self.assertGreater(reports, 50)

    def test_structured_fuzz_pairs_in_every_namespace(self):
        """As the structured fuzz, but every aircraft is first placed by an even/odd pair in its own namespace
        (DF17, DF18 CF 0, 1, 2 and 5): since a new target needs a pair, TIS-B and ADS-R targets are otherwise
        rarely positioned, and their feed and flight-log output would go uncompared."""
        rng = random.Random(78)
        icaos = [0xA00001, 0xA12345, 0xAB761C, 0xC0FFEE, 0x0D0FF3]
        dfs = [0x8D, 0x90, 0x91, 0x92, 0x95]
        tcs = list(range(1, 23)) + [19, 19, 19, 11, 11, 12, 20, 5, 6]
        seq, t = [], 1_700_000_000.0
        own = gdl90.Report(address=0, lat=REF[0], lon=REF[1], alt_ft=4500, nic=8, nacp=9)
        for i in range(3000):
            if i % 40 == 0:
                seq.append((t, gdl90.encode_report(own, gdl90.MSG_OWNSHIP)))
            k, dfb = rng.randrange(len(icaos)), rng.choice(dfs)
            if i % 7 == 0:
                for odd in (0, 1):
                    me = sim.me_airborne_position(REF[0] + 0.01 * k, REF[1], 3000, odd)
                    seq.append((t, gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(icaos[k], me, ca=dfb & 7, df=dfb >> 3))))
                    t += 0.05
                continue
            tc = rng.choice(tcs)
            first11 = bytes([dfb]) + icaos[k].to_bytes(3, "big") + bytes([(tc << 3) | rng.randrange(8)]) + \
                bytes(rng.randrange(256) for _ in range(6))
            seq.append((t, gdl90.frame(b"\x21\xff\xff\xff" + first11 + sim.modes_parity(int.from_bytes(first11, "big")).to_bytes(3, "big"))))
            t += rng.choice([0.05, 0.2, 0.5, 1.0])
        ticks, reports, py = self.replay(seq, ref=REF)
        self.assertGreater(py.stats.pos_decoded, 50)
        self.assertGreater(reports, 50)

    def test_crowded_sky_eviction(self):
        """More aircraft than table slots, reception falling with range: the eviction order (and
        everything downstream of it) must match, with ownship as the reference and without one."""
        rng = random.Random(256)
        tracks = []
        for i in range(bridge.MAX_TARGETS + 74):
            d, brg = 200 * rng.random() ** 0.5, rng.uniform(0, 360)
            tracks.append(sim.Track(0xC00000 + i, f"E{i:04d}", REF[0] + d / 60 * math.cos(math.radians(brg)),
                                    REF[1] + d / 60 * math.sin(math.radians(brg)) / math.cos(math.radians(REF[0])),
                                    9000, rng.uniform(90, 480), rng.uniform(0, 360), 0))
        for send_ownship in (True, False):
            s = sim.SimSentry(tracks=tracks, seed=5, send_ownship=send_ownship)
            seq = []
            for sec in range(25):
                for d in s.datagrams(float(sec)):
                    if rng.random() < 0.3:
                        continue
                    seq.append((1_700_000_000.0 + sec + rng.uniform(0, 0.9), d))
            seq.sort(key=lambda p: p[0])
            ticks, reports, py = self.replay(seq)
            self.assertEqual(len(py.targets), bridge.MAX_TARGETS)
            self.assertGreater(reports, 1000)

    def test_sanitized_real_recording(self):
        """Real Compatibility Mode traffic (synthetic identities and location), with and without a
        reference and relay: both implementations must give identical reports and counters."""
        from test_traffic_semantics import recording
        for kw in ({}, {"ref": REF, "relay": True}):
            ticks, reports, py = self.replay(recording(), **kw)
            self.assertEqual(py.stats.modes_bad_parity, 0)
            self.assertGreater(reports, 1000)

    def test_garbage(self):
        rng = random.Random(1234)
        seq = []
        t = 1_700_000_000.0
        for _ in range(4000):
            kind = rng.random()
            if kind < 0.4:      # random bytes, mostly bad CRC
                d = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 80)))
            else:               # CRC-valid frames with interesting IDs and random bodies
                mid = rng.choice([0x00, 0x0A, 0x21, 0x21, 0x24, 0x26, 0x14, 0x7E])
                body = bytes(rng.randrange(256) for _ in range(rng.choice([1, 3, 6, 10, 14, 17, 18, 27, 34, 52, 60])))
                if mid == 0x21 and rng.random() < 0.5:
                    body = b"\xff\xff\xff" + bytes([rng.choice([0x8D, 0x8E, 0x90, 0x95])]) + body[:13]
                d = gdl90.frame(bytes([mid]) + body)
            seq.append((t, d))
            t += rng.choice([0.01, 0.1, 0.5, 1.0, 12.0])
        self.replay(seq, relay=True, ref=REF)

    def test_oversized_frames_are_counted_as_bad(self):
        """Frames longer than the C core's 1024-byte buffer: both count them as bad and relay nothing
        of them, and a frame of exactly 1024 bytes (CRC included) is still processed."""
        t = 1_700_000_000.0
        seq = []
        for n in (1021, 1022, 1023, 1200):   # message bytes, ID included; the frame adds 2 CRC bytes
            uplink = gdl90.frame(bytes([0x07]) + bytes((i * 7) % 251 for i in range(n - 1)))
            seq.append((t, uplink + gdl90.encode_heartbeat(True, 0)))
            t += 1
        ticks, reports, py = self.replay(seq, relay=True)
        self.assertEqual(py.stats.crc_bad, 2)
        self.assertEqual(py.stats.frames[gdl90.MSG_UPLINK], 2)

    def test_target_table_limit(self):
        """More aircraft than the C table holds (MAX_TARGETS): both keep and replace the same targets, for
        1090 and UAT, with distinct and identical arrival times, refreshes and slot reuse."""
        def position(i, odd, base=0xA00000):
            lat, lon = REF[0] + (i % 20) * 0.05, REF[1] + (i // 20) * 0.05
            if i % 10 == 9:   # every tenth target is UAT
                payload = sim.uat_payload(base + 0x10000 + i, lat, lon, 3000, 100, 90, 0)
                return sim.wrap_0x24(uat.rs_encode(payload, uat.LONG_ROOTS))
            me = sim.me_airborne_position(lat, lon, 3000 + 25 * i, odd)
            return gdl90.frame(b"\x21\xff\xff\xff" + sim.df17(base + i, me))
        for step in (0.001, 0.0):
            with self.subTest(step=step):
                t = 1_700_000_000.0
                seq = []
                for i in range(bridge.MAX_TARGETS + 44):
                    seq.append((t, position(i, i % 2)))
                    t += step
                for i in range(50):   # the first aircraft again: replaced ones return, kept ones refresh
                    seq.append((t, position(i, 1 - i % 2)))
                    t += step
                t += 61               # everything expires; new aircraft reuse the freed slots
                seq += [(t, position(i, 0, base=0xB00000)) for i in range(20)]
                seq.append((t + 2, gdl90.encode_heartbeat(True, 0)))
                ticks, reports, py = self.replay(seq, ref=REF)
                self.assertEqual(len(py.targets), 20)
                self.assertGreater(reports, bridge.MAX_TARGETS)

    def test_feeds(self):
        """sb_sbs_lines and sb_target_json give bridge.sbs_lines and bridge.target_json byte for byte, for
        every table slot, sampled between ticks while stale fields are still set: 1090 and UAT, surface,
        TIS-B and anonymous addresses, a short stale time, and the real recording."""
        from test_traffic_semantics import modes, recording, surface_me, uat_frame
        when = "2026/12/08,14:03:22.120"
        s = sim.SimSentry(gps_fix=True, opstatus=True)
        fix = [(1_700_000_000.0 + t, d) for t in range(60) for d in s.datagrams(t)]
        mixed = []
        for sec in range(40):
            t = 1_700_000_000.0 + sec * 1.3
            mixed.append((t, modes(surface_me(*REF, odd=sec % 2), addr=0xB00001)))
            if sec < 25:   # then silent, so the UAT targets go stale and drop out
                mixed += [(t + 0.1, uat_frame(qualifier=q, callsign="TEST1" if q else "")) for q in (0, 1, 2)]
        # Airspeed and magnetic heading (TC 19 subtype 3): never a ground speed or track. C00001 sends
        # indicated airspeed, C00002 true airspeed (ME bit 25).
        heading = []
        for sec in range(20):
            t = 1_700_000_000.0 + sec
            for addr, tas in ((0xC00001, 0), (0xC00002, 1)):
                heading.append((t, modes(sim.me_airborne_position(REF[0] + 0.05, REF[1], 7000, sec % 2), addr=addr)))
                heading.append((t + 0.2, modes((19 << 51) | (3 << 48) | (1 << 42) | (round(250 / 360 * 1024) << 32)
                                               | (tas << 31) | ((140 + 1) << 21), addr=addr)))
        # Ground speed due north (east-west component 0): the track is exactly 0, not 360.
        north = []
        for sec in range(20):
            t = 1_700_000_000.0 + sec
            north.append((t, modes(sim.me_airborne_position(REF[0] + 0.07, REF[1], 6000, sec % 2), addr=0xC00003)))
            north.append((t + 0.2, modes((19 << 51) | (1 << 48) | (1 << 32) | (201 << 21), addr=0xC00003)))
        seen = ""
        for name, seq, kw in (("busy", busy_traffic(), {"stale_s": 5.0}), ("uat", uat_datagrams()[0], {}),
                              ("heading", heading, {"ref": REF}), ("north", north, {"ref": REF}),
                              ("fix", fix, {}), ("mixed", mixed, {"ref": REF}),
                              ("recording", recording(), {"ref": REF})):
            py, c = self.pair(**kw)
            next_tick, n = seq[0][0] + 1.0, 0
            for t, d in seq:
                while t >= next_tick:
                    n += 1
                    if n % 3 == 0 or name == "mixed":
                        now = next_tick - 0.5
                        want = {o.slot: (bridge.sbs_lines(o, now, py.stale_s, when), bridge.target_json(o, now, py.stale_s))
                                for o in py.targets.values()}
                        for i in range(bridge.MAX_TARGETS):
                            got = c.feeds(i, now, when)
                            self.assertEqual(got, want.get(i, ("", "")), f"{name}: slot {i} at +{now - seq[0][0]:.1f} s")
                            seen += got[0] + got[1]
                    py.tick(next_tick)
                    c.tick(next_tick)
                    next_tick += 1.0
                py.feed(d, SENTRY, t)
                c.feed(d, SENTRY, t)
        for line in seen.replace("}", "}\r\n").split("\r\n"):
            if line.startswith("MSG,"):
                self.assertEqual(len(line.split(",")), 22, line)   # the BaseStation field count
        for part in ("MSG,1,", "MSG,2,", "MSG,3,", "MSG,4,", ',,,,,,-1\r\n', '"alt_baro":"ground"', '"hex":"~',
                     '"type":"tisb_icao"', '"flight":"TEST1"', '"baro_rate":', '"mag_heading":',
                     '"hex":"c00001","type":"adsb_icao","alt_baro":7000,"ias":140.0',
                     '"hex":"c00002","type":"adsb_icao","alt_baro":7000,"tas":140.0'):
            self.assertIn(part, seen)
        # Airspeed and heading only: no MSG,4, since SBS has fields for ground speed and track alone
        msg4 = [x for x in seen.replace("}", "}\r\n").split("\r\n") if x.startswith("MSG,4,")]
        self.assertFalse([x for x in msg4 if ",C00001," in x or ",C00002," in x])
        # Bounded: too small a buffer gives 0 and an empty string, never a cut-off line
        py, c = self.pair(ref=REF)
        c.feed(uat_frame(), SENTRY, 1.0)
        self.assertEqual(c.feeds(0, 1.0, when, cap=40), ("", ""))
        self.assertTrue(all(c.feeds(0, 1.0, when)))

    def test_cpr_decoders_bit_identical(self):
        """bridge.py's own CPR decoding (cpr_pair, cpr_local) gives the C entry points' doubles bit for bit: random
        codes, pairs and references, including latitudes near 0 and +-87 and references beyond +-180."""
        dbl = sbcore_ffi.ctypes.c_double
        P = sbcore_ffi.ctypes.POINTER(dbl)
        LIB.sbd_cpr_global.argtypes = [sbcore_ffi.ctypes.c_char_p] * 2 + [dbl] * 2 + [P, P]
        LIB.sbd_cpr_surface.argtypes = [sbcore_ffi.ctypes.c_char_p] * 2 + [dbl] * 4 + [P, P]
        LIB.sbd_cpr_local.argtypes = [sbcore_ffi.ctypes.c_char_p] + [dbl] * 3 + [P, P]
        LIB.sbd_cpr_global.restype = LIB.sbd_cpr_surface.restype = sbcore_ffi.ctypes.c_int
        LIB.sbd_cpr_local.restype = None
        rng = random.Random(87)

        def msg(odd, yz, xz, tc):
            return sim.df17(0xABCDEF, (tc << 51) | (odd << 34) | (yz << 17) | xz)

        def code(lat):   # a 17-bit latitude code near lat in a 6-degree even zone
            return int((lat % 6.0) / 6.0 * 131072) & 0x1FFFF
        for i in range(20000):
            special = rng.choice((None, 0.0, 87.0, -87.0, 86.99, 87.001))
            y0 = code(special) if special is not None else rng.randrange(131072)
            y1, x0, x1 = rng.randrange(131072), rng.randrange(131072), rng.randrange(131072)
            ref = (rng.uniform(-90, 90), rng.uniform(-400, 400))
            te, to = rng.choice(((1.0, 2.0), (2.0, 1.0)))
            for tc, span in ((11, 360.0), (7, 90.0)):
                e, o = msg(0, y0, x0, tc), msg(1, y1, x1, tc)
                lat, lon = dbl(), dbl()
                if span == 360.0:
                    ok = LIB.sbd_cpr_global(e, o, te, to, lat, lon)
                    py = bridge.cpr_pair(e.hex(), o.hex(), te, to)
                else:
                    ok = LIB.sbd_cpr_surface(e, o, te, to, ref[0], ref[1], lat, lon)
                    py = bridge.cpr_pair(e.hex(), o.hex(), te, to, ref)
                self.assertEqual(py, (lat.value, lon.value) if ok else None, (i, tc, y0, x0, y1, x1, ref))
                LIB.sbd_cpr_local(e, span, ref[0], ref[1], lat, lon)
                self.assertEqual(bridge.cpr_local(e.hex(), span, *ref), (lat.value, lon.value), (i, tc, y0, x0, ref))

    def test_helpers(self):
        for data in (b'{"App":"ForeFlight","GDL90":{"port":4000}}', b"i-want-to-play-ffm-udp",
                     b'{"GDL90":{"port":"x"}}', b'{"GDL90":{"port":4001}}', b'{"App":"X","GDL90":{"port":0}}',
                     b'{"GDL90":{"port":true}}', b'{"GDL90":{"port":false}}',
                     # Ends right after a key: nothing may be read past the input
                     b'{"GDL90":', b'{"GDL90":{"port":',
                     b'{"Version":"1","GDL90":{"port":4000},"App":"ForeFlight","DeviceName":"ipad"}',
                     # Announced names become printable ASCII labels on every platform
                     '{"App":"Flüg EFB ✈","GDL90":{"port":4000}}'.encode(),
                     b'{"App":"A\\\\B","GDL90":{"port":4000}}',
                     # JSON escapes: a quote, a slash, \u escapes (printable ASCII kept), control characters
                     b'{"App":"say \\"hi\\" a\\/b \\u0041\\u00fc\\t.","GDL90":{"port":4000}}',
                     b'{"App":"' + b"N" * 100 + b'","GDL90":{"port":4000}}',
                     # A port has at most 5 digits; leading zeros are not JSON (once read as port 400)
                     b'{"GDL90":{"port":0004000}}', b'{"GDL90":{"port":400000}}', b'{"GDL90":{"port":65535}}',
                     # The whole number or nothing: not 4 from 4e3, 4000 from 4000.5 or 40 from "40 00" (open item O9)
                     b'{"GDL90":{"port":4e3}}', b'{"GDL90":{"port":4000.5}}', b'{"GDL90":{"port":4000.0}}',
                     b'{"GDL90":{"port":40 00}}', b'{"GDL90":{"port":4000x}}', b'{"GDL90":{"port":4000',
                     b'{"GDL90":{"port" : 4000 ,"x":1}}', b'{"GDL90":{"port":-4000}}', b'{"GDL90":{"port":"4000"}}',
                     b'{"GDL90":{"port":" 4000"}}', b'{"GDL90":{"port":"+4000"}}', b'{"GDL90":{"port":"4000.0"}}',
                     b'{"GDL90":{"port":"4_000"}}', b'{"GDL90":{"port":"65536"}}', b'{"GDL90":{"port":[4000]}}',
                     # Open item O11: only the top-level GDL90 object's own port counts; a repeated GDL90, App or
                     # port is ambiguous and rejected; escaped key names are the same names
                     b'{"x":{"GDL90":{"port":1111}},"GDL90":{"port":4000}}', b'{"GDL90":{"x":{"port":1111},"port":4000}}',
                     b'{"GDL90":{"port":1111,"port":4000}}', b'{"GDL90":{"port":4000},"GDL90":{"port":1111}}',
                     b'{"App":"A","App":"B","GDL90":{"port":4000}}', b'{"x":["GDL90",{"port":1111}],"GDL90":{"port":4000}}',
                     b'{"App":"a\\"GDL90\\":{\\"port\\":1111}","GDL90":{"port":4000}}',
                     b'{"GDL\\u0039\\u0030":{"p\\u006Frt":4000},"\\u0041pp":"E"}', b'{"GDL90":{"x":"}","port":4000}}',
                     b'{"GDL90":{"port":4000}} x', b'{"GDL90":{"port":4000}}  ', b'[{"GDL90":{"port":4000}}]',
                     b'{"App":5,"GDL90":{"port":4000}}', b'{"App":null,"GDL90":{"port":4000}}', b'{"GDL90":[4000]}',
                     b'{"GDL90":{"Port":4000}}', b'{"GDL90 ":{"port":4000}}', b'{"GDL90":{"port":4000,"x":[1,{"port":2}]}}',
                     # an escaped digit is a digit; nesting deeper than 32 (here also past Python's recursion) is
                     # rejected by every reader, never a crash (independent review after the closure phase)
                     b'{"GDL90":{"port":"\\u0034000"}}', b'{"GDL90":{"port":"4\\u00300\\u0030"}}',
                     b'{"GDL90":{"port":"\\u00304000"}}', b'{"GDL90":{"port":"4000\\n"}}',
                     b'{"x":' + b'[' * 30 + b']' * 30 + b',"GDL90":{"port":4000}}',
                     b'{"x":' + b'[' * 31 + b']' * 31 + b',"GDL90":{"port":4000}}',
                     b'{"x":' + b'[' * 2000 + b']' * 2000 + b',"GDL90":{"port":4000}}'):
            app_py, port_py = bridge.parse_announce(data)
            # The GUIs' copy (tools/discovery.py, kept free of the decoder's imports) must agree too.
            self.assertEqual(discovery.parse_announce(data), (app_py, port_py), data)
            app = sbcore_ffi.ctypes.create_string_buffer(64)
            port = LIB.sb_parse_announce(data, len(data), app, 64)
            self.assertEqual(port_py, None if port < 0 else port, data)
            if port_py:
                self.assertEqual(app_py, app.value.decode(), data)
        # A cut-off announcement is not read (open item O11: C reads the top-level object as a whole, as Python does)
        data = b'{"GDL90":{"port":4000},"App":  '
        app = sbcore_ffi.ctypes.create_string_buffer(64)
        self.assertEqual(LIB.sb_parse_announce(data, len(data), app, 64), -1)
        for js in ('{"Power":{"autoOnEnabled":false,"powerSavings":true}}', '{"Power":{"powerSavings":false}}',
                   '{"Power":', '{"Power":{"powerSavings":',
                   "null pagebuffer", '{"Power":{}}', '{"client":{"powerSavings":true}}',
                   # valid JSON with the keys nested or repeated: only the top-level Power's own member counts
                   '{"Power":{},"x":{"powerSavings":true}}', '{"a":{"Power":{"powerSavings":true}}}',
                   '{"Power":{"a":{"powerSavings":true}}}', '{"Power":{"powerSavings":true},"Power":{}}',
                   '{"Power":{"powerSavings":true,"powerSavings":false}}', '{"Power":{"powerSavings":true}} x',
                   '{"Power":{"powerSavings":trueX}}', ' {"Power": {"powerSavings" : false} } ',
                   '{"x":' + '[' * 40 + ']' * 40 + ',"Power":{"powerSavings":true}}'):
            py = bridge.power_savings_on(js)
            c = LIB.sb_power_savings_on(js.encode(), len(js))
            self.assertEqual(py, {1: True, 0: False, -1: None}[c], js)

    def test_announcement_structure_fuzz(self):
        """Open item O11: the C core, bridge.py and the GUI's copy (tools/discovery.py) read the same port and label
        from random valid JSON announcements that nest, repeat and escape the keys they look for, add other keys,
        values of every type and white space, and reject the same valid ones. Each is also broken (a cut, or another
        member made invalid: a wrong bracket, a bare word, a missing colon or comma): Python rejects those; C may
        still read them (O8, O9: unspecified), but only to the port the intact announcement has."""
        rng = random.Random(11)
        keys = ["GDL90", "port", "App", "x", "GDL9", "Port", "GDL\\u0039\\u0030", "p\\u006Frt", "\\u0041pp"]

        def ws():
            return rng.choice(["", "", " ", "\n\t "])

        def scalar():
            return rng.choice(["4000", "1", "65535", "65536", '"4000"', '"x"', "true", "null", "4e3", "-1", '"A}\\"{"',
                               '"' + "".join(rng.choice("AB \\u00e9") for _ in range(rng.randrange(4))) + '"'])

        def value(depth):
            r = rng.random()
            if depth < 3 and r < 0.3:
                return obj(depth + 1)
            if depth < 3 and r < 0.4:
                return "[" + ",".join(value(depth + 1) for _ in range(rng.randrange(3))) + "]"
            return scalar()

        def obj(depth, must=()):
            members = [(k, v) for k, v in must] + [(rng.choice(keys), value(depth)) for _ in range(rng.randrange(4))]
            rng.shuffle(members)
            return "{" + ",".join(f'{ws()}"{k}"{ws()}:{ws()}{v}{ws()}' for k, v in members) + "}"
        seen = {"port": 0, "none": 0}
        for i in range(3000):
            gdl = obj(1, [("port", rng.choice(["4000", '"4000"', "51234", "0"]))]) if rng.random() < 0.8 else value(1)
            text = ws() + obj(0, [("GDL90", gdl)] + ([("App", scalar())] if rng.random() < 0.5 else [])) + ws()
            data = text.encode()
            want = bridge.parse_announce(data)
            self.assertEqual(discovery.parse_announce(data), want, data)
            app = sbcore_ffi.ctypes.create_string_buffer(64)
            port = LIB.sb_parse_announce(data, len(data), app, 64)
            self.assertEqual(None if port < 0 else port, want[1], data)
            if want[1]:
                self.assertEqual(app.value.decode(), want[0], data)
            seen["port" if want[1] else "none"] += 1
            broken = rng.choice(['{"y":1]', "tru", "01", '{"a" 1}', "[1 2]", "1 2", '"x" "y"', "nul", "{", "]"])
            body = text.strip()
            for bad in (data[:rng.randrange(len(data.rstrip()))],   # always loses the closing brace
                        ("{" + f'"zz":{broken},' + body[1:]).encode() if body != "{}" else b"{"):
                self.assertEqual(bridge.parse_announce(bad), ("", None), bad)
                self.assertEqual(discovery.parse_announce(bad), ("", None), bad)
                port = LIB.sb_parse_announce(bad, len(bad), app, 64)
                self.assertIn(None if port < 0 else port, (None, want[1]), bad)
        self.assertGreater(min(seen.values()), 500, seen)

    def test_rs_matches_python(self):
        rng = random.Random(5)
        good = uat.rs_encode(bytes(rng.randrange(256) for _ in range(34)), 14)
        out = sbcore_ffi.ctypes.create_string_buffer(48)
        nerr = sbcore_ffi.ctypes.c_int()
        for _ in range(2000):
            cw = bytearray(good)
            for p in rng.sample(range(48), rng.randint(0, 10)):
                cw[p] ^= rng.randint(1, 255)
            py = uat.rs_correct(bytes(cw), 14)
            ok = LIB.sb_uat_correct(bytes(cw), 48, out, sbcore_ffi.ctypes.byref(nerr))
            self.assertEqual(py, (out.raw[:34], nerr.value) if ok else None)

    def test_rs_rejects_an_error_outside_the_shortened_block(self):
        """A block that is a codeword one symbol longer cut before its last (x^0) symbol has the syndromes of one
        error at x^254: a cyclic shift of a codeword, outside the transmitted block. Nothing in the block can be
        corrected to a codeword, so both decoders reject it (the C Chien search must stop at the block's end)."""
        rng = random.Random(254)
        out = sbcore_ffi.ctypes.create_string_buffer(48)
        nerr = sbcore_ffi.ctypes.c_int()
        for n, nroots in ((48, 14), (30, 12)):
            done = 0
            while done < 40:
                cw = uat.rs_encode(bytes(rng.randrange(256) for _ in range(n + 1 - nroots)), nroots)
                if not cw[-1]:
                    continue
                done += 1
                self.assertIsNone(uat.rs_correct(cw[:n], nroots), cw.hex())
                self.assertEqual(LIB.sb_uat_correct(cw[:n], n, out, sbcore_ffi.ctypes.byref(nerr)), 0, cw.hex())

    def test_null_emit_discards_output(self):
        """sbcore.h: emit may be NULL for sb_feed and sb_tick; relayed frames and reports are then discarded."""
        c = sbcore_ffi.CBridge(LIB, relay=True, ref=REF)
        null = sbcore_ffi.EMIT_FN()   # a NULL function pointer
        hb = gdl90.encode_heartbeat(True, 0)
        self.assertEqual(LIB.sb_feed(c.buf, hb, len(hb), sbcore_ffi.ip(SENTRY), 1.0, null, None), 1)
        u = sim.wrap_0x24(uat.rs_encode(sim.uat_payload(0xB00001, *REF, 5000, 100, 90, 0), uat.LONG_ROOTS))
        LIB.sb_feed(c.buf, u, len(u), sbcore_ffi.ip(SENTRY), 1.5, null, None)
        self.assertEqual(LIB.sb_tick(c.buf, 2.0, null, None), 1)

    def test_ghost_hint_needs_a_valid_ownship_altitude(self):
        """The ownship-ghost hint compares altitudes, so an ownship report without a valid altitude (0xFFF) never
        gives it, even when a target sits on the stale value. Control: the same target with a valid ownship
        altitude 25 ft away gives the hint after 10 s."""
        la, lo = REF
        target = sim.wrap_0x24(uat.rs_encode(sim.uat_payload(0xA1B2C3, la, lo, 101350, 100, 90, 0), uat.LONG_ROOTS))
        for own_alt, hint in ((101325, True), (None, False)):
            own = gdl90.encode_report(gdl90.Report(address=0, lat=la, lon=lo, alt_ft=own_alt, nic=8, nacp=8),
                                      gdl90.MSG_OWNSHIP)
            py, c = self.pair()
            logs = []
            py.log = logs.append
            for sec in range(15):
                for b in (py, c):
                    b.feed(own, SENTRY, 100.0 + sec)
                    b.feed(target, SENTRY, 100.2 + sec)
                    b.tick(100.5 + sec)
            got = [any("HINT" in m for m in logs), any("HINT" in m for m in c.logs)]
            self.assertEqual(got, [hint, hint], own_alt)

    def test_flight_export_names_and_partial_lines(self):
        """A one-character call sign is still followed by a space in the track name ("A A1B2C3"), and a line of
        a track that parses only partly (an altitude of 7 digits) adds no point, between two that do."""
        import xml.etree.ElementTree as ET
        ns = {"g": "http://www.topografix.com/GPX/1/1"}
        log = ("O,1800000000,33,-112,\n"
               "T,1800000000,A1B2C3,A,33.010000,-112.010000,5000\n"
               "T,1800000001,A1B2C3,A,33.500000,-112.500000,1234567\n"
               "T,1800000002,A1B2C3,A,33.010200,-112.010200,5000\n").encode()
        for impl in (bridge.flight_export, lambda data, kml: sbcore_ffi.flight_export(LIB, data, kml)):
            count, _, gpx = impl(log, False)
            trk = ET.fromstring(gpx).findall("g:trk", ns)
            self.assertEqual([t.find("g:name", ns).text for t in trk], ["Ownship", "A A1B2C3"])
            pts = trk[1].findall(".//g:trkpt", ns)
            self.assertEqual([p.get("lat") for p in pts], ["33.010000", "33.010200"])
            self.assertIn("<name>A A1B2C3</name>", impl(log, True)[2])

    def test_summary_truncation(self):
        """sb_summary at every capacity: the line cut at cap - 1 characters, NUL-terminated, and a return value
        below cap only when the whole line fit (sbcore.h). The value past that is not specified."""
        c = sbcore_ffi.CBridge(LIB)
        for t, d in uat_datagrams()[0][:40]:
            c.feed(d, SENTRY, t)
        full = c.summary().encode()
        LIB.sb_summary.restype = sbcore_ffi.ctypes.c_int
        for cap in range(1, len(full) + 3):
            buf = sbcore_ffi.ctypes.create_string_buffer(b"\xAA" * cap, cap)
            n = LIB.sb_summary(c.buf, buf, cap)
            self.assertEqual(buf.value, full[:cap - 1], cap)
            self.assertEqual(n < cap, len(full) < cap, cap)
            if n < cap:
                self.assertEqual(n, len(full))


if __name__ == "__main__":
    unittest.main()
