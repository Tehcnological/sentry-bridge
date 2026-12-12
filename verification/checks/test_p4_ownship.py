"""Position integrity, part 5: ownship exclusion and the ownship-ghost hint.

Requirements:
- docs/Command-Line.md `--ownship-icao HEX`: "Your aircraft's ICAO address, so it is not shown as traffic"
  (docs/Android.md, docs/GUI-Controls.md: Ownship ICAO). Only an ICAO 24-bit address can be "your aircraft's ICAO
  address": DF17, and DF18 by control field (Riddle, "ADS-B" chapter, DF18 CF table: 0 ICAO, 1 non-ICAO, 2 fine
  TIS-B, 5 TIS-B with anonymous address, 6 ADS-R); UAT by address qualifier (the dump978 oracle's names,
  uat_decode.h: 0 ADS-B ICAO, 1 national, 2 TIS-B ICAO, 3 TIS-B other, 4 vehicle, 5 fixed beacon, 6 and 7
  reserved).
- Ghost hint: docs/Command-Line.md ("If your own aircraft shows up as traffic, the bridge logs its ICAO address
  (when the Sentry reports its GPS accuracy as under 0.1 NM, NACp 7 or better)"), docs/Troubleshooting.md, and
  SPECIFICATION-DECISIONS section 2: a target within 0.2 NM and 300 ft of ownship for 10 s, NACp 7 or better,
  ownship's fix no older than 10 s; only without an Ownship ICAO. 12 to 15 (unused) count as 0 (unknown).

Each condition of each compound decision is shown to matter on its own: a base case where every condition holds,
and for each condition a case that differs only in it (MC/DC). SPECIFICATION-DECISIONS section 6 fixes the
boundaries: distance is haversine on a sphere of 3440.065 NM, "within" includes the limit, the hint needs 10
consecutive one-second output ticks. Exact boundaries: altitudes in 25 ft codes (275, 300, 325 ft); the target
positions (UAT 24-bit codes, 1090ES odd CPR codes) nearest below and nearest above 0.2 NM from ownship's fix as
its GDL90 codes place it (verification/independent/p4a_boundary.py; none within 1e-9 NM of the limit, asserted);
9, 10 and 11 ticks; NACp integer codes.
"""
import unittest

import harness
import test_features as tf
from independent import p4a_boundary as pb

OWN_ALT = 5000
X = 0xADF00E           # the target's address in the exclusion and hint cases


def uat_alt_raw(feet):
    """UAT altitude code (dump978 / docs/Decoder-Spec.md: feet = (raw - 1) x 25 - 1000)."""
    return (feet + 1000) // 25 + 1


def target(kind, address, pos, feet):
    """Sentry datagrams for one position of a target of the given address class."""
    if kind == "df17":
        return tf.modes_pair(address, *pos, feet)
    if kind.startswith("df18cf"):
        cf = int(kind[6:])
        return tf.modes_pair(address, *pos, feet, df=18, ca=cf)
    q = int(kind[4:])                       # "uatq<n>"
    return [tf.uat_datagram(address, *pos, qualifier=q, alt_raw=uat_alt_raw(feet))]


def bridge(impl, own_icao):
    if impl == "python":
        import bridge as pybridge
        logs = []
        return pybridge.Bridge(sentry_ip=harness.SENTRY, log=logs.append, ownship_icao=own_icao), logs
    b = harness.c_bridge(ownship_icao=own_icao)
    return b, b.logs


# ------------------------------------------------------------------ ownship exclusion
ICAO_CLASSES = ("df17", "df18cf0", "df18cf2", "df18cf6", "uatq0", "uatq2")
NON_ICAO_SHOWN = ("df18cf1", "df18cf5", "uatq1", "uatq3")          # real traffic with another kind of address
NON_ICAO_OTHER = ("uatq4", "uatq5", "uatq7")                       # vehicle, beacon, reserved


def shown(impl, kind, address, own_icao):
    b, _ = bridge(impl, own_icao)
    pos = tf.offset(tf.OWN, 45.0, 5.0)
    tf.feed_all(b, [tf.ownship()] + target(kind, address, pos, 7000), 10.0)
    return any(r.address == address for r in harness.reports(b.tick(10.5)))


class TestOwnshipExclusion(unittest.TestCase):
    """Hidden exactly when the Ownship ICAO is set, the target's address equals it, and the address is an ICAO
    address. MC/DC: (own set, equal, ICAO) hidden; own not set shown; address differing in one bit shown; the same
    number as a non-ICAO address shown (or treated exactly like a different number)."""

    def test_icao_address_classes(self):
        bad = []
        for kind in ICAO_CLASSES:
            for impl in ("python", "c"):
                got = (shown(impl, kind, X, X), shown(impl, kind, X, None), shown(impl, kind, X ^ 1, X),
                       shown(impl, kind, X ^ 0x800000, X))
                if got != (False, True, True, True):
                    bad.append((impl, kind, got))
        self.assertEqual(bad, [], "(impl, class, (equal+set, not set, other address, other top bit))")

    def test_non_icao_address_classes(self):
        self.assertEqual(self.non_icao(NON_ICAO_SHOWN + NON_ICAO_OTHER), [],
                         "(impl, class, shown with the own number, shown with another number)")

    @unittest.expectedFailure
    def test_uat_qualifier_6(self):
        # SUSPECTED DEFECT: no source in hand makes UAT address qualifier 6 an ICAO address (the pinned dump978
        # oracle, uat_decode.h, names it AQ_RESERVED_6; DO-282B, which assigns it, is not in hand). Expected: a
        # qualifier-6 target whose address equals the Ownship ICAO is treated like any other address. Observed
        # in both bridges: it is hidden, while the same target with an address one bit different is shown.
        self.assertEqual(self.non_icao(("uatq6",)), [])

    def non_icao(self, kinds):
        bad = []
        for kind in kinds:
            for impl in ("python", "c"):
                same, other = shown(impl, kind, X, X), shown(impl, kind, X ^ 1, X)
                if same != other or (kind in NON_ICAO_SHOWN and not same):
                    bad.append((impl, kind, same, other))
        return bad


# ------------------------------------------------------------------ ghost hint
def hints(impl, reports=11, nm=0.05, dfeet=0, nacp=9, own_icao=None, kind="df17", own_seconds=None, target_from=0,
          codes=None):
    """Each second t < reports: an ownship report (only while t < own_seconds, if given) and, from target_from, one
    position of the target; a tick after each. codes, if given, fix the target's position exactly: UAT
    (lat code, lon code), or 1090ES (even codes, odd codes): the pair in the first second, then the odd message
    alone (decoded against the target's own position, so every tick sees the odd-grid position).
    Returns the hint lines that name the target's address."""
    b, logs = bridge(impl, own_icao)
    pos = tf.offset(tf.OWN, 90.0, nm)
    for t in range(reports):
        own = [tf.ownship(nacp=nacp)] if own_seconds is None or t < own_seconds else []
        if t < target_from:
            tgt = []
        elif codes is None:
            tgt = target(kind, X, pos, OWN_ALT + dfeet)
        elif kind == "df17":
            msgs = [pb.airborne_msg(X, *codes[0], 0, feet=OWN_ALT + dfeet)] if t == target_from else []
            msgs.append(pb.airborne_msg(X, *codes[1], 1, feet=OWN_ALT + dfeet))
            tgt = [harness.sentry_modes_datagram(m) for m in msgs]
        else:
            tgt = [tf.uat_datagram(X, *pb.code_pos(*codes), qualifier=int(kind[4:]), alt_raw=uat_alt_raw(OWN_ALT + dfeet))]
        tf.feed_all(b, own + tgt, 10.0 + t)
        b.tick(10.5 + t)
    return [m for m in logs if "HINT" in m and f"{X:06X}" in m.upper()]


OWN_POS = pb.gdl90_quantized(tf.OWN)        # where ownship's fix is, as the Ownship Report codes it


def ghost_boundary_cases():
    """(kwargs, expected hints, distance) for the inputs nearest below and above 0.2 NM, five bearings."""
    out, skipped = [], 0
    for bearing in (0.0, 45.0, 90.0, 180.0, 270.0):
        nominal = pb.offset(OWN_POS, bearing, 0.2)
        for kind, cands in (("uatq0", pb.uat_cands(nominal)), ("df17", pb.cpr_pair_cands(nominal))):
            below, above, sk = pb.straddle(cands, OWN_POS, 0.2)
            skipped += sk
            out += [({"kind": kind, "codes": below[0]}, 1, below[2]), ({"kind": kind, "codes": above[0]}, 0, above[2])]
    return out, skipped


class TestGhostHint(unittest.TestCase):

    def assert_cases(self, cases):
        bad = []
        for kw, want in cases:
            for impl in ("python", "c"):
                n = len(hints(impl, **kw))
                if n != want:
                    bad.append((impl, kw, want, n))
        self.assertEqual(bad, [], "(impl, case, expected hint lines, observed)")

    def test_base_case(self):
        """Every condition holds: exactly one hint (1090 ICAO and UAT ADS-B ICAO)."""
        self.assert_cases([({}, 1), ({"kind": "uatq0"}, 1), ({"reports": 25}, 1)])

    def test_distance(self):
        """Within 0.2 NM (inclusive): the coded positions nearest below (hint) and nearest above (none)."""
        cases, skipped = ghost_boundary_cases()
        self.assertEqual(skipped, 0)
        self.assertTrue(all(abs(d - 0.2) < 0.003 for _, _, d in cases))
        self.assert_cases([(kw, want) for kw, want, _ in cases])

    def test_altitude(self):
        """275 and 325 ft above and below (25 ft codes): inside and outside 300 ft under any reading."""
        self.assert_cases([({"dfeet": 275}, 1), ({"dfeet": 325}, 0), ({"dfeet": -275}, 1), ({"dfeet": -325}, 0),
                           ({"dfeet": 275, "kind": "uatq0"}, 1), ({"dfeet": 325, "kind": "uatq0"}, 0)])

    def test_altitude_exactly_300_ft(self):
        """Exactly 300 ft above and below: within 300 ft (inclusive, SPECIFICATION-DECISIONS section 6)."""
        # Found as a suspected defect by this check in pass 4 (the limit was applied as strictly less than 300);
        # fixed in both bridges.
        self.assert_cases([({"dfeet": 300}, 1), ({"dfeet": -300}, 1), ({"dfeet": 300, "kind": "uatq0"}, 1)])

    def test_duration(self):
        """10 consecutive one-second ticks (SPECIFICATION-DECISIONS section 6): 9 none, exactly 10 and 11 one."""
        self.assert_cases([({"reports": 9}, 0), ({"reports": 10}, 1), ({"reports": 11}, 1),
                           ({"reports": 9, "kind": "uatq0"}, 0), ({"reports": 10, "kind": "uatq0"}, 1)])

    def test_nacp(self):
        """NACp 6 / 7 (the documented threshold), 11 (best), 12 and 15 (unused: unknown)."""
        self.assert_cases([({"nacp": 6}, 0), ({"nacp": 7}, 1), ({"nacp": 11}, 1), ({"nacp": 12}, 0),
                           ({"nacp": 15}, 0), ({"nacp": 0}, 0)])

    def test_ownship_icao_set(self):
        """Any Ownship ICAO set (here a different aircraft's) turns the hint off."""
        self.assert_cases([({"own_icao": 0x123456}, 0), ({"own_icao": X ^ 1}, 0)])

    def test_address_class(self):
        """ICAO (DF17, UAT qualifier 0) against non-ICAO addresses (DF18 CF1, UAT qualifier 1)."""
        self.assert_cases([({"kind": "df18cf1"}, 0), ({"kind": "uatq1"}, 0)])

    def test_fix_age(self):
        """SPECIFICATION-DECISIONS section 2: a fix older than 10 s is used by nothing. One ownship report at
        second 0, the target close from second 2: at most 8 reports (7 s) with a usable fix, so no hint under any
        reading of "10 s"; the same case with an ownship report every second gives the hint."""
        self.assert_cases([({"reports": 25, "own_seconds": 1, "target_from": 2}, 0),
                           ({"reports": 25, "target_from": 2}, 1)])

if __name__ == "__main__":
    unittest.main()
