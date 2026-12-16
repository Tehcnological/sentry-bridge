"""Pass-4 gap checks, set H (gaps/requirement-gaps-python.md): G1 UAT error-correction limit, G2 cost of error
correction, G3 UAT pressure altitude against a geometric secondary altitude, G4 base-40 emitter and call sign at
the extremes. G5 (encoder defaults) is not checked: it awaits an owner decision.

Expected values come from the requirement statements and what they cite: reedsolo bounded-distance decoding and an
independent GF(256) syndrome and locator computation (G1), the GDL90 ICD and the dump978 oracle built from the
pinned source in verification/oracles/dump978 (G3, G4), docs/Decoder-Spec.md (G4) and
verification/SPECIFICATION-DECISIONS.md section 6 item 3 (G3). Nothing is taken from a run of the product.
Drivers: Python uat.rs_correct, uat.decode_frame and uat.decode_mdb (documented signatures), the C equivalents
sb_uat_correct and sbd_decode_uat, and both bridges end to end, read back with the independent ICD reader.

Each check names its evidence class: independent (a specification, an external format or an oracle), documented
requirement (our docs or SPECIFICATION-DECISIONS), or proposed requirement (the gap file marks it proposed).
"""
import json
import random
import time
import unittest

import reedsolo

import harness
import p4c_common as C
from independent.uat_builder import BASE40, Payload, pack, signed11
from test_p4_gaps_e import LOG, capacity_trap, codec, gmul, gpow, ginv, rs_expect, solve, syndromes
from test_p4_uat_fec import c_correct

LONG, BASIC = (48, 34), (30, 18)                        # RS (n, k): docs/Sentry-Protocol.md
HEADER = b"\x24\xff\xff\xff"                            # 0x24, time of reception not valid

# Gap file G1 examples (received blocks, each t + 1 errors from a codeword with a fully consistent locator)
GAP_LONG = bytes.fromhex("0f65274bf7829b4406f61ff889326ffa9492cfeeee3c669f6df20894ea8a455ec66bf72bb5db814b5c759125137442b6")
GAP_BASIC = bytes.fromhex("03fc7f5400161f0ccf5f792c1d350664480dc7ba7cc0b36512b4e482a2d2")
# Gap file G3 example: type 1, A1B2C3, primary altitude code 0 with the pressure type bit, NIC 8, secondary 5500 ft
GAP_G3 = bytes.fromhex("08a1b2c3400000000000000800000000000000000000000000000000001050000000")


# ------------------------------------------------------------------ independent helpers
def t_of(kind):
    return (kind[0] - kind[1]) // 2


def locator_explanation(block, kind):
    """For a block with S0..S(t-1) = 0 and S(t) != 0: the degree t + 1 locator a decoder without the degree limit
    would use (lambda_t = 0, lambda_(t+1) = S(t), lambda_1..lambda_(t-1) from the Newton identities for
    S(t+1)..S(2t-1)), its roots among the n byte positions, and the error values solving S0..S(t). Returns
    (positions, block with those errors removed) or None when the locator is not fully consistent."""
    n, k = kind
    t = t_of(kind)
    s = syndromes(block, n - k)
    if any(s[:t]) or not s[t]:
        return None
    lam = [1] + [0] * (t + 1)
    lam[t + 1] = s[t]
    for j in range(t + 1, 2 * t):              # S_j + sum_i lam_i S_(j-i) = 0; only i <= j - t meet a nonzero S
        acc = s[j]
        for i in range(1, j - t):
            acc ^= gmul(lam[i], s[j - i])
        lam[j - t] = gmul(acc, ginv(s[t]))
    roots = []
    for p in range(n):
        xinv = ginv(gpow(n - 1 - p))
        v, xp = 0, 1
        for c in lam:
            v ^= gmul(c, xp)
            xp = gmul(xp, xinv)
        if v == 0:
            roots.append(p)
    if len(roots) != t + 1:
        return None
    X = [gpow(n - 1 - p) for p in roots]
    rows = [[gpow(LOG[x] * (120 + j)) for x in X] for j in range(t + 1)]
    y = solve(rows, s[:t + 1])
    fixed = bytearray(block)
    for p, v in zip(roots, y):
        fixed[p] ^= v
    if 0 in y or any(syndromes(bytes(fixed), n - k)):
        return None
    return roots, bytes(fixed)


def good_payload(kind, address):
    fields = dict(address=address, lat_raw=0x17D27D, lon_raw=0xB0A3D7, alt_raw=241, nic=8, airground=0,
                  vel_a=signed11(100), vel_b=signed11(10), vv_raw=0)
    if kind == LONG:
        return pack(Payload(mdb_type=1, emitter=1, callsign="GAPH1", nacp=9, **fields))
    return pack(Payload(mdb_type=0, long=False, **fields))


def trap_blocks(kind, address, rng, count):
    """(received block, codeword) pairs: count blocks t + 1 errors from the codeword of a valid traffic payload,
    built with the gap file's construction (linear code: the error pattern on the zero codeword moved onto ours)."""
    n, k = kind
    code = bytes(codec(kind).encode(good_payload(kind, address)))
    out = []
    while len(out) < count:
        e = capacity_trap(n, k, rng)
        block = bytes(a ^ b for a, b in zip(code, e))
        if rs_expect(block, kind) is None:     # not within t of some other codeword
            out.append((block, code, [p for p in range(n) if e[p]]))
    return out


# ------------------------------------------------------------------ production drivers
def py_correct(block, kind):
    import uat
    return uat.rs_correct(bytes(block), kind[0] - kind[1])


def py_frame(block):
    import uat
    return uat.decode_frame(HEADER + bytes(block))


def bridge_run(name, blocks, t0=10.0):
    """Feed 0x24 frames to a fresh bridge; returns (uat_bad increase, reported addresses)."""
    b = C.new(name)
    before = b.stats.uat_bad
    for i, block in enumerate(blocks):
        b.feed(harness.gdl90_reader.stuff(HEADER + block), harness.SENTRY, t0 + 0.01 * i)
    reps = [r.address for r in harness.reports(b.tick(t0 + 0.5)) if r.message_id == 20]
    return b.stats.uat_bad - before, reps


# ================================================================== G1 UAT-FEC-CAPACITY
class TestG1GapExamples(unittest.TestCase):
    """G1 UAT-FEC-CAPACITY, the gap file's two example blocks."""

    def test_oracle_self_check(self):
        """Evidence: independent. reedsolo rejects both; the independent locator computation finds a codeword
        exactly t + 1 bytes away (8 long, 7 basic), so the blocks are the boundary the statement names."""
        for block, kind in ((GAP_LONG, LONG), (GAP_BASIC, BASIC)):
            self.assertEqual(len(block), kind[0])
            with self.assertRaises(reedsolo.ReedSolomonError):
                codec(kind).decode(bytearray(block))
            found = locator_explanation(block, kind)
            self.assertIsNotNone(found, kind)
            roots, fixed = found
            self.assertEqual(len(roots), t_of(kind) + 1)
            self.assertTrue(codec(kind).check(bytearray(fixed))[0])

    def test_rejected_by_both_implementations(self):
        """Evidence: independent. Python rs_correct and decode_frame, C sb_uat_correct and sbd_decode_uat (raw
        block): rejected (None / 0)."""
        for block, kind in ((GAP_LONG, LONG), (GAP_BASIC, BASIC)):
            self.assertIsNone(py_correct(block, kind), ("python rs_correct", kind))
            self.assertIsNone(py_frame(block), ("python decode_frame", kind))
            self.assertIsNone(c_correct(block, kind), ("c sb_uat_correct", kind))
            self.assertIsNone(harness.c_decode_uat(block), ("c sbd_decode_uat", kind))

    def test_bridges(self):
        """Evidence: independent (docs/Sentry-Protocol.md "drop the ones that cannot be corrected"). Behind a 0x24
        header: no traffic report from either bridge, each block counted as a bad UAT frame."""
        for name in C.NAMES:
            self.assertEqual(bridge_run(name, [GAP_LONG, GAP_BASIC]), (2, []), name)


class TestG1Constructed(unittest.TestCase):
    """G1 UAT-FEC-CAPACITY on blocks built from a valid traffic payload, so a decoder that accepted the t + 1
    repair would produce a real target (the boundary is visible end to end)."""

    CASES = ((LONG, 0xC1A001, 28301), (BASIC, 0xC1B001, 28302))

    def blocks(self, kind, address, seed):
        return trap_blocks(kind, address, random.Random(seed), 8)

    def test_construction_self_check(self):
        """Evidence: independent. Each block is t + 1 bytes from the payload's codeword, the independent locator
        computation recovers exactly those positions and that codeword, and reedsolo rejects the block."""
        for kind, address, seed in self.CASES:
            for block, code, pos in self.blocks(kind, address, seed):
                self.assertEqual(sum(a != b for a, b in zip(block, code)), t_of(kind) + 1)
                self.assertEqual(locator_explanation(block, kind), (pos, code))
                self.assertIsNone(rs_expect(block, kind))

    def test_t_plus_one_rejected(self):
        """Evidence: independent. Python rs_correct and decode_frame, C sb_uat_correct and sbd_decode_uat: every
        block rejected."""
        bad = []
        for kind, address, seed in self.CASES:
            for i, (block, _, _) in enumerate(self.blocks(kind, address, seed)):
                for label, got in (("python rs_correct", py_correct(block, kind)), ("python decode_frame", py_frame(block)),
                                   ("c sb_uat_correct", c_correct(block, kind)),
                                   ("c sbd_decode_uat", harness.c_decode_uat(block))):
                    if got is not None:
                        bad.append((label, kind[0], i))
        self.assertEqual(bad, [])

    def test_exactly_t_corrected_with_count_t(self):
        """Evidence: independent. The same error values on only t of the t + 1 positions (each choice of the
        dropped one) are corrected to the payload with the count t; decode_frame reports fec_errors t."""
        bad = []
        for kind, address, seed in self.CASES:
            n, k = kind
            t = t_of(kind)
            for block, code, pos in self.blocks(kind, address, seed)[:2]:
                for drop in pos:
                    near = bytearray(block)
                    near[drop] = code[drop]
                    near = bytes(near)
                    self.assertEqual(rs_expect(near, kind), (code[:k], t))     # oracle
                    for label, got in (("python rs_correct", py_correct(near, kind)),
                                       ("c sb_uat_correct", c_correct(near, kind))):
                        if got != (code[:k], t):
                            bad.append((label, n, drop, got and got[1]))
                    for label, r in (("python decode_frame", py_frame(near)), ("c sbd_decode_uat", harness.c_decode_uat(near))):
                        if r is None or (r.address, r.fec_errors) != (address, t):
                            bad.append((label, n, drop, r and (hex(r.address), r.fec_errors)))
        self.assertEqual(bad, [])

    def test_bridges(self):
        """Evidence: independent. Both bridges: the t + 1 blocks give no traffic report and count one bad UAT frame
        each; a control block with t errors reports the target."""
        for kind, address, seed in self.CASES:
            blocks = self.blocks(kind, address, seed)
            block, code, pos = blocks[0]
            near = bytearray(block)
            near[pos[0]] = code[pos[0]]
            for name in C.NAMES:
                self.assertEqual(bridge_run(name, [b for b, _, _ in blocks]), (len(blocks), []), (name, kind))
                self.assertEqual(bridge_run(name, [bytes(near)]), (0, [address]), (name, kind, "control"))


# ================================================================== G2 UAT-FEC-COST
class TestG2Cost(unittest.TestCase):
    """G2 UAT-FEC-COST: rejecting an uncorrectable UAT block takes bounded work (Python decoder)."""

    def test_random_blocks(self):
        """Evidence: proposed requirement. The gap file proposes 2,000 random 48-byte blocks in under
        2 s on the reference machine (1 ms per block); this check uses a looser bound so a slow CI machine passes:
        300 random blocks in under 1.5 s (5 ms per block), best of three runs. The stated surviving change costs about
        15 ms per block (4.5 s for 300), so it fails even on a machine three times faster than the reference. Every
        answer must equal reedsolo's, so a fast but wrong decoder cannot pass."""
        rng = random.Random(28303)
        blocks = [bytes(rng.randrange(256) for _ in range(48)) for _ in range(300)]
        want = [rs_expect(b, LONG) for b in blocks]
        best = None
        for _ in range(3):
            start = time.perf_counter()
            got = [py_correct(b, LONG) for b in blocks]
            elapsed = time.perf_counter() - start
            best = elapsed if best is None else min(best, elapsed)
            self.assertEqual(got, want)
        self.assertLess(best, 1.5, f"300 blocks took {best:.2f} s")


# ================================================================== G3 UAT-PRESSURE-ALTITUDE
def g3_payload(address, ptype=1, geo=0, alt_raw=0, sec_raw=0):
    """A positioned state vector; payload type 0 is the basic (18-byte) message without AUXSV."""
    return pack(Payload(mdb_type=ptype, long=ptype != 0, address=address, lat_raw=0x17D27D, lon_raw=0xB0A3D7,
                        alt_geo=geo, alt_raw=alt_raw, nic=8, vel_a=signed11(100), vel_b=signed11(10),
                        emitter=1, callsign="GAPH3", nacp=9, sec_alt_raw=sec_raw))


def feet_code(raw):
    """UAT altitude code to the GDL90 altitude code: (raw - 1) x 25 - 1000 ft, then (ft + 1000) / 25."""
    return 0xFFF if raw == 0 else raw - 1


def g3_run(name, payloads):
    """Feed the payloads (0.25 s apart) to a fresh bridge; ({address: alt_code}, {address: (sbs alt, json alt)})."""
    b = C.new(name)
    for i, p in enumerate(payloads):
        b.feed(harness.sentry_uat_datagram(p), harness.SENTRY, 10.0 + 0.25 * i)
    now = 10.0 + 0.25 * len(payloads)
    reps = {r.address: r.alt_code for r in harness.reports(b.tick(now)) if r.message_id == 20}
    feeds = {}
    for sbs, js in C.outputs(name, b, now):
        j = json.loads(js) if js else {}
        recs = C.sbs_records(sbs) if sbs else {}
        feeds[int(j.get("hex", "0").strip("~"), 16)] = (recs.get(3, [""] * 12)[11], j.get("alt_baro"))
    return reps, feeds


class TestG3PressureAltitude(unittest.TestCase):
    """G3 UAT-PRESSURE-ALTITUDE: the altitude a bridge reports for a UAT target is pressure altitude only. Values:
    primary 401 (9000 ft), secondary 361 (8000 ft)."""

    def test_oracle_secondary_is_the_other_type(self):
        """Evidence: independent. dump978: with the pressure type bit the secondary altitude is geometric, also
        when the primary code is 0 (the gap example: no primary, secondary 5500 ft geometric); with the geometric
        type bit it is barometric. dump978 types: 1 barometric, 2 geometric, 0 none."""
        rows = harness.dump978([GAP_G3, g3_payload(0xC3A002, geo=1, alt_raw=401, sec_raw=361),
                                g3_payload(0xC3A003, geo=0, alt_raw=401, sec_raw=361)])
        self.assertEqual([(r["altitude_type"], r["altitude"], r["sec_altitude_type"], r["sec_altitude"]) for r in rows],
                         [(0, 0, 2, 5500), (2, 9000, 1, 8000), (1, 9000, 2, 8000)])

    def test_new_targets(self):
        """Evidence: independent (GDL90 ICD 3.5.1.4: the Traffic Report altitude is pressure altitude; 0xFFF = none;
        secondary type per dump978). Both bridges, new targets: pressure primary with a geometric secondary ->
        the primary (code 400); geometric primary with a pressure secondary -> the secondary (360); pressure type
        bit, primary code 0, geometric secondary (the gap example and a built copy) -> 0xFFF, never the geometric
        value; geometric primary without a secondary (type 1 secondary code 0, type 4, basic type 0) -> 0xFFF.
        Feeds: SBS MSG,3 altitude and aircraft.json alt_baro carry the same (empty / absent for none)."""
        cases = {0xC3B001: (g3_payload(0xC3B001, geo=0, alt_raw=401, sec_raw=361), 400),
                 0xC3B002: (g3_payload(0xC3B002, geo=1, alt_raw=401, sec_raw=361), 360),
                 0xA1B2C3: (GAP_G3, 0xFFF),
                 0xC3B003: (g3_payload(0xC3B003, geo=0, alt_raw=0, sec_raw=261), 0xFFF),
                 0xC3B004: (g3_payload(0xC3B004, geo=1, alt_raw=401, sec_raw=0), 0xFFF),
                 0xC3B005: (g3_payload(0xC3B005, ptype=4, geo=1, alt_raw=401), 0xFFF),
                 0xC3B006: (g3_payload(0xC3B006, ptype=0, geo=1, alt_raw=401), 0xFFF)}
        bad = []
        for name in C.NAMES:
            reps, feeds = g3_run(name, [p for p, _ in cases.values()])
            for address, (_, code) in cases.items():
                ft = None if code == 0xFFF else code * 25 - 1000
                seen = (reps.get(address), feeds.get(address))
                if seen != (code, ("" if ft is None else str(ft), ft)):
                    bad.append((name, hex(address), code, seen))
        self.assertEqual(bad, [])

    def test_primary_unavailable_clears_earlier(self):
        """Evidence: documented requirement (SPECIFICATION-DECISIONS.md section 6 item 3: a UAT state vector with
        altitude code 0 clears the earlier value). After 9000 ft pressure, the pressure type bit with primary code 0
        and a geometric secondary: no altitude (0xFFF), not the old value and not the geometric one."""
        a = 0xC3C001
        for name in C.NAMES:
            reps, feeds = g3_run(name, [g3_payload(a, geo=0, alt_raw=401, sec_raw=361),
                                        g3_payload(a, geo=0, alt_raw=0, sec_raw=261)])
            self.assertEqual((reps.get(a), feeds.get(a)), (0xFFF, ("", None)), name)

    def test_geometric_alone_keeps_earlier(self):
        """Evidence: documented requirement (SPECIFICATION-DECISIONS.md section 6 item 3: a UAT geometric altitude
        alone does not clear the pressure altitude). After 9000 ft pressure, a geometric primary in a message that
        has no secondary altitude field (long type 4, basic type 0): 9000 ft kept (code 400)."""
        for ptype, a in ((4, 0xC3D004), (0, 0xC3D000)):
            for name in C.NAMES:
                reps, feeds = g3_run(name, [g3_payload(a, geo=0, alt_raw=401, sec_raw=361),
                                            g3_payload(a, ptype=ptype, geo=1, alt_raw=601)])
                self.assertEqual((reps.get(a), feeds.get(a)), (400, ("9000", 9000)), (name, ptype))


# ================================================================== G4 UAT-BASE40-FULL-RANGE
def spec_ms(w0, w1, w2):
    """docs/Decoder-Spec.md: (emitter, call sign with trailing spaces removed) of the three 16-bit words."""
    chars = [(w0 // 40) % 40, w0 % 40]
    for w in (w1, w2):
        chars += [(w // 1600) % 40, (w // 40) % 40, w % 40]
    return (w0 // 1600) % 40, "".join(BASE40[c] for c in chars).rstrip(" ")


def word(a, b, c):
    return 1600 * a + 40 * b + c


def ms_payload(w0, w1, w2, address=0xC4A001):
    extra = {17: w0 >> 8, 18: w0 & 0xFF, 19: w1 >> 8, 20: w1 & 0xFF, 21: w2 >> 8, 22: w2 & 0xFF}
    return pack(Payload(mdb_type=1, address=address, lat_raw=0x17D27D, lon_raw=0xB0A3D7, alt_raw=241, nic=8,
                        vel_a=signed11(100), vel_b=signed11(10), nacp=9, capability_flags=0x02, extra=extra))


IDX = BASE40.index
BASE_WORDS = (word(1, IDX("A"), IDX("B")), word(IDX("C"), IDX("D"), IDX("E")), word(IDX("G"), IDX("H"), IDX("J")))
W0_BOUNDARIES = (1599, 3199, 1600 * 20, 1600 * 21 + 1599, 63999, 64000, 64000 + 40 * IDX("N") + 1, 65535)
GROUP_BOUNDARIES = (1599, 1600 * 14 + 1599, 1600 * 35 + 1599, 1600 * 38 + 1599, 63999, 62400,
                    62400 + 40 * IDX("Z") + IDX("7"), 64000, 64000 + 40 * IDX("K") + 2, 65535)


def boundary_words():
    """(w0, w1, w2): each boundary in its own word, the other words at letter values."""
    out = []
    for w in W0_BOUNDARIES:
        out.append((w,) + BASE_WORDS[1:])
    for slot in (1, 2):
        for w in GROUP_BOUNDARIES:
            ws = list(BASE_WORDS)
            ws[slot] = w
            out.append(tuple(ws))
    return out


def decoded(p):
    import uat
    c, py = harness.c_decode_uat(p), uat.decode_mdb(p)
    return {"c": None if c is None else (c.emitter, c.callsign.decode("ascii")),
            "python": None if py is None else (py.emitter, py.callsign)}


class TestG4Base40(unittest.TestCase):
    """G4 UAT-BASE40-FULL-RANGE: mode-status words decode for every value 0..65535 as docs/Decoder-Spec.md states."""

    def test_formula_matches_dump978(self):
        """Evidence: independent. The Decoder-Spec formula equals dump978 for every value of all three words at once
        (w0 = w1 = w2 = v) and at the named boundaries (dump978 keeps trailing spaces; compared after removing them):
        so the statement agrees with the oracle, including the wrap at w >= 64000."""
        cases = [(v, v, v) for v in range(65536)] + boundary_words()
        rows = harness.dump978([ms_payload(*ws) for ws in cases])
        bad = [(ws, r["emitter_category"], r["callsign"]) for ws, r in zip(cases, rows)
               if (r["emitter_category"], r["callsign"].rstrip(" ")) != spec_ms(*ws)]
        self.assertEqual(bad[:10], [], f"{len(bad)} differ")
        self.assertEqual(spec_ms(3199, 0, 0)[0], 1)
        self.assertEqual(spec_ms(64000, 0, 0)[0], 0)
        self.assertEqual(spec_ms(0, 62400, 0)[1][2], ".")
        self.assertEqual(spec_ms(0, 64000 + 40 * IDX("K") + 2, 0)[1][2:5], "0K2")

    def test_every_word_value_both_decoders(self):
        """Evidence: independent. Python decode_mdb and C sbd_decode_uat, for w0 = w1 = w2 = v, every v in
        0..65535: emitter and call sign as the formula; no value raises or is rejected."""
        bad = []
        for v in range(65536):
            want = spec_ms(v, v, v)
            for name, got in decoded(ms_payload(v, v, v)).items():
                if got != want:
                    bad.append((name, v, want, got))
        self.assertEqual(bad[:10], [], f"{len(bad)} differ")

    def test_named_boundaries_both_decoders(self):
        """Evidence: independent. Each word alone at its boundary (low part 1599, floor(w / 1600) = 39, w >= 64000,
        65535), the other words at letter values: 3199 gives emitter 1; 64000 and above emitter 0; 1600c + 1599
        gives alphabet[c] first; floor 39 gives '.'; 64000 and above give '0'."""
        bad = []
        for ws in boundary_words():
            want = spec_ms(*ws)
            for name, got in decoded(ms_payload(*ws)).items():
                if got != want:
                    bad.append((name, ws, want, got))
        self.assertEqual(bad, [])


def e2e(ws_list, base=0xC4E000):
    """{name: {address: report}} after one long message per word triple, flight-ID bit set."""
    out = {}
    for name in C.NAMES:
        b = C.new(name)
        for i, ws in enumerate(ws_list):
            b.feed(harness.sentry_uat_datagram(ms_payload(*ws, address=base + i)), harness.SENTRY, 10.0 + 0.01 * i)
        out[name] = {r.address: r for r in harness.reports(b.tick(10.0 + 0.01 * len(ws_list) + 0.3)) if r.message_id == 20}
    return out


GDL90_SAME_EMITTER = [e for e in range(22) if e not in (8, 13, 16)]    # test_p4_uat_fields: defined in both tables


class TestG4EndToEnd(unittest.TestCase):
    """G4 through both bridges (Sentry 0x24 frames, flight-ID bit set)."""

    def test_emitter_byte(self):
        """Evidence: independent (GDL90 ICD 3.5.1.10 Table 11 codes equal the DO-282B categories 0-21 as named by
        dump978). The Traffic Report emitter byte is the decoded category at every named boundary whose category is
        defined in both tables (w0 1599 -> 0, 3199 -> 1, 32000 -> 20, 35199 -> 21, 64000 / 64921 / 65535 -> 0)."""
        cases = [ws for ws in boundary_words() if spec_ms(*ws)[0] in GDL90_SAME_EMITTER]
        got = e2e(cases)
        for name, reps in got.items():
            seen = {ws: reps[0xC4E000 + i].emitter if 0xC4E000 + i in reps else None for i, ws in enumerate(cases)}
            self.assertEqual(seen, {ws: spec_ms(*ws)[0] for ws in cases}, name)

    def test_callsign_letters_and_digits(self):
        """Evidence: proposed requirement (gap file G4 end to end; the same rule as CALLSIGN-CHARSET in
        test_p4_gaps_f: GDL90 ICD 3.5.1.11 allows only 0-9 and A-Z before the pad, so space and '.' are dropped).
        The Traffic Report call sign is the decoded call sign with every character other than 0-9 and A-Z removed,
        at every named boundary (for example 1600 x 14 + 1599 in w1 gives ABCEGHJ, not ABCFGHJ; 62400 + 'Z7' in w2
        gives ABCDEZ7, not ABCDE0Z7)."""
        cases = boundary_words()
        got = e2e(cases)
        bad = []
        for name, reps in got.items():
            for i, ws in enumerate(cases):
                want = "".join(ch for ch in spec_ms(*ws)[1] if ch.isdigit() or "A" <= ch <= "Z")
                r = reps.get(0xC4E000 + i)
                if r is None or r.callsign != want:
                    bad.append((name, ws, want, r and r.callsign))
        self.assertEqual(bad, [])

    def test_no_word_value_stops_the_bridge(self):
        """Evidence: independent (docs/Decoder-Spec.md defines every value; the statement: no word value may raise or
        stop the bridge). Every value 63900..65535 in all three words, one address, then a control target: both
        bridges keep running and report both."""
        for name in C.NAMES:
            b = C.new(name)
            for v in range(63900, 65536):
                b.feed(harness.sentry_uat_datagram(ms_payload(v, v, v, address=0xC4F001)), harness.SENTRY, 10.0)
            b.feed(harness.sentry_uat_datagram(ms_payload(*BASE_WORDS, address=0xC4F002)), harness.SENTRY, 10.1)
            reps = {r.address for r in harness.reports(b.tick(10.5)) if r.message_id == 20}
            self.assertEqual(reps, {0xC4F001, 0xC4F002}, name)


if __name__ == "__main__":
    unittest.main()
