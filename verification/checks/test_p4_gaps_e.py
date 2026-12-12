"""Pass-4 gap checks, set E (gaps/requirement-gaps-sbcore-1.md), part 1: Reed-Solomon, documented return values,
the stateless 1090ES decoder, Traffic Report encoding, Sentry input, configuration defaults, callouts, range plot
and exposed state.

Every expected value comes from the requirement statement in the gap file, the specification it cites (reedsolo
and an independent GF(256) syndrome computation for Reed-Solomon, the GDL90 ICD, EASA CS-ACNS Table 13 in
verification/vectors/adsb_emitter_categories.json, pyModeS), docs/Decoder-Spec.md, the public headers or
verification/SPECIFICATION-DECISIONS.md. Nothing is taken from a run of the product. Drivers: the C library
through core/sbcore.h and core/sbdecode.h, the Python bridge and its uat module through the calls the existing
pass-4 checks already use (uat.rs_correct, bridge.Bridge), and the GDL90 output read with the independent ICD reader.

Each check names its evidence class: independent (a specification, an external format or an oracle), documented
requirement (our docs, a header contract or SPECIFICATION-DECISIONS), or proposed requirement (the gap file marks
the statement as proposed: it records the current design and awaits owner ratification).
"""
import ctypes
import json
import random
import unittest

import pyModeS as pms
import reedsolo

import harness
import p4c_common as C
import sbcore_ffi
from independent import adsb_builder as adsb
from independent import p4c_formats as F
from independent.uat_builder import Payload, pack, signed11
from test_p4_modes_typecodes import decode_spec_altitude, put

LONG, BASIC = (48, 34), (30, 18)                        # RS (n, k): docs/Sentry-Protocol.md
FCR, PRIM = 120, 0x187


# ------------------------------------------------------------------ GF(256), independent of the product and of reedsolo
def _tables():
    exp, log = [0] * 512, [0] * 256
    x = 1
    for i in range(255):
        exp[i], log[x] = x, i
        x <<= 1
        if x & 0x100:
            x ^= PRIM
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


EXP, LOG = _tables()


def gmul(a, b):
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def gpow(i):
    return EXP[i % 255]


def ginv(a):
    return EXP[255 - LOG[a]]


def syndromes(block, nsym):
    """S_j = r(alpha^(FCR + j)), byte 0 the highest-degree coefficient (the dump978 / reedsolo convention)."""
    n, out = len(block), []
    for j in range(nsym):
        s = 0
        for i, c in enumerate(block):
            s ^= gmul(c, gpow((FCR + j) * (n - 1 - i)))
        out.append(s)
    return out


def codec(kind):
    return reedsolo.RSCodec(kind[0] - kind[1], fcr=FCR, prim=PRIM, generator=2, c_exp=8)


def rs_expect(block, kind):
    """reedsolo bounded-distance decoding: (data, bytes changed) or None."""
    try:
        _, full, _ = codec(kind).decode(bytearray(block))
    except reedsolo.ReedSolomonError:
        return None
    full = bytes(full)
    if any(syndromes(full, kind[0] - kind[1])):
        return None
    return full[:kind[1]], sum(a != b for a, b in zip(full, block))


def solve(rows, rhs):
    """Gaussian elimination over GF(256); rows square and non-singular."""
    n = len(rows)
    m = [list(r) + [v] for r, v in zip(rows, rhs)]
    for c in range(n):
        p = next(r for r in range(c, n) if m[r][c])
        m[c], m[p] = m[p], m[c]
        iv = ginv(m[c][c])
        m[c] = [gmul(iv, v) for v in m[c]]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [a ^ gmul(f, b) for a, b in zip(m[r], m[c])]
    return [m[r][n] for r in range(n)]


def capacity_trap(n, k, rng):
    """t + 1 errors on the all-zero codeword built as the gap file describes: positions whose inverse locators XOR
    to 0, values making S0..S(t-1) zero, scaled so S(t) equals the product of the locators (locator of byte p:
    alpha^(n - 1 - p))."""
    t = (n - k) // 2
    inv_of = {ginv(gpow(n - 1 - p)): p for p in range(n)}
    while True:
        pos = rng.sample(range(n), t)
        acc = 0
        for p in pos:
            acc ^= ginv(gpow(n - 1 - p))
        if acc in inv_of and inv_of[acc] not in pos:
            pos.append(inv_of[acc])
            break
    X = [gpow(n - 1 - p) for p in pos]
    # S_j = sum e_i X_i^(FCR + j) = 0 for j < t, e_last = 1, then scale
    rows = [[gpow(LOG[X[i]] * (FCR + j)) for i in range(t)] for j in range(t)]
    rhs = [gpow(LOG[X[t]] * (FCR + j)) for j in range(t)]
    try:
        e = solve(rows, rhs) + [1]
    except StopIteration:
        return capacity_trap(n, k, rng)
    if 0 in e:
        return capacity_trap(n, k, rng)
    block = bytearray(n)
    for p, v in zip(pos, e):
        block[p] = v
    s_t = syndromes(block, t + 1)[t]
    prod = 1
    for x in X:
        prod = gmul(prod, x)
    if s_t == 0:
        return capacity_trap(n, k, rng)
    scale = gmul(prod, ginv(s_t))
    return bytes(gmul(scale, b) for b in block)


def pmul(a, b):
    out = [0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            out[i + j] ^= gmul(x, y)
    return out


def first_syndrome_trap(n, k, rng):
    """A word with S1..S(2t-1) zero and S0 nonzero (a multiple of the generator without its first root), plus one
    byte error. Coefficient lists are highest degree first."""
    nsym = n - k
    g = [1]
    for j in range(1, nsym):
        g = pmul(g, [1, gpow(FCR + j)])
    while True:
        m = [rng.randrange(256) for _ in range(n - len(g) + 1)]
        word = pmul(m, g)
        s = syndromes(word, nsym)
        if s[0] and not any(s[1:]):
            break
    word = bytearray(word)
    word[rng.randrange(n)] ^= rng.randrange(1, 256)
    return bytes(word)


# ------------------------------------------------------------------ drivers
def c_correct_raw(block, length=None, out_cap=64):
    """sb_uat_correct with sentinel-filled out and nerr: (rc, out bytes, nerr)."""
    lib = harness.lib()
    out = ctypes.create_string_buffer(b"\xA5" * out_cap, out_cap)
    nerr = ctypes.c_int(-12345)
    src = ctypes.create_string_buffer(bytes(block) + b"\x00", max(len(block), 1) + 1)
    rc = lib.sb_uat_correct(src, len(block) if length is None else length, out, ctypes.byref(nerr))
    return rc, out.raw, nerr.value


def py_correct(block, kind):
    import uat
    return uat.rs_correct(bytes(block), kind[0] - kind[1])


def good_payload(kind, address=0xA0F00D):
    fields = dict(address=address, lat_raw=F.deg_code(33.5) & 0x7FFFFF, lon_raw=F.deg_code(-112.0) & 0xFFFFFF,
                  alt_raw=241, nic=8, airground=0, vel_a=signed11(100), vel_b=signed11(10), vv_raw=0)
    if kind == LONG:
        return pack(Payload(mdb_type=1, emitter=1, callsign="GAPE1", nacp=9, **fields))
    return pack(Payload(mdb_type=0, long=False, **fields))


class TestRsSuccessOnlyForCodeword(unittest.TestCase):
    """RS-SUCCESS-ONLY-FOR-CODEWORD. Evidence: proposed requirement (core/sbcore.h "1 ok, 0 uncorrectable"; the gap
    file states the success condition). sb_uat_correct returns 1 only when the corrected block satisfies every
    syndrome; a word whose S1..S(2t-1) are zero and S0 is not, plus one byte error, is not within t of any codeword
    (reedsolo and the independent syndrome computation agree), so the result is 0 with out and nerr unwritten."""

    EXAMPLE = bytes.fromhex("9ea69a3000c6f27efcd05c6640490000") + bytes(32)

    def blocks(self):
        rng = random.Random(51001)
        out = [("gap example", LONG, self.EXAMPLE)]
        for kind in (LONG, BASIC):
            out += [(f"constructed {kind[0]}:{i}", kind, first_syndrome_trap(*kind, rng)) for i in range(12)]
        return out

    def test_oracle_self_check(self):
        """The gap example is one byte away from a word with S1..S13 zero and S0 nonzero, as stated."""
        hits = []
        for p in range(48):
            for v in range(1, 256):
                b = bytearray(self.EXAMPLE)
                b[p] ^= v
                s = syndromes(b, 14)
                if s[0] and not any(s[1:]):
                    hits.append((p, v))
        self.assertEqual(len(hits), 1)
        self.assertTrue(all(rs_expect(b, k) is None for _, k, b in self.blocks()))

    def test_c_returns_zero_and_writes_nothing(self):
        bad = []
        for label, kind, block in self.blocks():
            want = rs_expect(block, kind)
            rc, out, nerr = c_correct_raw(block)
            if want is None:
                if rc != 0 or out != b"\xA5" * 64 or nerr != -12345:
                    bad.append((label, rc, nerr, out[:8].hex()))
            elif rc != 1 or out[:kind[1]] != want[0] or nerr != want[1]:
                bad.append((label, "reedsolo corrects it", rc, nerr))
        self.assertEqual(bad, [])
        self.assertIsNone(rs_expect(self.EXAMPLE, LONG))

    def test_python_returns_none(self):
        bad = []
        for label, kind, block in self.blocks():
            want = rs_expect(block, kind)
            got = py_correct(block, kind)
            if (want is None) != (got is None) or (want is not None and tuple(got) != want):
                bad.append((label, want and want[1], got and got[1]))
        self.assertEqual(bad, [])


class TestRsCorrectionCapacity(unittest.TestCase):
    """RS-CORRECTION-CAPACITY. Evidence: proposed requirement (DO-282B code parameters as used in
    docs/Decoder-Spec.md and docs/Sentry-Protocol.md: RS(48,34) t = 7, RS(30,18) t = 6). t + 1 errors on the all-zero
    codeword built so that S0..S(t-1) vanish (the gap example and constructed blocks for both lengths): reedsolo finds
    no codeword within t, so sb_uat_correct returns 0 and writes nothing; a reported count never exceeds t."""

    EXAMPLE = bytes.fromhex("0000000000000000000000000000060000009f0047a800003500000000000000009f00000000bd00b5"
                            "00000000000000")

    def blocks(self):
        rng = random.Random(51002)
        out = [("gap example", LONG, self.EXAMPLE)]
        for kind in (LONG, BASIC):
            out += [(f"constructed {kind[0]}:{i}", kind, capacity_trap(*kind, rng)) for i in range(10)]
        return out

    def test_oracle_self_check(self):
        """Gap example: 8 nonzero bytes, S0..S6 zero, S7 equal to the product of the error locators."""
        s = syndromes(self.EXAMPLE, 14)
        pos = [i for i, b in enumerate(self.EXAMPLE) if b]
        prod = 1
        for p in pos:
            prod = gmul(prod, gpow(47 - p))
        self.assertEqual((len(pos), s[:7], s[7]), (8, [0] * 7, prod))
        for label, kind, block in self.blocks():
            t = (kind[0] - kind[1]) // 2
            self.assertEqual(sum(1 for b in block if b), t + 1, label)
            self.assertEqual(syndromes(block, t), [0] * t, label)
            self.assertIsNone(rs_expect(block, kind), label)

    def test_c(self):
        bad = []
        for label, kind, block in self.blocks():
            t = (kind[0] - kind[1]) // 2
            want = rs_expect(block, kind)
            rc, out, nerr = c_correct_raw(block)
            if want is None and (rc != 0 or out != b"\xA5" * 64 or nerr != -12345):
                bad.append((label, rc, nerr))
            if want is not None and (rc != 1 or nerr != want[1]):
                bad.append((label, "reedsolo corrects it", rc, nerr))
            if rc and nerr > t:
                bad.append((label, "count above t", nerr))
        self.assertEqual(bad, [])

    def test_python(self):
        bad = []
        for label, kind, block in self.blocks():
            want, got = rs_expect(block, kind), py_correct(block, kind)
            if (want is None) != (got is None):
                bad.append((label, want and want[1], got and got[1]))
        self.assertEqual(bad, [])


class TestRsInputLength(unittest.TestCase):
    """RS-INPUT-LENGTH. Evidence: proposed requirement (core/sbdecode.h names the 48- and 30-byte FEC blocks;
    core/sbcore.h gives no length). sb_uat_correct with any length other than 48 or 30 (0, 1, 18, 20, 29, 31, 34,
    47, 49, 64) returns 0 and writes neither out nor nerr. Inputs are clean codewords or valid payloads truncated or
    extended, so only the length can be the reason. Python: uat.rs_correct takes the parity count, not a length,
    so the length rule has no Python counterpart."""

    def test_other_lengths(self):
        clean = harness.uat_block(good_payload(LONG))
        basic = harness.uat_block(good_payload(BASIC))
        cases = {0: b"", 1: clean[:1], 18: good_payload(BASIC), 20: clean[:20], 29: basic[:29], 31: basic + b"\x00",
                 34: good_payload(LONG), 47: clean[:47], 49: clean + b"\x00", 64: clean + bytes(16)}
        bad = []
        for n, block in cases.items():
            self.assertEqual(len(block), n)
            rc, out, nerr = c_correct_raw(block, out_cap=80)
            if rc != 0 or out != b"\xA5" * 80 or nerr != -12345:
                bad.append((n, rc, nerr, out[:4].hex()))
        self.assertEqual(bad, [])


class TestDocumentedReturnOne(unittest.TestCase):
    """DOCUMENTED-RETURN-ONE. Evidence: documented requirement (core/sbdecode.h "1 when it is a DF17 or DF18 ADS-B
    message", "1 ok"; core/sbcore.h sb_uat_correct "1 ok"). Success returns exactly 1, compared with ==."""

    def test_sbd_decode_modes(self):
        lib = harness.lib()
        msgs = [adsb.df17(0xA1B2C3, adsb.identification_me(4, 1, "GAPE")),
                adsb.df17(0xA1B2C3, adsb.airborne_position_me(33.5, -112.0, 5000, 0)),
                adsb.df17(0xA1B2C3, adsb.airborne_position_me(33.5, -112.0, 5000, 1, tc=22)),
                adsb.df17(0xA1B2C3, adsb.surface_position_me(33.5, -112.0, 0, 10.0, 90.0, tc=5)),
                adsb.df17(0xA1B2C3, F.velocity_me(100, -50, 640)),
                adsb.df17(0xA1B2C3, adsb.identification_me(4, 1, "GAPE"), ca=0, df=18),
                adsb.df17(0xA1B2C3, adsb.airborne_position_me(33.5, -112.0, 5000, 0), ca=0, df=18)]
        got = []
        for m in msgs:
            self.assertEqual(pms.crc(m.hex()), 0)
            got.append(lib.sbd_decode_modes(m, ctypes.byref(harness.SbdModes())))
        self.assertEqual(got, [1] * len(msgs))

    def test_sb_uat_correct_and_sbd_decode_uat(self):
        rng = random.Random(51003)
        lib, got = harness.lib(), []
        for kind in (LONG, BASIC):
            clean = harness.uat_block(good_payload(kind))
            dirty = bytearray(clean)
            for p in rng.sample(range(kind[0]), 3):
                dirty[p] ^= rng.randrange(1, 256)
            for block in (clean, bytes(dirty)):
                self.assertIsNotNone(rs_expect(block, kind))
                got.append(c_correct_raw(block)[0])
                got.append(lib.sbd_decode_uat(block, len(block), ctypes.byref(harness.SbdUat())))
        self.assertEqual(got, [1] * 8)


# ------------------------------------------------------------------ stateless 1090ES decoder
VECTORS = json.loads((harness.VECTORS / "adsb_emitter_categories.json").read_text())["mapping"]


class TestSbdEmitter(unittest.TestCase):
    """SBD-EMITTER. The emitter of an identification message comes from the type code and category field only.
    Expected codes: verification/vectors/adsb_emitter_categories.json (EASA CS-ACNS Table 13 sets by type code, GDL90
    Table 11 by meaning). Addresses chosen so their low 3 bits differ from the category (ending in 0, 8, 7, F and
    category XOR 5). Note: the gap file cites a GDL90 Table 11 mapping in docs/Decoder-Spec.md; that document has
    no emitter mapping for 1090ES (only the UAT field), so the vector file is the source used."""

    ADDRS = (0xA00000, 0xA00008, 0xABCDE7, 0x00000F)

    def cases(self, decision):
        for row in VECTORS:
            if bool(row.get("decision")) != decision:
                continue
            for a in self.ADDRS + (0xC00000 | (row["ca"] ^ 5),):
                if a & 7 != row["ca"]:
                    yield row, a

    def run_decoder(self, decision):
        bad = []
        for row, addr in self.cases(decision):
            r = harness.c_decode_modes(adsb.df17(addr, F.identification_me_codes(F.chars("GAPE    "), row["tc"],
                                                                                  row["ca"])))
            if r is None or r.emitter != row["gdl90"]:
                bad.append((row["tc"], row["ca"], hex(addr), r and r.emitter))
        return bad

    def test_decoder_specified_codes(self):
        """Evidence: independent (CS-ACNS Table 13 and GDL90 Table 11, via the vector file)."""
        self.assertEqual(self.run_decoder(False), [])

    def test_decoder_reserved_codes(self):
        """Evidence: documented requirement (the vector file's recorded decision: reserved codes give 0)."""
        self.assertEqual(self.run_decoder(True), [])

    def test_bridges_tc4_category_1(self):
        """Evidence: independent. TC 4 category 1 (light) gives GDL90 emitter 1 in the Traffic Report, both bridges,
        whatever the address's low bits."""
        bad = []
        for name in C.NAMES:
            for i, addr in enumerate((0xA00000, 0xA00008, 0xA00006, 0xA0000F)):
                b = C.new(name)
                C.feed(b, [C.modes(addr, F.identification_me_codes(F.chars("GAPE    "), 4, 1))]
                       + C.pair(addr, 33.5, -112.0), 10.0)
                r = [x for x in harness.reports(b.tick(11.0)) if x.address == addr]
                if not r or r[0].emitter != 1:
                    bad.append((name, hex(addr), r and r[0].emitter))
        self.assertEqual(bad, [])


def surface_me(tc, mov, status, trk, odd=0, yz=40000, xz=50000):
    return (tc << 51 | mov << 44 | status << 43 | trk << 36 | odd << 34 | yz << 17 | xz).to_bytes(7, "big")


class TestSbdSurfaceVelocity(unittest.TestCase):
    """SBD-SURFACE-VELOCITY. Evidence: documented requirement (core/sbdecode.h has_vel; docs/Decoder-Spec.md surface
    velocity: speed for movement 1-124, track when the status bit is set). has_vel is 1 exactly when the message has
    a speed or a valid track. Every surface type code; movement 0, 1, 124, 125 and 127; status 0 and 1."""

    def test_has_vel(self):
        bad = []
        for tc in (5, 6, 7, 8):
            for mov in (0, 1, 2, 124, 125, 127):
                for status in (0, 1):
                    r = harness.c_decode_modes(adsb.df17(0xA2B3C4, surface_me(tc, mov, status, 77)))
                    want = int(1 <= mov <= 124 or status == 1)
                    if r is None or r.has_vel != want or r.vel.has_spd != int(1 <= mov <= 124) \
                            or r.vel.has_trk != status:
                        bad.append((tc, mov, status, r and (r.has_vel, r.vel.has_spd, r.vel.has_trk)))
        self.assertEqual(bad, [])


def velocity_raw(sub, extra_bits=()):
    v = put(put(0, 0, 4, 19), 5, 7, sub)
    for bit in extra_bits:
        v = put(v, bit, bit, 1)
    return v.to_bytes(7, "big")


class TestSbdTc19ReservedSubtype(unittest.TestCase):
    """SBD-TC19-RESERVED-SUBTYPE. Evidence: documented requirement (docs/Decoder-Spec.md: sbd_decode_modes and both
    bridges ignore a type code 19 message whose subtype is 0 or 5-7, which DO-260B reserves). has_vel is 0, compared
    exactly, with the intent-change flag set (ME bit 9 counting from 1, bit 8 counting from 0, both tried) and with
    every non-subtype ME bit set."""

    def test_decoder(self):
        bad = []
        everything = [b for b in range(8, 56)]
        for sub in (0, 5, 6, 7):
            for extra in ((8,), (9,), (8, 9), everything):
                r = harness.c_decode_modes(adsb.df17(0xA3B4C5, velocity_raw(sub, extra)))
                if r is not None and (r.has_vel != 0 or r.vel.has_spd or r.vel.has_trk or r.vel.has_vs):
                    bad.append((sub, extra[:3], r.has_vel))
        self.assertEqual(bad, [])

    def test_bridges(self):
        """A positioned target, then subtype 0 with only the intent-change flag set: no speed, track or vertical
        rate in the report (ICD 0xFFF, 0x800, track type 0)."""
        bad = []
        for name in C.NAMES:
            for bit in (8, 9):
                b, icao = C.new(name), 0xA3B4C6 + bit
                C.feed(b, C.pair(icao, 33.5, -112.0) + [C.modes(icao, velocity_raw(0, (bit,)))], 10.0)
                r = [x for x in harness.reports(b.tick(11.0)) if x.address == icao]
                if not r or (r[0].hvel_code, r[0].vvel_code, r[0].misc & 3) != (0xFFF, 0x800, 0):
                    bad.append((name, bit, r and (hex(r[0].hvel_code), hex(r[0].vvel_code), r[0].misc & 3)))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ Traffic Report encoding
def gillham_codes(feet):
    """12-bit altitude fields with Q = 0 whose docs/Decoder-Spec.md decoding is feet (written from the text, in
    test_p4_modes_typecodes), confirmed with pyModeS."""
    out = []
    for raw in range(4096):
        if raw & 0x10:                                   # Q bit (bit 8 of the 13-bit code, bit 4 of the field)
            continue
        if decode_spec_altitude(raw) == feet:
            me = 11 << 51 | raw << 36 | adsb.cpr_airborne(33.5, -112.0, 0)[0] << 17 | adsb.cpr_airborne(33.5, -112.0, 0)[1]
            if pms.adsb.altitude(adsb.df17(0xA00000, me.to_bytes(7, "big")).hex()) == feet:
                out.append(raw)
    return out


class TestGdl90AltitudeFloor(unittest.TestCase):
    """GDL90-ALTITUDE-FLOOR. Evidence: proposed requirement (GDL90 ICD 3.5.1.4: 25 ft resolution, offset -1000 ft,
    0xFFF invalid; the floor rule is the gap file's). Gillham altitudes -1200 and -1100 ft (the only reachable values
    below -1000) are sent as code 0x000; controls -1000 ft (code 0) and -900 ft (code 4) per the ICD formula."""

    def test_both_bridges(self):
        bad = []
        for feet, want in ((-1200, 0x000), (-1100, 0x000), (-1000, 0x000), (-900, 0x004)):
            raws = gillham_codes(feet)
            self.assertTrue(raws, feet)
            for raw in raws[:3]:
                for name in C.NAMES:
                    b, icao = C.new(name), 0xA50000 + raw
                    msgs = []
                    for odd in (0, 1):
                        yz, xz = adsb.cpr_airborne(33.5, -112.0, odd)
                        me = 11 << 51 | raw << 36 | odd << 34 | yz << 17 | xz
                        msgs.append(C.modes(icao, me.to_bytes(7, "big")))
                    C.feed(b, msgs, 10.0)
                    r = [x for x in harness.reports(b.tick(11.0)) if x.address == icao]
                    if not r or r[0].alt_code != want:
                        bad.append((name, feet, hex(raw), r and hex(r[0].alt_code)))
        self.assertEqual(bad, [])


def uat_with_callsign_codes(address, codes, emitter=1):
    """UAT long payload type 1 whose eight call sign characters are raw base-40 codes (docs/Decoder-Spec.md)."""
    w0 = emitter * 1600 + codes[0] * 40 + codes[1]
    w1 = codes[2] * 1600 + codes[3] * 40 + codes[4]
    w2 = codes[5] * 1600 + codes[6] * 40 + codes[7]
    extra = {17: w0 >> 8, 18: w0 & 0xFF, 19: w1 >> 8, 20: w1 & 0xFF, 21: w2 >> 8, 22: w2 & 0xFF}
    p = Payload(mdb_type=1, address=address, lat_raw=F.deg_code(33.5) & 0x7FFFFF,
                lon_raw=F.deg_code(-112.0) & 0xFFFFFF, alt_raw=241, nic=8, airground=0, vel_a=signed11(100),
                vel_b=signed11(0), emitter=emitter, nacp=9, capability_flags=0x02, extra=extra)
    return harness.sentry_uat_datagram(pack(p))


B40 = {c: i for i, c in enumerate("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")}


class TestTrafficCallsignCharset(unittest.TestCase):
    """TRAFFIC-CALLSIGN-CHARSET. UAT call signs with an inner space (base-40 36 and 37) or period (38 and 39)."""

    CASES = [("N1", 36, "2"), ("N1", 37, "2"), ("N1", 38, "2"), ("N1", 39, "2"), ("AB", 36, "CD9"), ("Z", 39, "9")]

    def reports(self):
        out = []
        for i, (head, mid, tail) in enumerate(self.CASES):
            codes = [B40[c] for c in head] + [mid] + [B40[c] for c in tail]
            codes += [36] * (8 - len(codes))
            for name in C.NAMES:
                b, addr = C.new(name), 0xA60000 + i
                b.feed(uat_with_callsign_codes(addr, codes), harness.SENTRY, 10.0)
                r = [x for x in harness.reports(b.tick(10.5)) if x.address == addr]
                out.append((name, head, mid, tail, r[0].callsign_raw if r else None))
        return out

    def test_icd_charset_and_justification(self):
        """Evidence: independent (GDL90 ICD 3.5.1.11/12: '0'-'9', 'A'-'Z', space only as trailing padding)."""
        bad = []
        for name, head, mid, tail, raw in self.reports():
            text = raw.decode("ascii") if raw else None
            if text is None or not harness.gdl90_reader.callsign_is_valid(raw) or " " in text.rstrip(" ") \
                    or (text.rstrip(" ") and text[0] == " "):
                bad.append((name, head, mid, tail, text))
        self.assertEqual(bad, [])

    def test_inner_characters_dropped(self):
        """Evidence: proposed requirement (dropping, rather than replacing, comes from a design comment, not a
        document; docs/Decoder-Spec.md only removes trailing spaces in the UAT decoder). "N1 2" -> "N12     "."""
        bad = []
        for name, head, mid, tail, raw in self.reports():
            want = (head + tail).ljust(8).encode()
            if raw != want:
                bad.append((name, head, mid, tail, raw))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ Sentry input
class TestSentry0x24Length(unittest.TestCase):
    """SENTRY-0x24-LENGTH. Evidence: documented requirement (core/sbcore.h "0x24 (raw, uncorrected UAT)";
    docs/Sentry-Protocol.md: 0x24 carries the 48-byte message, basic messages RS(30,18)). A 0x24 frame whose payload
    after the 4-byte header is not 48 or 30 bytes counts as uat_bad and creates no target: 34 and 18 (the corrected
    lengths sb_feed_uat accepts), 47, 49, 29, 31. Controls 48 and 30 decode."""

    def test_lengths(self):
        long_p, basic_p = good_payload(LONG, 0xA70001), good_payload(BASIC, 0xA70002)
        cases = [(34, long_p, False), (18, basic_p, False), (47, harness.uat_block(long_p)[:47], False),
                 (49, harness.uat_block(long_p) + b"\x00", False), (29, harness.uat_block(basic_p)[:29], False),
                 (31, harness.uat_block(basic_p) + b"\x00", False), (48, harness.uat_block(long_p), True),
                 (30, harness.uat_block(basic_p), True)]
        bad = []
        for n, body, ok in cases:
            self.assertEqual(len(body), n)
            for name in C.NAMES:
                b = C.new(name)
                before = b.stats.uat_bad
                b.feed(harness.gdl90_reader.stuff(b"\x24\xff\xff\xff" + body), harness.SENTRY, 10.0)
                bad_count = b.stats.uat_bad - before
                reported = [r.address for r in harness.reports(b.tick(10.5)) if r.message_id == 20]
                if ok and (bad_count != 0 or not reported):
                    bad.append((name, n, "control", bad_count, reported))
                if not ok and (bad_count != 1 or reported):
                    bad.append((name, n, bad_count, list(map(hex, reported))))
        self.assertEqual(bad, [])


class TestConfigDefaults(unittest.TestCase):
    """CONFIG-DEFAULTS. Evidence: documented requirement (core/sbcore.h: ownship_icao "-1 = none";
    sb_config_defaults "192.168.4.1, no ownship filter, stale 15 s, no relay")."""

    def c_default_bridge(self, lib):
        cfg = sbcore_ffi.Config()
        lib.sb_config_defaults(ctypes.byref(cfg))
        buf = ctypes.create_string_buffer(lib.sb_bridge_size())
        lib.sb_init(buf, ctypes.byref(cfg))
        return cfg, buf

    def test_c_values(self):
        for lib in (harness.lib(), sbcore_ffi.load(256)):
            cfg, _ = self.c_default_bridge(lib)
            self.assertEqual((cfg.ownship_icao, cfg.sentry_ip, cfg.stale_s, cfg.relay), (-1, 0xC0A80401, 15.0, 0))

    def test_address_000000_reported_with_defaults(self):
        """C: a bridge initialised from sb_config_defaults unchanged; Python: bridge.Bridge with no ownship ICAO.
        A UAT target and a 1090ES target with address 000000 are reported."""
        bad = []
        frames = [harness.sentry_uat_datagram(good_payload(LONG, 0x000000))]
        modes = C.pair(0x000000, 33.6, -112.1)
        for kind, dgs in (("uat", frames), ("1090", modes)):
            lib = harness.lib()
            _, buf = self.c_default_bridge(lib)
            out = []
            emit = sbcore_ffi.EMIT_FN(lambda ctx, p, n: out.append(ctypes.string_at(p, n)))
            for i, d in enumerate(dgs):
                lib.sb_feed(buf, d, len(d), sbcore_ffi.ip(harness.SENTRY), 10.0 + 0.25 * i, emit, None)
            lib.sb_tick(buf, 11.0, emit, None)
            if 0 not in [r.address for r in harness.reports(out) if r.message_id == 20]:
                bad.append(("c", kind))
            b = harness.python_bridge()
            C.feed(b, dgs, 10.0)
            if 0 not in C.report_addresses(b.tick(11.0)):
                bad.append(("python", kind))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ callouts
LINE_HOUR = "Traffic, {} o'clock,"


def callout(name, own_codes, track_code, tgt_codes, track_type=1):
    """Ownship report at exact codes with the given track byte, a UAT target at exact codes (5000 ft both)."""
    b = C.new(name)
    dgs = [C.own(codes=own_codes, track=track_code * 360 / 256, track_type=track_type), C.uat(0xA80001, codes=tgt_codes)]
    C.feed(b, dgs, 10.0)
    b.tick(10.5)
    return b.callouts(10.5)


class TestCalloutOwnTrack(unittest.TestCase):
    """CALLOUT-OWN-TRACK. Evidence: documented requirement (core/sbcore.h: callouts measure from ownship's true track
    or heading; GDL90 ICD 3.4 / 3.5.1.10: track byte at 360/256 degrees per count; clock hour = relative bearing
    rounded to 30 degrees, as in test_p4_callouts). Track codes 128 (180 deg), 64, 200 and 255; targets 1.5 NM away at
    relative bearings 14.7 and 15.4 degrees (hours 12 and 1), and 44.6 / 45.4 (1 and 2). The true bearing between the
    exact code positions is computed with the documented metric; every case is at least 0.2 degrees from an hour
    boundary. True track (type 1) and true heading (type 3)."""

    def test_track_codes(self):
        own = (F.deg_code(33.5), F.deg_code(-112.0))
        bad = []
        for code in (128, 64, 200, 255):
            track = code * 360 / 256
            for rel in (14.7, 15.4, 44.6, 45.4):
                p = F.offset(F.code_point(own), (track + rel) % 360, 1.5)
                tgt = (F.deg_code(p[0]), F.deg_code(p[1]))
                true_rel = (F.bearing_deg(F.code_point(own), F.code_point(tgt)) - track) % 360
                self.assertGreater(abs(true_rel % 30 - 15), 0.2, (code, rel))
                want = round(true_rel / 30) % 12 or 12
                for tt in (1, 3):
                    for name in C.NAMES:
                        text = callout(name, own, code, tgt, tt)
                        if not text.startswith(LINE_HOUR.format(want)):
                            bad.append((name, code, tt, rel, want, text))
        self.assertEqual(bad, [])


class TestCalloutClockRounding(unittest.TestCase):
    """CALLOUT-CLOCK-ROUNDING. Evidence: proposed requirement (gap file: hour = round(relative / 30), ties to even,
    modulo 12, 0 as 12; relative bearing normalized into [0, 360)). Exact relative bearings: ownship on the equator
    (latitude code 0) and a UAT target 1.5 NM due east, west, north or south on the code grid, so the true bearing is
    exactly 90, 270, 0 or 180 degrees (a zero sine or cosine term in the great-circle bearing); track codes that are
    multiples of 32 (45 degrees, exact). Ties at 45, 135, 225 and 315 degrees give 2, 4, 8 and 10 o'clock; exact 0
    gives 12, exact 180 gives 6. The window just above 15 + 30k degrees (by less than 3e-14) is not checked: whether
    a computed bearing lands there depends on the product's floating-point evaluation, which no document fixes."""

    def test_exact_ties(self):
        own = (0, F.deg_code(10.0))
        step = round(1.5 / F.NM_PER_LAT_CODE)
        targets = {90.0: (0, own[1] + step), 270.0: (0, own[1] - step), 0.0: (step, own[1]), 180.0: (-step, own[1])}
        bad = []
        for bearing, tgt in targets.items():
            self.assertEqual(F.bearing_deg(F.code_point(own), F.code_point(tgt)), bearing)
            for code in range(0, 256, 32):
                rel = (bearing - code * 360 / 256) % 360
                want = round(rel / 30) % 12 or 12
                for name in C.NAMES:
                    text = callout(name, own, code, tgt)
                    if not text.startswith(LINE_HOUR.format(want)):
                        bad.append((name, bearing, code, rel, want, text))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ range plot
class TestRangeNorthWrap(unittest.TestCase):
    """RANGE-NORTH-WRAP. Evidence: documented requirement (core/sbcore.h sb_range_nm: 36 sectors of 10 degrees
    clockwise from true north). cfg.ref = 40, 1e-16 and a UAT target at longitude code 0 one degree north: its true
    bearing is a hair below 360, so sector 35 holds its distance and no other sector of either band changes. Mirror:
    ref longitude -1e-16 (a hair east of north: sector 0), and 0 (due north: sector 0)."""

    def test_sectors(self):
        tgt = (F.deg_code(41.0), 0)
        bad = []
        for ref_lon, sector in ((1e-16, 35), (-1e-16, 0), (0.0, 0)):
            d = F.dist_nm((40.0, ref_lon), F.code_point(tgt))
            for name in C.NAMES:
                b = C.new(name, ref=(40.0, ref_lon))
                b.feed(C.uat(0xA90001, codes=tgt), harness.SENTRY, 10.0)
                b.tick(10.5)
                rows = b.range_nm
                want = [[0.0] * 36, [d if s == sector else 0.0 for s in range(36)]]
                got = [list(rows[0]), list(rows[1])]
                if any(abs(g - w) > 1e-6 for gr, wr in zip(got, want) for g, w in zip(gr, wr)):
                    bad.append((name, ref_lon, [(band, s, v) for band in (0, 1) for s, v in enumerate(got[band]) if v]))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ exposed state
class TestAdsbVersionUntilOneArrives(unittest.TestCase):
    """EXPOSED-INTERNAL-STATE, the documented part. Evidence: documented requirement (core/sbcore.h sb_target
    adsb_version "-1 until one arrives"). A new target admitted by identification, by a 1090ES position pair or by a
    UAT message reads -1 until an operational status message arrives; then the version it carries (2). C core only
    (1024 and 256 builds): the Python target object is not a documented interface."""

    def test_new_targets(self):
        from test_p4_table import Target
        from test_p4_modes_typecodes import opstatus_me, message
        bad = []
        for lib in (harness.lib(), sbcore_ffi.load(256)):
            b = sbcore_ffi.CBridge(lib, sentry_ip=harness.SENTRY)
            C.feed(b, [C.ident(0xAA0001, F.chars("GAPE    ")), *C.pair(0xAA0002, 33.5, -112.0),
                       C.uat(0xAA0003, 33.6, -112.1)], 10.0)
            seen = {}
            for i in range(8):
                t = Target.from_address(lib.sb_target_at(b.buf, i))
                if t.used:
                    seen[t.icao] = t.adsb_version
            if seen != {0xAA0001: -1, 0xAA0002: -1, 0xAA0003: -1}:
                bad.append(("new", {hex(k): v for k, v in seen.items()}))
            b.feed(harness.sentry_modes_datagram(message(opstatus_me(0, 2, 0, 9), icao=0xAA0002)), harness.SENTRY, 11.0)
            for i in range(8):
                t = Target.from_address(lib.sb_target_at(b.buf, i))
                if t.used and t.icao == 0xAA0002 and t.adsb_version != 2:
                    bad.append(("after status", t.adsb_version))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
