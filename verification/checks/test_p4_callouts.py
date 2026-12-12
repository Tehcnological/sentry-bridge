"""Pass-4 requirement checks for traffic callouts (author C).

Requirements: core/sbcore.h sb_callouts (SB_CALLOUT_NM 2.0, SB_CALLOUT_FT 1000, SB_CALLOUT_CLEAR_NM 3.0,
SB_CALLOUT_CLEAR_FT 1500; reported, airborne, fresh altitude; ownship fix no older than 10 s with NIC and NACp
5 or better, altitude, true track or heading; without an Ownship ICAO a target within 0.2 NM and 300 ft is
skipped; whole lines only, a target that does not fit is called next time), docs/GUI-Controls.md "Traffic
callouts", SPECIFICATION-DECISIONS.md sections 2 and 4. "Within" is read as inclusive, as for the 1000 ft limit
in the existing checks; "past" as strictly beyond.

Expected values: distances, bearings and offsets on a sphere (independent/p4c_formats.py); 1090ES positions are
CPR-coded to about 5 m, so distance cases sit 0.02 NM from a limit, which also covers the difference between a
spherical and an ellipsoidal distance at 2 NM (under 0.5 %). Altitudes are 25 ft codes, so altitude cases sit
exactly at a limit and one code either side. Both bridges (Python reference and C core) are driven end to end.
"""
import re
import unittest

import harness
import p4c_common as C
from independent import p4c_formats as F

LINE = re.compile(r"Traffic, (\d+) o'clock, (\d+\.\d) miles, (.+)\n")


def say(name, target_nm, target_ft, bearing=90.0, own_at=C.OWN, own_ft=5000, icao=0xA70001, t=10.0, b=None,
        **own_kw):
    """One ownship report and one target position pair, then tick and callouts as the platform does."""
    b = b or C.new(name)
    tgt = F.offset(own_at, bearing, target_nm)
    C.feed(b, [C.own(*own_at, alt_ft=own_ft, **own_kw)] + C.pair(icao, *tgt, target_ft), t)
    b.tick(t + 0.5)
    return b.callouts(t + 0.5)


class TestCalloutDistanceEveryBearing(unittest.TestCase):
    """REQ-P4C-CALLOUT-ZONE: the 2 NM limit is a distance, the same in every direction and at any latitude (a
    distance taken in raw degrees, or without the cos(latitude) factor on longitude, fails east-west or at 60 N).
    Boundary: 1.98 NM called, 2.02 NM not, at 8 bearings and two ownship latitudes; the spoken distance is
    within 0.05 NM (one decimal) of the true distance."""

    def test_limit_in_every_direction(self):
        for own_at in ((33.5, -112.0), (60.0, 10.0)):
            for bearing in range(0, 360, 45):
                for nm, said in ((1.98, True), (2.02, False)):
                    for name in C.NAMES:
                        text = say(name, nm, 5000, float(bearing), own_at=own_at)
                        case = (name, own_at, bearing, nm, text)
                        self.assertEqual(bool(text), said, case)
                        if said:
                            m = LINE.fullmatch(text)
                            self.assertIsNotNone(m, case)
                            want = F.dist_nm(own_at, F.offset(own_at, bearing, nm))
                            self.assertLessEqual(abs(float(m.group(2)) - want), 0.0501, case)


class TestCalloutAltitudeLimits(unittest.TestCase):
    """REQ-P4C-CALLOUT-ZONE: 1000 ft above and below ownship, inclusive, with an ownship altitude that is not a
    multiple of 100 ft (2475 ft). Boundary: differences of 975, 1000 (called) and 1025 ft (not called), above and
    below. Heights round to the nearest 100 ft: 975 and 1000 ft above are both "1000 feet above"."""

    def test_limit_above_and_below(self):
        for diff, said in ((975, True), (1000, True), (1025, False), (-975, True), (-1000, True), (-1025, False)):
            for name in C.NAMES:
                text = say(name, 1.0, 2475 + diff, own_ft=2475)
                self.assertEqual(bool(text), said, (name, diff, text))
                if said and diff > 0:
                    self.assertTrue(text.endswith(", 1000 feet above\n"), (name, diff, text))


class TestClockHourBoundaries(unittest.TestCase):
    """REQ-P4C-CALLOUT-CLOCK: the clock position is the bearing relative to ownship's true track rounded to the
    nearest 30 degrees (12 for 0). Every hour boundary (15 + 30k degrees relative), 1 degree below and above,
    with ownship tracks that are not whole degrees (GDL90 track codes 1 and 129: 1.40625 and 181.40625 degrees,
    360/256 per code), so the relative bearing crosses 360 for some cases. Exactly half-way is left open by the
    documentation."""

    def test_one_degree_either_side_of_every_boundary(self):
        for code in (1, 129):
            track = code * 360 / 256
            for k in range(12):
                for rel in (15 + 30 * k - 1.0, 15 + 30 * k + 1.0):
                    want = round(rel / 30) % 12 or 12
                    bearing = (track + rel) % 360
                    for name in C.NAMES:
                        text = say(name, 1.0, 5000, bearing, track=track)
                        self.assertTrue(text.startswith(f"Traffic, {want} o'clock,"), (name, code, rel, text))


class TestCalloutClearing(unittest.TestCase):
    """REQ-P4C-CALLOUT-CLEAR: once called, a target is called again only after it has gone past 3 NM or 1500 ft
    (or stopped being reported). Distance at bearings 0 and 270 (2.98 NM stays, 3.02 NM clears); altitude above
    and below (1475 and 1500 ft stay, 1525 ft clears). Positions 10 s apart keep every move under the 900 kt
    position-jump limit, so the target stays reported."""

    def run_leave(self, name, leave_nm, leave_ft, bearing):
        b = C.new(name)
        first = say(name, 1.5, 5000, bearing, b=b, t=10.0)
        away = say(name, leave_nm, leave_ft, bearing, b=b, t=20.0)
        back = say(name, 1.5, 5000, bearing, b=b, t=30.0)
        return first, away, back

    def test_distance_clearing(self):
        for bearing in (0.0, 270.0):
            for leave, again in ((2.98, False), (3.02, True)):
                for name in C.NAMES:
                    first, away, back = self.run_leave(name, leave, 5000, bearing)
                    case = (name, bearing, leave)
                    self.assertTrue(first, case)
                    self.assertEqual(away, "", case)
                    self.assertEqual(bool(back), again, case + (back,))

    def test_altitude_clearing(self):
        for diff, again in ((1475, False), (1500, False), (1525, True), (-1475, False), (-1500, False),
                            (-1525, True)):
            for name in C.NAMES:
                first, away, back = self.run_leave(name, 1.5, 5000 + diff, 90.0)
                case = (name, diff)
                self.assertTrue(first, case)
                self.assertEqual(away, "", case)
                self.assertEqual(bool(back), again, case + (back,))


class TestCalloutStoppedBeingReported(unittest.TestCase):
    """REQ-P4C-CALLOUT-CLEAR with REQ-STALE-DEFAULT: a called target that stops being reported (last position more
    than 15 s old) is called again when it returns; at exactly 15 s it is still reported, so its return is not a
    new approach. The platform calls tick and sb_callouts once a second, with an ownship report each second."""

    def run_gap(self, name, last_check):
        b = C.new(name)
        icao = 0xA70002
        tgt = F.offset(C.OWN, 90.0, 1.5)
        C.feed(b, [C.own()], 10.0)
        C.feed(b, C.pair(icao, *tgt), 10.0)                        # even at 10.0, odd at 10.25
        b.tick(10.5)
        first = b.callouts(10.5)
        said = []
        t = 11.25
        checks = [11.25 + k for k in range(15)] + ([last_check] if last_check != 25.25 else [])
        for t in checks:                                          # up to position age 15.0 (25.25) or 15.25
            C.feed(b, [C.own()], t)
            b.tick(t)
            said.append(b.callouts(t))
        C.feed(b, C.pair(icao, *tgt), t, step=0.0)              # it returns
        C.feed(b, [C.own()], 26.0)
        b.tick(26.0)
        return first, said, b.callouts(26.0)

    def test_called_again_only_after_it_stopped_being_reported(self):
        for name in C.NAMES:
            first, between, again = self.run_gap(name, 25.25)
            self.assertTrue(first, name)
            self.assertEqual(between, [""] * len(between), name)
            self.assertEqual(again, "", (name, "position age reached exactly 15 s"))
            first, between, again = self.run_gap(name, 25.5)
            self.assertTrue(first and not any(between), name)
            self.assertTrue(again.startswith("Traffic, 3 o'clock,"), (name, "position age reached 15.25 s", again))


class TestCalloutConditionsOneAtATime(unittest.TestCase):
    """REQ-P4C-CALLOUT-CONDITIONS: each condition of the compound rule matters on its own. Every pair below differs
    in one input and must differ in outcome: ownship fix age 10.0 s (called) and 10.25 s (silent); ownship
    altitude available and invalid (code 0xFFF, ICD 3.5.1.4); target reported and lost (a position that implies
    more than 900 kt is rejected and the target is not reported until a fresh position passes, sbcore.h
    sb_target.lost, SPECIFICATION-DECISIONS.md section 3)."""

    def fix_age_case(self, name, age):
        b = C.new(name)
        C.feed(b, [C.own()], 0.0)
        C.feed(b, C.pair(0xA70003, *F.offset(C.OWN, 90.0, 1.5)), 9.5)
        b.tick(age)
        return bool(b.callouts(age))

    def test_ownship_fix_age(self):
        for age, said in ((9.75, True), (10.25, False)):
            for name in C.NAMES:
                self.assertEqual(self.fix_age_case(name, age), said, (name, age))

    def test_ownship_fix_exactly_10_s_old(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6).
        """Boundary: a fix exactly 10 s old is "no older than 10 s" (sbcore.h) and not "older than 10 s"
        (SPECIFICATION-DECISIONS.md section 2), so it is used."""
        # SUSPECTED DEFECT: core/sbcore.h sb_callouts "Needs ownship's fix (no older than 10 s ...)": expected a
        # callout with the fix exactly 10.0 s old; observed silence in both bridges (the limit is applied as
        # age < 10 s). Same boundary in sb_flight_points (test_p4_flightlog).
        for name in C.NAMES:
            self.assertTrue(self.fix_age_case(name, 10.0), name)

    def test_ownship_altitude(self):
        for own_ft, said in ((5000, True), (None, False)):
            for name in C.NAMES:
                self.assertEqual(bool(say(name, 1.5, 5000, own_ft=own_ft)), said, (name, own_ft))

    def test_lost_target_is_not_called(self):
        icao = 0xA70004
        for jump_at, said in ((10.5, False), (30.0, True)):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, [C.own()] + C.pair(icao, *F.offset(C.OWN, 90.0, 5.0)), 10.0)   # accepted, 5 NM away
                b.tick(10.25)
                self.assertEqual(b.callouts(10.25), "", name)
                # 3.5 NM closer: 0.5 s later implies over 20,000 kt (rejected); 20 s later 630 kt (accepted)
                C.feed(b, [C.own()] + C.pair(icao, *F.offset(C.OWN, 90.0, 1.5)), jump_at)
                reported = icao in C.report_addresses(b.tick(jump_at + 0.75))
                self.assertEqual(reported, said, (name, jump_at))
                self.assertEqual(bool(b.callouts(jump_at + 0.75)), said, (name, jump_at))


class TestOwnTransponderSuppression(unittest.TestCase):
    """REQ-P4C-CALLOUT-OWN-TRANSPONDER: without an Ownship ICAO a target within 0.2 NM and 300 ft of ownship is
    taken for ownship's own transponder and not called. Boundaries: 0.18 NM skipped, 0.22 NM called; 275 and
    300 ft skipped, 325 ft called, above and below. With an Ownship ICAO configured the rule does not apply (the
    same close target is called), and the configured address itself is never traffic."""

    def test_without_ownship_icao(self):
        for nm, diff, said in ((0.18, 0, False), (0.22, 0, True), (0.10, 275, False), (0.10, -275, False),
                               (0.10, 325, True), (0.10, -325, True)):
            for name in C.NAMES:
                text = say(name, nm, 5000 + diff)
                self.assertEqual(bool(text), said, (name, nm, diff, text))

    def test_without_ownship_icao_exactly_300_ft(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6).
        """Boundary: exactly 300 ft above or below, 0.1 NM away, is "within 0.2 NM and 300 ft"."""
        # SUSPECTED DEFECT (or ambiguity): core/sbcore.h sb_callouts "a target within 0.2 NM and 300 ft is taken
        # for ownship's own transponder and skipped". The same comment's "within SB_CALLOUT_NM and SB_CALLOUT_FT"
        # is inclusive (1000 ft exactly is called, test_features). Expected no callout at exactly 300 ft;
        # observed "Traffic, 3 o'clock, 0.1 miles, 300 feet above" (and below) in both bridges: the 300 ft
        # limit is exclusive.
        for diff in (300, -300):
            for name in C.NAMES:
                self.assertEqual(say(name, 0.10, 5000 + diff), "", (name, diff))

    def test_with_ownship_icao(self):
        for nm, diff in ((0.10, 0), (0.18, 300)):
            for name in C.NAMES:
                b = C.new(name, ownship_icao=0x123456)
                self.assertTrue(say(name, nm, 5000 + diff, b=b), (name, nm, diff))
        for own_icao, said in ((0xA70001, False), (0x123456, True)):
            for name in C.NAMES:
                b = C.new(name, ownship_icao=own_icao)
                self.assertEqual(bool(say(name, 1.0, 5000, icao=0xA70001, b=b)), said, (name, hex(own_icao)))


class TestCalloutBuffer(unittest.TestCase):
    """REQ-P4C-CALLOUT-BUFFER (C core, sb_callouts cap): whole lines only, NUL-terminated within cap, return value
    the length written, nothing written at or beyond cap; a target that does not fit is called on the next call,
    and every target is called exactly once over the two calls. Every cap from 0 to the full length + 2."""

    def scenario(self):
        b = harness.c_bridge()
        C.feed(b, [C.own()] + C.pair(0xA70011, *F.offset(C.OWN, 90.0, 1.0)) +
               C.pair(0xA70012, *F.offset(C.OWN, 270.0, 1.5), 5500), 10.0)
        b.tick(10.75)
        return b

    def call(self, b, now, cap):
        return C.with_sentinel(cap, lambda raw, n: b.lib.sb_callouts(b.buf, now, raw, n))

    def test_every_cap(self):
        full = self.scenario().callouts(10.75)
        lines = full.splitlines(keepends=True)
        self.assertEqual(len(lines), 2, full)
        for cap in range(0, len(full) + 3):
            b = self.scenario()
            rc, raw = self.call(b, 10.75, cap)
            self.assertEqual(raw[cap:], b"\xAA" * 16, cap)
            if cap == 0:
                self.assertEqual((rc, raw[:0]), (0, b""), cap)
                text = ""
            else:
                text = raw[:raw.index(b"\0")].decode() if b"\0" in raw[:cap] else None
                self.assertIsNotNone(text, (cap, "not NUL-terminated within cap"))
                self.assertEqual(rc, len(text), cap)
            got = text.splitlines(keepends=True)
            self.assertTrue(all(g in lines for g in got) and len(set(got)) == len(got), (cap, text))
            if cap >= len(full) + 1:
                self.assertEqual(sorted(got), sorted(lines), cap)
            C.feed(b, [C.own()], 11.75)
            b.tick(11.75)
            rest = b.callouts(11.75).splitlines(keepends=True)
            self.assertEqual(sorted(got + rest), sorted(lines), (cap, text, rest))


if __name__ == "__main__":
    unittest.main()
