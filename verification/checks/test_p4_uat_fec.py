"""UAT ADS-B Reed-Solomon error correction, checked against reedsolo (independent oracle).

Code parameters from docs/Sentry-Protocol.md ("UAT messages need error correction"): RS(48,34) for long and
RS(30,18) for basic ADS-B messages over GF(256), primitive polynomial 0x187, first consecutive root 120; so
t = 7 (long) and t = 6 (basic) correctable byte errors. Documented behaviour beyond t (docs/How-It-Works.md step 2,
docs/Sentry-Protocol.md): a block that cannot be corrected is dropped, never used. Reported count: core/sbdecode.h
"fec_errors: bytes corrected".

Expected values: for every received block, reedsolo's bounded-distance decoding (the unique codeword within t
byte errors, or none); the distance from the received block to that codeword is the expected error count.
Implementations: C sb_uat_correct and sbd_decode_uat (raw FEC block), Python uat.rs_correct and uat.decode_frame,
and both bridges end to end. FIS-B uplink blocks are not covered: the Sentry corrects them before sending
(docs/Sentry-Protocol.md), so no uplink decoder is part of the documented interface.
"""
import ctypes
import random
import unittest

import reedsolo

import harness
from independent.uat_builder import Payload, pack, signed11

LONG, BASIC = (48, 34), (30, 18)          # (n, k)
ADDRESS = 0xA0F00D


def codec(n, k):
    return reedsolo.RSCodec(n - k, fcr=120, prim=0x187, generator=2, c_exp=8)


def payload(kind, address=ADDRESS):
    lat, lon = 33.5, -112.0
    fields = dict(address=address, lat_raw=round(lat * (1 << 24) / 360) & 0x7FFFFF,
                  lon_raw=round(lon * (1 << 24) / 360) & 0xFFFFFF, alt_raw=241, nic=8, airground=0,
                  vel_a=signed11(100), vel_b=signed11(10), vv_raw=0)
    if kind == LONG:
        return pack(Payload(mdb_type=1, emitter=1, callsign="FEC1", nacp=9, **fields))
    return pack(Payload(mdb_type=0, long=False, **fields))


def encode(data, kind):
    return bytes(codec(*kind).encode(data))


def expect(block, kind):
    """reedsolo's answer: (data, errors) for a block within t of a codeword, else None."""
    n, k = kind
    try:
        _, full, _ = codec(*kind).decode(bytearray(block))
    except reedsolo.ReedSolomonError:
        return None
    full = bytes(full)
    dist = sum(a != b for a, b in zip(full, block))
    assert dist <= (n - k) // 2 and codec(*kind).check(full)[0]
    return full[:k], dist


def corrupt(block, positions, rng):
    out = bytearray(block)
    for p in positions:
        out[p] ^= rng.randrange(1, 256)
    return bytes(out)


# ------------------------------------------------------------------ implementations (production drivers)
def c_correct(block, kind):
    lib = harness.lib()
    lib.sb_uat_correct.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    out, nerr = ctypes.create_string_buffer(48), ctypes.c_int()
    if not lib.sb_uat_correct(block, len(block), out, ctypes.byref(nerr)):
        return None
    return out.raw[:kind[1]], nerr.value


def py_correct(block, kind):
    import uat
    return uat.rs_correct(block, kind[0] - kind[1])


def c_decode(block, kind):
    r = harness.c_decode_uat(block)
    return None if r is None else (r.address, r.fec_errors)


def py_frame(block, kind):
    import uat
    r = uat.decode_frame(b"\x24\xff\xff\xff" + block)
    return None if r is None else (r.address, r.fec_errors)


CORRECTORS = {"c sb_uat_correct": c_correct, "python rs_correct": py_correct}
DECODERS = {LONG: {"c sbd_decode_uat": c_decode, "python decode_frame": py_frame},
            BASIC: {"c sbd_decode_uat": c_decode}}


class Base(unittest.TestCase):
    def run_cases(self, kind, blocks):
        """blocks: list of (label, received block). Every corrector and decoder must do what reedsolo says."""
        data = payload(kind)
        t = (kind[0] - kind[1]) // 2
        bad = []
        for label, block in blocks:
            want = expect(block, kind)
            for name, impl in CORRECTORS.items():
                got = impl(block, kind)
                if want is None and got is not None:
                    bad.append((name, label, "accepted an uncorrectable block", got[1]))
                elif want is not None and got != want:
                    bad.append((name, label, "want", want[1], "got", got and got[1], got and got[0] == want[0]))
                if got is not None and got[1] > t:
                    bad.append((name, label, "reported more than t corrections", got[1]))
            for name, impl in DECODERS[kind].items():
                got = impl(block, kind)
                if want is None and got is not None:
                    bad.append((name, label, "decoded an uncorrectable block"))
                elif want is not None and want[0] == data and got != (ADDRESS, want[1]):
                    bad.append((name, label, "want", (ADDRESS, want[1]), "got", got))
        return bad


class TestWithinCapacity(Base):
    """REQ-P4-UAT-RS-CORRECT: 0 to t byte errors are corrected to the transmitted payload and the count is the
    number of bytes in error (boundaries: 0, 1, t - 1, t; long t = 7, basic t = 6)."""

    def test_random_positions_every_count_up_to_t(self):
        rng = random.Random(28201)
        for kind in (LONG, BASIC):
            n, k = kind
            t = (n - k) // 2
            good = encode(payload(kind), kind)
            blocks = []
            for nerr in range(t + 1):
                for trial in range(60):
                    blocks.append((f"{n}:{nerr}:{trial}", corrupt(good, rng.sample(range(n), nerr), rng)))
            for label, block in blocks:
                self.assertEqual(expect(block, kind)[0], payload(kind), label)    # oracle self-check
            self.assertEqual(self.run_cases(kind, blocks)[:10], [], kind)

    def test_first_and_last_data_and_parity_bytes(self):
        rng = random.Random(28202)
        for kind in (LONG, BASIC):
            n, k = kind
            t = (n - k) // 2
            good = encode(payload(kind), kind)
            sets = {"first data": [0], "last data": [k - 1], "first parity": [k], "last parity": [n - 1],
                    "both ends": [0, n - 1], "data edges": [0, k - 1], "parity edges": [k, n - 1],
                    "t in parity": list(range(n - t, n)), "t in data from 0": list(range(t)),
                    "t ending at last data": list(range(k - t, k)), "t spread": list(range(0, n, n // t))[:t]}
            blocks = [(f"{n}:{label}", corrupt(good, pos, rng)) for label, pos in sets.items()]
            for label, block in blocks:
                self.assertIsNotNone(expect(block, kind), label)
            self.assertEqual(self.run_cases(kind, blocks), [], kind)

    def test_bursts_up_to_t(self):
        rng = random.Random(28203)
        for kind in (LONG, BASIC):
            n, k = kind
            t = (n - k) // 2
            good = encode(payload(kind), kind)
            blocks = []
            for length in range(1, t + 1):
                for start in (0, k // 2, k - length // 2 - 1, n - length):     # start, middle, across, end
                    blocks.append((f"{n}:burst {length}@{start}", corrupt(good, range(start, start + length), rng)))
            self.assertEqual(self.run_cases(kind, blocks), [], kind)


class TestBeyondCapacity(Base):
    """REQ-P4-UAT-RS-REJECT: with t + 1 or more byte errors a block is dropped, unless it lies within t of another
    codeword (then reedsolo gives that codeword, and a decoder can only do the same). Boundaries: t + 1, t + 2,
    2t (all parity symbols' worth), and every byte; bursts of t + 1; a count above t is never reported."""

    def test_random_counts_above_t(self):
        rng = random.Random(28204)
        for kind in (LONG, BASIC):
            n, k = kind
            t = (n - k) // 2
            good = encode(payload(kind), kind)
            blocks = []
            for nerr in (t + 1, t + 2, t + 4, 2 * t, n):
                for trial in range(150):
                    blocks.append((f"{n}:{nerr}:{trial}", corrupt(good, rng.sample(range(n), nerr), rng)))
            self.assertEqual(self.run_cases(kind, blocks)[:10], [], kind)

    def test_bursts_of_t_plus_one_and_all_parity(self):
        rng = random.Random(28205)
        for kind in (LONG, BASIC):
            n, k = kind
            t = (n - k) // 2
            good = encode(payload(kind), kind)
            blocks = [(f"{n}:burst {t + 1}@{s}", corrupt(good, range(s, s + t + 1), rng))
                      for s in (0, k // 2, k - t // 2 - 1, n - t - 1)]
            blocks.append((f"{n}:all parity", corrupt(good, range(k, n), rng)))
            blocks.append((f"{n}:all data", corrupt(good, range(k), rng)))
            for label, block in blocks:
                self.assertIsNone(expect(block, kind), label)        # these particular blocks: no codeword near
            self.assertEqual(self.run_cases(kind, blocks), [], kind)


class TestBridgesEndToEnd(unittest.TestCase):
    """REQ-P4-UAT-RS-BRIDGE: through both bridges (Sentry 0x24 frames, long blocks): t errors still give the
    target at its address; a block reedsolo cannot correct (t + 1 errors) gives no report at all, so no damaged
    address or position reaches the EFB (docs/How-It-Works.md, docs/Sentry-Protocol.md)."""

    def test_correctable_reported_uncorrectable_dropped(self):
        rng = random.Random(28206)
        t = (LONG[0] - LONG[1]) // 2
        for name in ("python", "c"):
            ok_addr, bad_addr = 0xA1A1A1, 0xB2B2B2
            b = harness.both_bridges()[name]
            good = encode(payload(LONG, ok_addr), LONG)
            fixed = corrupt(good, rng.sample(range(48), t), rng)
            self.assertEqual(expect(fixed, LONG)[1], t)
            dropped = []
            src = encode(payload(LONG, bad_addr), LONG)
            while len(dropped) < 20:
                block = corrupt(src, rng.sample(range(48), t + 1), rng)
                if expect(block, LONG) is None:
                    dropped.append(block)
            for i, block in enumerate([fixed] + dropped):
                b.feed(harness.gdl90_reader.stuff(b"\x24\xff\xff\xff" + block), harness.SENTRY, 10.0 + i * 0.01)
            reps = harness.reports(b.tick(10.5))
            self.assertEqual([r.address for r in reps], [ok_addr], name)


if __name__ == "__main__":
    unittest.main()
