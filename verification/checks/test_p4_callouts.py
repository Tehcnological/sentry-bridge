"""Pass-4 requirement checks for traffic callouts (author C).

Requirements: core/sbcore.h sb_callouts (SB_CALLOUT_NM 2.0, SB_CALLOUT_FT 1000, SB_CALLOUT_CLEAR_NM 3.0,
SB_CALLOUT_CLEAR_FT 1500; reported, airborne, fresh altitude; ownship fix no older than 10 s with NIC and NACp
5 or better, altitude, true track or heading; without an Ownship ICAO a target within 0.2 NM and 300 ft is
skipped; whole lines only, a target that does not fit is called next time), docs/GUI-Controls.md "Traffic
callouts", SPECIFICATION-DECISIONS.md sections 2, 4 and 6 (distance: haversine on a 3440.065 NM sphere; "within"
includes its limit, "past", "beyond" and "older than" exclude it; the latest message is the current state of a
field).

Boundaries are hit exactly where the encodings allow. Distances: ownship on the GDL90 24-bit grid and UAT targets
on the same n * 360 / 2^24 degree grid (both exact in binary), or 1090ES pairs with exact CPR codes, so every
target position is known exactly; for each limit the representable positions nearest inside and nearest outside
(p4c_common.boundaries) are checked, none within 1e-9 NM of the limit. Altitudes are 25 ft codes, so altitude
cases sit at the limit and one code either side. Times are the double just below, exactly at and just above each
limit (math.nextafter). Both bridges (Python reference and C core) are driven end to end.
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


def say_at(name, boundary, side, feet=5000, icao=0xA70001, t=10.0, b=None):
    """Ownship at the boundary's exact codes, the target at one side of it, then tick and callouts."""
    b = b or C.new(name)
    dgs = [C.own(codes=boundary.own_codes)] + side.datagrams(icao, feet)
    C.feed(b, dgs, t)
    now = t + 0.25 * len(dgs)
    b.tick(now)
    return b.callouts(now)


class TestCalloutDistanceBoundary(unittest.TestCase):
    """REQ-P4C-CALLOUT-ZONE: within 2 NM (inclusive) by the documented metric, in every direction and at any
    latitude. Boundary: for each case of p4c_common.boundaries(2.0) (UAT near bearings 0, 90, 225 and 1090ES near
    0, ownship at 33.5 N and 60 N) the representable position nearest inside is called and the nearest outside is
    not; the spoken distance is the true one to one decimal ("2.0 miles")."""

    def test_nearest_inside_and_outside(self):
        cases, left_out = C.boundaries(2.0)
        self.assertEqual(len(cases), 8)
        for bd in cases:
            for side, said in ((bd.below, True), (bd.above, False)):
                for name in C.NAMES:
                    text = say_at(name, bd, side)
                    case = (name, bd.label, side.tech, f"{side.distance:.9f}", text)
                    self.assertEqual(bool(text), said, case)
                    if said:
                        self.assertEqual(LINE.fullmatch(text).group(2), "2.0", case)


class TestCalloutAltitudeLimits(unittest.TestCase):
    """REQ-P4C-CALLOUT-ZONE: 1000 ft above and below ownship, inclusive, with an ownship altitude that is not a
    multiple of 100 ft (2475 ft). Boundary: differences of 975, 1000 (called) and 1025 ft (not called), above and
    below: one 25 ft code either side of the limit and the limit itself. Heights round to the nearest 100 ft: 975
    and 1000 ft above are both "1000 feet above"."""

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
    360/256 per code), so the relative bearing crosses 360 for some cases. Exactly half-way is still left open
    by the documentation (section 6 does not decide it), so it is not checked."""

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
    """REQ-P4C-CALLOUT-CLEAR: once called, a target is called again only after it has gone past 3 NM (exclusive) or
    1500 ft (exclusive), or stopped being reported. Distance: for each case of p4c_common.boundaries(3.0), called
    at about 1.5 NM, moved to the representable position nearest inside 3 NM (not cleared) or nearest outside
    (cleared), then back to 1.5 NM. Altitude: 1475 and 1500 ft stay, 1525 ft clears, above and below. Positions
    10 s apart keep every move under the 900 kt position-jump limit, so the target stays reported."""

    def run_leave(self, name, leave_nm, leave_ft, bearing):
        b = C.new(name)
        first = say(name, 1.5, 5000, bearing, b=b, t=10.0)
        away = say(name, leave_nm, leave_ft, bearing, b=b, t=20.0)
        back = say(name, 1.5, 5000, bearing, b=b, t=30.0)
        return first, away, back

    def test_distance_clearing(self):
        for bd in C.boundaries(3.0)[0]:
            own_pt = F.code_point(bd.own_codes)
            for side, again in ((bd.below, False), (bd.above, True)):
                near = F.offset(own_pt, F.bearing_deg(own_pt, side.point), 1.5)
                near_side = C.Side(1.5, "uat", (F.deg_code(near[0]), F.deg_code(near[1])), near)
                for name in C.NAMES:
                    b = C.new(name)
                    if side.tech == "uat":
                        first = say_at(name, bd, near_side, b=b, t=10.0)
                    else:
                        C.feed(b, [C.own(codes=bd.own_codes)] + C.pair(0xA70001, *near), 10.0)
                        b.tick(10.75)
                        first = b.callouts(10.75)
                    away = say_at(name, bd, side, b=b, t=20.0)
                    if side.tech == "uat":
                        back = say_at(name, bd, near_side, b=b, t=30.0)
                    else:
                        C.feed(b, [C.own(codes=bd.own_codes)] + C.pair(0xA70001, *near), 30.0)
                        b.tick(30.75)
                        back = b.callouts(30.75)
                    case = (name, bd.label, side.tech, f"{side.distance:.9f}")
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
    than 15 s old) is called again when it returns; while its last position is at most 15 s old it is still
    reported, so its return is not a new approach. Boundary: the last sb_callouts before the target returns runs at
    position age just under 15 s, exactly 15 s (no new callout) or just over 15 s (called again). The platform
    calls tick and sb_callouts once a second, with an ownship report each second."""

    def run_gap(self, name, last_check):
        b = C.new(name)
        icao = 0xA70002
        tgt = F.offset(C.OWN, 90.0, 1.5)
        C.feed(b, [C.own()], 10.0)
        C.feed(b, C.pair(icao, *tgt), 10.0)                        # even at 10.0, odd (last position) at 10.25
        b.tick(10.5)
        first = b.callouts(10.5)
        said = []
        for t in [11.25 + k for k in range(14)] + [last_check]:
            C.feed(b, [C.own()], t)
            b.tick(t)
            said.append(b.callouts(t))
        C.feed(b, C.pair(icao, *tgt), 25.75, step=0.0)            # it returns
        C.feed(b, [C.own()], 26.0)
        b.tick(26.0)
        return first, said, b.callouts(26.0)

    def test_called_again_only_after_it_stopped_being_reported(self):
        for last_check, reported in C.around(10.25 + 15.0):
            for name in C.NAMES:
                first, between, again = self.run_gap(name, last_check)
                case = (name, repr(last_check - 10.25))
                self.assertTrue(first, case)
                self.assertEqual(between, [""] * len(between), case)
                if reported:
                    self.assertEqual(again, "", case)
                else:
                    self.assertTrue(again.startswith("Traffic, 3 o'clock,"), case + (again,))


class TestCalloutConditionsOneAtATime(unittest.TestCase):
    """REQ-P4C-CALLOUT-CONDITIONS: each condition of the compound rule matters on its own. Every pair below differs
    in one input and must differ in outcome: ownship fix age just under, exactly and just over 10 s (no older than
    10 s is used, SPECIFICATION-DECISIONS.md section 6); ownship altitude available and invalid (code 0xFFF, ICD
    3.5.1.4); target reported and lost (a position that implies more than 900 kt is rejected and the target is
    not reported until a fresh position passes, sbcore.h sb_target.lost, SPECIFICATION-DECISIONS.md section 3)."""

    def fix_age_case(self, name, age):
        b = C.new(name)
        C.feed(b, [C.own()], 0.0)
        C.feed(b, C.pair(0xA70003, *F.offset(C.OWN, 90.0, 1.5)), 9.0)
        b.tick(age)
        return bool(b.callouts(age))

    def test_ownship_fix_age(self):
        # Exactly 10 s was a suspected defect found by this check (pass 4); fixed in both bridges (section 6).
        for age, said in C.around(10.0):
            for name in C.NAMES:
                self.assertEqual(self.fix_age_case(name, age), said, (name, repr(age)))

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


class TestCalloutLatestMessageIsCurrent(unittest.TestCase):
    """REQ-P4C-LATEST-STATE (SPECIFICATION-DECISIONS.md section 6 item 3): a message that marks a field
    unavailable clears the earlier value at once, even while the earlier value is still fresh.
    - Target altitude: pressure altitude heard at 2.5 NM, then 10 s later (still fresh) a position pair at 1.5 NM
      whose altitude field is 0 (no altitude): not called. The same with GNSS-height positions (TC 20, which have no
      pressure altitude field and so mark nothing unavailable): called with the earlier, fresh altitude.
    - Ownship: a valid report, then 2 s later a report with altitude 0xFFF, or with track type 0 (not valid), and
      the target arrives: not called; the same second report valid: called."""

    def test_target_altitude(self):
        for kind, said in (("altitude field 0", False), ("GNSS height (TC 20)", True)):
            icao = 0xA70020
            near = F.offset(C.OWN, 90.0, 1.5)
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, [C.own()] + C.pair(icao, *F.offset(C.OWN, 90.0, 2.5), 5000), 10.0)
                b.tick(10.75)
                self.assertEqual(b.callouts(10.75), "", name)
                later = C.pair(icao, *near, 5000, tc=20) if said else C.pair_without_altitude(icao, *near)
                C.feed(b, [C.own()] + later, 20.0)
                self.assertIn(icao, C.report_addresses(b.tick(20.75)), (name, kind))
                self.assertEqual(bool(b.callouts(20.75)), said, (name, kind))

    def test_target_altitude_uat(self):
        # Found as a suspected defect by this check (pass 4); fixed in both bridges (SPECIFICATION-DECISIONS 6, item 3).
        # SUSPECTED DEFECT: section 6 item 3. A UAT target heard at 2.5 NM with 5000 ft, then 10 s later at 1.5 NM
        # with altitude code 0 (no altitude; dump978 altitude_type 0): expected no callout (no altitude);
        # observed "Traffic, 3 o'clock, 1.5 miles, same altitude" (both bridges), using the earlier altitude.
        # Same root as test_p4_feeds.TestFeedLatestMessageIsCurrent.test_uat_altitude_unavailable.
        for name in C.NAMES:
            b = C.new(name)
            C.feed(b, [C.own(), C.uat(0xA70022, *F.offset(C.OWN, 90.0, 2.5))], 10.0)
            b.tick(10.75)
            self.assertEqual(b.callouts(10.75), "", name)
            C.feed(b, [C.own(), C.uat(0xA70022, *F.offset(C.OWN, 90.0, 1.5), alt_raw=0)], 20.0)
            self.assertIn(0xA70022, C.report_addresses(b.tick(20.75)), name)
            self.assertEqual(b.callouts(20.75), "", name)

    def test_ownship_report(self):
        for kw, said in (({}, True), ({"alt_ft": None}, False), ({"track_type": 0}, False)):
            for name in C.NAMES:
                b = C.new(name)
                C.feed(b, [C.own()], 10.0)
                C.feed(b, [C.own(**kw)] + C.pair(0xA70021, *F.offset(C.OWN, 90.0, 1.5)), 12.0)
                b.tick(12.75)
                self.assertEqual(bool(b.callouts(12.75)), said, (name, kw))


class TestOwnTransponderSuppression(unittest.TestCase):
    """REQ-P4C-CALLOUT-OWN-TRANSPONDER: without an Ownship ICAO a target within 0.2 NM and 300 ft (both inclusive,
    SPECIFICATION-DECISIONS.md section 6) of ownship is taken for ownship's own transponder and not called.
    Boundaries: for each case of p4c_common.boundaries(0.2), the representable position nearest inside is skipped
    and the nearest outside is called ("0.2 miles"); 275 and 300 ft skipped, 325 ft called, above and below. With
    an Ownship ICAO configured the rule does not apply (the same close target is called), and the configured
    address itself is never traffic."""

    def test_distance_boundary(self):
        for bd in C.boundaries(0.2)[0]:
            for side, said in ((bd.below, False), (bd.above, True)):
                for name in C.NAMES:
                    text = say_at(name, bd, side)
                    case = (name, bd.label, side.tech, f"{side.distance:.9f}", text)
                    self.assertEqual(bool(text), said, case)
                    if said:
                        self.assertEqual(LINE.fullmatch(text).group(2), "0.2", case)

    def test_altitude_boundary(self):
        # Exactly 300 ft was a suspected defect found by this check (pass 4); fixed in both bridges (section 6).
        for diff, said in ((275, False), (300, False), (325, True), (-275, False), (-300, False), (-325, True)):
            for name in C.NAMES:
                text = say(name, 0.10, 5000 + diff)
                self.assertEqual(bool(text), said, (name, diff, text))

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
