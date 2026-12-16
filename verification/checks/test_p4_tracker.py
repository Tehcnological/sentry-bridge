"""Position integrity, part 2: how the tracker turns 1090ES position messages into positions over time.

Requirements (no protocol specification defines these; they are the documented product behaviour):
- docs/Command-Line.md, sbdecode: "a 1090ES target gets lat and lon once an even and an odd position message
  arrive within 10 seconds. --ref LAT,LON gives the receiver's position ...: a single message then places an
  aircraft within 60 NM of it, and positions more than 300 NM from it are rejected" ("Positions use the bridge's
  tracker"). Changed in the closure phase (open item O2), docs/Command-Line.md now: "positions more than 300 NM
  from it are rejected ... A single message never places a new aircraft".
- SPECIFICATION-DECISIONS.md section 2: the Sentry's fix is the CPR reference for single-message decoding with
  NIC 1 to 11, else the fixed reference; "a reference wrong by more than about 120 NM decodes traffic in the wrong
  CPR zone" (180 NM half zone less the 60 NM placement radius).
- SPECIFICATION-DECISIONS.md section 4: local CPR decoding against the target's own last position while
  now - pos_t < 60, "far inside the 170 NM local radius"; core/sbdecode.h: "the bridge trusts it to 170 NM".

- SPECIFICATION-DECISIONS.md section 6: distance is haversine on a sphere of 3440.065 NM; "within" includes the
  limit, "under" and "beyond" exclude it; the 10 s pair window, 60 s own-position window, 170, 60 and 300 NM
  limits as stated there.

Expected positions come from the CPR oracle (verification/independent/cpr_reference.py). Distance limits are
tested at the CPR codes nearest below and nearest above each limit (verification/independent/p4a_boundary.py);
no code lands exactly on an irrational limit, and none within 1e-9 NM of one was needed (asserted). Time limits
are tested at exactly the limit and at the doubles (or 12 MHz ticks) either side.
"""
import json
import math
import subprocess
import unittest

import harness
import test_features as tf
from independent import adsb_builder as adsb
from independent import cpr_reference as cpr
from independent import p4a_boundary as pb

HALF_CODE = 90.0 / (1 << 23) + 1e-12
A = (40.0, -100.0)


def pos_msg(icao, pos, odd, feet=7000):
    return adsb.df17(icao, adsb.airborne_position_me(pos[0], pos[1], feet, odd))


def coded(pos, odd):
    """Where a message built for pos decodes (the reference at pos itself): the expected reported position."""
    yz, xz = adsb.cpr_airborne(pos[0], pos[1], odd)
    return cpr.local(yz, xz, odd, *pos)


def ident(icao):
    return adsb.df17(icao, adsb.identification_me(4, 0, "TRK1"))


def feed(b, msg, t):
    b.feed(harness.sentry_modes_datagram(msg), harness.SENTRY, t)


def report(b, icao, t):
    rs = [r for r in harness.reports(b.tick(t)) if r.address == icao]
    return (rs[0].lat, rs[0].lon) if rs else None


def at(got, want):
    return got is not None and abs(got[0] - want[0]) <= HALF_CODE and abs((got[1] - want[1] + 180) % 360 - 180) <= HALF_CODE


def sbdecode(lines, ref=None):
    """Run the sbdecode CLI; returns the decoded JSON objects in order."""
    cmd = [harness.os.environ["SBDECODE_BIN"]] + ([f"--ref={ref[0]},{ref[1]}"] if ref else [])
    out = subprocess.run(cmd, input="".join(l + "\n" for l in lines), capture_output=True, text=True, check=True).stdout
    return [json.loads(l) for l in out.splitlines() if l.strip()]


def avr(msg, t=None):
    """AVR line; with t, dump1090's 12 MHz receive timestamp ("@" and 12 hex digits)."""
    return (f"@{round(t * 12e6):012X}" if t is not None else "*") + msg.hex().upper() + ";"


def avr_ticks(msg, ticks):
    """AVR line with an explicit 12 MHz receive timestamp."""
    return f"@{ticks:012X}" + msg.hex().upper() + ";"


def last_pos(objs, icao):
    ps = [(o["lat"], o["lon"]) for o in objs if o.get("icao") == f"{icao:06X}" and "lat" in o]
    return ps[-1] if ps else None


class TestPairWindow(unittest.TestCase):
    """docs/Command-Line.md: an even and an odd message "within 10 seconds" give a position (no reference, no
    earlier position); "within" includes 10 s (SPECIFICATION-DECISIONS section 6). Second message at 0.5 s, the
    double just below 10 s, exactly 10 s and the double just above (times are binary doubles: 100.0 and 110.0),
    and 30 s. sbdecode: dump1090 12 MHz timestamps, exactly 120,000,000 ticks apart and one tick either side."""

    TIMES = ((100.5, True), (math.nextafter(110.0, 0.0), True), (110.0, True), (math.nextafter(110.0, 200.0), False),
             (130.0, False))

    def test_bridges(self):
        for t2, placed in self.TIMES:
            for odd_first in (False, True):
                for name, b in harness.both_bridges().items():
                    icao = 0x710001
                    feed(b, pos_msg(icao, A, int(odd_first)), 100.0)
                    feed(b, pos_msg(icao, A, int(not odd_first)), t2)
                    got = report(b, icao, t2)
                    want = coded(A, int(not odd_first))
                    self.assertEqual(at(got, want), placed, (name, t2 - 100.0, odd_first, got))
                    if not placed:
                        self.assertIsNone(got, (name, t2 - 100.0, odd_first))

    def test_sbdecode_with_receive_timestamps(self):
        t0 = 1_200_000_000                                   # 100 s at 12 MHz
        for ticks, placed in ((119_999_999, True), (120_000_000, True), (120_000_001, False)):
            icao = 0x710002
            objs = sbdecode([avr_ticks(pos_msg(icao, A, 0), t0), avr_ticks(pos_msg(icao, A, 1), t0 + ticks)])
            got = last_pos(objs, icao)
            self.assertEqual(at(got, coded(A, 1)), placed, (ticks, got))
            if not placed:
                self.assertIsNone(got, ticks)


class TestOwnPositionWindow(unittest.TestCase):
    """SPECIFICATION-DECISIONS sections 4 and 6: a single message is decoded against the target's own last
    position while that position is under 60 s old (exactly 60 s: not used). The target is kept alive by
    identification messages; no reference and no recent pair, so only the own-position decode can place the new
    message. pos_t = 100.5; the message at 130.5, the double just below 160.5, exactly 160.5, the double just
    above, and 160.51."""

    def test_age_boundary(self):
        B = tf.offset(A, 0.0, 1.0)
        for t, placed in ((130.5, True), (math.nextafter(160.5, 0.0), True), (160.5, False),
                          (math.nextafter(160.5, 200.0), False), (160.51, False)):
            for name, b in harness.both_bridges().items():
                icao = 0x720001
                feed(b, pos_msg(icao, A, 0), 100.0)
                feed(b, pos_msg(icao, A, 1), 100.5)          # pos_t = 100.5
                self.assertTrue(at(report(b, icao, 100.5), coded(A, 1)), name)
                for k in range(105, 161, 5):
                    if k < t:
                        feed(b, ident(icao), float(k))
                        b.tick(float(k))
                feed(b, pos_msg(icao, B, 1), t)
                got = report(b, icao, t)
                self.assertEqual(at(got, coded(B, 1)), placed, (name, t - 100.5, got))
                if not placed:
                    self.assertIsNone(got, (name, t - 100.5))


BEARINGS = tuple(float(b) for b in range(0, 360, 45))


class TestOwnPositionRadius(unittest.TestCase):
    """core/sbdecode.h and SPECIFICATION-DECISIONS section 6: a single message decoded against the target's own
    position (under 60 s old) is accepted within 170 NM of it. 45 s after the pair (past the 30 s jump-gate
    window): the even CPR codes whose decoded position is nearest below and nearest above 170 NM from the
    target's position, on eight bearings (section 6 metric; p4a_boundary). Below: placed where it decodes.
    Above: not placed (no reference, no pair)."""

    def test_radius(self):
        P = cpr.global_airborne(*adsb.cpr_airborne(*A, 0), *adsb.cpr_airborne(*A, 1), True)
        bad, skipped = [], 0
        for bearing in BEARINGS:
            below, above, sk = pb.straddle(pb.cpr_local_cands(pb.offset(P, bearing, 170.0), 0, P), P, 170.0)
            skipped += sk
            for (codes, pos, d), placed in ((below, True), (above, False)):
                for name, b in harness.both_bridges().items():
                    icao = 0x730001
                    feed(b, pos_msg(icao, A, 0), 100.0)
                    feed(b, pos_msg(icao, A, 1), 100.5)
                    for t in (110.0, 120.0, 130.0, 140.0):
                        feed(b, ident(icao), t)
                    feed(b, pb.airborne_msg(icao, *codes, 0), 145.5)
                    got = report(b, icao, 145.5)
                    if at(got, pos) != placed or (not placed and got is not None):
                        bad.append((name, bearing, round(d, 9), got))
        self.assertEqual(skipped, 0)
        self.assertEqual(bad, [], "(impl, bearing, distance NM, reported)")


class TestReferencePlacement(unittest.TestCase):
    """A single airborne message of a new target, placed against the fixed reference (--ref) or the Sentry's fix
    (NIC 8): accepted within 60 NM of it (docs/Command-Line.md; SPECIFICATION-DECISIONS section 6). Exact
    boundary: on eight bearings, even and odd, the CPR codes whose position decoded against the reference is
    nearest below and nearest above 60 NM. The Sentry's fix is the reference as its GDL90 codes place it. Plus
    1 and 30 NM (placed) and 100 NM (not).

    Changed in the closure phase (open item O2): the reference no longer places a single message, at any of these
    distances. The opposite-parity message at the decoded position then completes a pair, which is placed where
    the pair decodes (newest message), since every case is within the 300 NM global limit."""

    CASES = ((1.0, True), (30.0, True), (100.0, False))
    REF_OWN = pb.gdl90_quantized(tf.OWN)

    def inputs(self, ref):
        """(codes, odd, decoded position, distance, placed) for every case against ref."""
        out, skipped = [], 0
        for bearing in BEARINGS:
            for odd in (0, 1):
                for nm, placed in self.CASES:
                    yz, xz = adsb.cpr_airborne(*pb.offset(ref, bearing, nm), odd)
                    pos = cpr.local(yz, xz, odd, *ref)
                    out.append(((yz, xz), odd, pos, pb.dist_nm(ref, pos), placed))
                below, above, sk = pb.straddle(pb.cpr_local_cands(pb.offset(ref, bearing, 60.0), odd, ref), ref, 60.0)
                skipped += sk
                out += [(below[0], odd, below[1], below[2], True), (above[0], odd, above[1], above[2], False)]
        self.assertEqual(skipped, 0)
        return out

    @staticmethod
    def partner(codes, odd, pos):
        """The opposite-parity codes at pos, and where the pair decodes with them as the newest message."""
        other = adsb.cpr_airborne(*pos, 1 - odd)
        even, odd_codes = (codes, other) if odd == 0 else (other, codes)
        return other, cpr.global_airborne(*even, *odd_codes, odd == 0)

    def check(self, use_ownship):
        bad = []
        ref = self.REF_OWN if use_ownship else tf.OWN
        for codes, odd, pos, d, _ in self.inputs(ref):
            other, want = self.partner(codes, odd, pos)
            self.assertIsNotNone(want, (round(d, 9), odd))
            for name in ("python", "c"):
                b = harness.both_bridges(**({} if use_ownship else {"ref": tf.OWN}))[name]
                if use_ownship:
                    b.feed(tf.ownship(nic=8, nacp=9), harness.SENTRY, 10.0)
                feed(b, pb.airborne_msg(0x740001, *codes, odd), 10.1)
                got = report(b, 0x740001, 10.5)
                if got is not None:
                    bad.append((name, round(d, 9), odd, "single", got))
                feed(b, pb.airborne_msg(0x740001, *other, 1 - odd), 10.6)
                got = report(b, 0x740001, 11.0)
                if not at(got, want):
                    bad.append((name, round(d, 9), odd, "pair", got))
        return bad

    def test_fixed_reference(self):
        self.assertEqual(self.check(False), [], "(impl, distance NM, odd, message, reported)")

    def test_ownship_fix(self):
        self.assertEqual(self.check(True), [], "(impl, distance NM, odd, message, reported)")

    def test_sbdecode_reference(self):
        bad = []
        for codes, odd, pos, d, _ in self.inputs(tf.OWN):
            other, want = self.partner(codes, odd, pos)
            single = avr(pb.airborne_msg(0x740002, *codes, odd))
            got = last_pos(sbdecode([single], ref=tf.OWN), 0x740002)
            if got is not None:
                bad.append((round(d, 9), odd, "single", got))
            got = last_pos(sbdecode([single, avr(pb.airborne_msg(0x740002, *other, 1 - odd))], ref=tf.OWN), 0x740002)
            if not at(got, want):
                bad.append((round(d, 9), odd, "pair", got))
        self.assertEqual(bad, [], "(distance NM, odd, message, reported)")


class TestGlobalRange(unittest.TestCase):
    """A pair (global decoding) is rejected beyond 300 NM of the reference when one exists (docs/Command-Line.md
    for sbdecode; SPECIFICATION-DECISIONS section 6 for the bridges, --ref or the Sentry's fix). Exact boundary:
    on eight bearings, the even/odd code pairs whose decoded position (odd newest) is nearest below and nearest
    above 300 NM. Below: reported there; above: not reported. Plus 150 NM (placed) and 600 NM (not)."""

    def inputs(self, ref):
        out, skipped = [], 0
        for bearing in BEARINGS:
            for nm, placed in ((150.0, True), (600.0, False)):
                (e, o), pos = next(pb.cpr_pair_cands(pb.offset(ref, bearing, nm), span=0))
                out.append((e, o, pos, pb.dist_nm(ref, pos), bearing, placed))
            below, above, sk = pb.straddle(pb.cpr_pair_cands(pb.offset(ref, bearing, 300.0)), ref, 300.0)
            skipped += sk
            out += [(*below[0], below[1], below[2], bearing, True), (*above[0], above[1], above[2], bearing, False)]
        self.assertEqual(skipped, 0)
        return out

    def test_bridges(self):
        bad = []
        for use_ownship in (False, True):
            ref = pb.gdl90_quantized(tf.OWN) if use_ownship else tf.OWN
            for e, o, pos, d, bearing, placed in self.inputs(ref):
                for name in ("python", "c"):
                    b = harness.both_bridges(**({} if use_ownship else {"ref": tf.OWN}))[name]
                    if use_ownship:
                        b.feed(tf.ownship(nic=8, nacp=9), harness.SENTRY, 10.0)
                    feed(b, pb.airborne_msg(0x750003, *e, 0), 10.1)
                    feed(b, pb.airborne_msg(0x750003, *o, 1), 10.3)
                    got = report(b, 0x750003, 10.5)
                    if at(got, pos) != placed or (not placed and got is not None):
                        bad.append((name, use_ownship, bearing, round(d, 9), got))
        self.assertEqual(bad, [], "(impl, ownship reference, bearing, distance NM, reported)")

    def test_sbdecode(self):
        """The output line of the second (odd) message: a position there only when the pair is accepted."""
        bad = []
        for e, o, pos, d, bearing, placed in self.inputs(tf.OWN):
            objs = sbdecode([avr(pb.airborne_msg(0x750001, *e, 0)), avr(pb.airborne_msg(0x750001, *o, 1))], ref=tf.OWN)
            last = objs[-1]
            got = (last["lat"], last["lon"]) if "lat" in last else None
            if at(got, pos) != placed or (not placed and got is not None):
                bad.append((bearing, round(d, 9), got))
        self.assertEqual(bad, [], "(bearing, distance NM, position on the odd message's line)")


class TestSbdecodeGlobalRange(unittest.TestCase):
    """O2 (SPECIFICATION-DECISIONS section 6): sbdecode with --ref, a target 302 NM away."""

    def run_range(self, cases):
        bad = []
        for nm, placed in cases:
            for bearing in (0.0, 90.0, 180.0, 270.0):
                tgt = tf.offset(tf.OWN, bearing, nm)
                icao = 0x750001
                objs = sbdecode([avr(pos_msg(icao, tgt, 0)), avr(pos_msg(icao, tgt, 1))], ref=tf.OWN)
                got = last_pos(objs, icao)
                if at(got, coded(tgt, 1)) != placed or (not placed and got is not None):
                    bad.append((nm, bearing, got))
        return bad

    def test_just_beyond_300_nm(self):
        # Fixed in the closure phase (open item O2): one message no longer places a new target.
        # Former suspected defect: docs/Command-Line.md says positions more than 300 NM from --ref are rejected. Observed:
        # at 302 NM east or west the first (even) message is placed alone against the reference, in the CPR zone
        # next to the true one, about 59.5 NM from the reference and 361 NM from the aircraft (see
        # TestNoAliasPlacement).
        self.assertEqual(self.run_range(((302.0, False),)), [])


class TestNoAliasPlacement(unittest.TestCase):
    """Local CPR decoding is right only while the target is within half a zone (about 180 NM airborne) of the
    reference (Riddle, locally unambiguous decoding; core/sbdecode.h). A target 302 to 418 NM from the
    reference is sent as a single message, even or odd, five bearings: its locally decoded position lands one
    zone (about 360 NM) closer, inside the 60 NM placement radius. A report, if any, must be at the true
    position; not reporting it is the only correct outcome from one message."""

    def wrong(self):
        bad = []
        for nm in (302.0, 330.0, 360.0, 400.0, 418.0):
            for bearing in (0.0, 45.0, 90.0, 180.0, 270.0):
                tgt = tf.offset(tf.OWN, bearing, nm)
                for odd in (0, 1):
                    for use_own in (False, True):
                        for name, b in harness.both_bridges(**({} if use_own else {"ref": tf.OWN})).items():
                            if use_own:
                                b.feed(tf.ownship(nic=8, nacp=9), harness.SENTRY, 10.0)
                            feed(b, pos_msg(0x760001, tgt, odd), 10.1)
                            got = report(b, 0x760001, 10.5)
                            if got is not None and not at(got, coded(tgt, odd)):
                                bad.append((name, use_own, nm, bearing, odd, round(tf.dist_nm(got, tgt), 1)))
                    got = last_pos(sbdecode([avr(pos_msg(0x760002, tgt, odd))], ref=tf.OWN), 0x760002)
                    if got is not None and not at(got, coded(tgt, odd)):
                        bad.append(("sbdecode", True, nm, bearing, odd, round(tf.dist_nm(got, tgt), 1)))
        return bad

    def test_single_message_beyond_half_zone(self):
        # Fixed in the closure phase (open item O2): one message no longer places a new target.
        # Former suspected defect: DO-260B / Riddle local decoding is valid only within half a zone of the reference;
        # expected: no report (or the true position). Observed in both bridges (fixed reference and ownship fix)
        # and sbdecode: the aircraft is reported 12 to 60 NM from the reference, 361 to 369 NM from where it is,
        # until a pair arrives (a pair is then rejected by the global range check). The 60 NM radius plus the
        # 300 NM global limit add up to one zone, so they cannot catch it.
        self.assertEqual(self.wrong(), [])


if __name__ == "__main__":
    unittest.main()
