"""Independent UAT evidence: production C and Python decoders against the dump978 decoder.

Inputs: real downlink payloads recorded by dump978's author, and constructed payloads that reach states the
recording lacks. Expected values come only from dump978 (verification/uat_compare.py). Disagreements must be
explained by verification/adjudications.json; unexplained ones fail, and so do entries that explain nothing.
"""
import collections
import json
import unittest

import harness
from harness import ROOT
from independent.uat_builder import Payload, pack, signed11
from uat_cases import cases
from uat_compare import diff, expected_from_oracle, explain, production_views

ADJUDICATIONS = {e["id"] for e in json.loads((ROOT / "verification" / "adjudications.json").read_text())["entries"]
                 if e["oracle"] == "dump978"}


def compare(payloads):
    rows = harness.dump978(payloads)
    unexplained, used = [], collections.Counter()
    for payload, oracle in zip(payloads, rows):
        expected = expected_from_oracle(oracle)
        for impl, view in production_views(payload).items():
            for field in diff(expected, view):
                reason = explain(payload, oracle, field)
                if reason is None:
                    unexplained.append((impl, field, payload.hex(), expected.get(field), view and view.get(field)))
                else:
                    used[reason] += 1
    return unexplained, used


class TestBuilderAgainstOracle(unittest.TestCase):
    """The packer is trusted only after dump978 reads back the raw codes it placed."""

    def test_raw_codes_round_trip_through_dump978(self):
        p = Payload(mdb_type=1, qualifier=2, address=0xABCDEF, lat_raw=0x123456, lon_raw=0xFEDCBA, alt_geo=1,
                    alt_raw=241, nic=10, airground=0, vel_a=signed11(87), vel_b=signed11(-12),
                    vv_raw=0x400 | 0x200 | 3, emitter=14, callsign="N825V", emergency=3, nacp=9,
                    capability_flags=0x02, sec_alt_raw=300)
        o, = harness.dump978([pack(p)])
        self.assertEqual((o["mdb_type"], o["address_qualifier"], o["address"]), (1, 2, 0xABCDEF))
        self.assertEqual((o["lat"], o["lon"]), (0x123456 * 360 / (1 << 24), 0xFEDCBA * 360 / (1 << 24) - 360))
        self.assertEqual((o["altitude_type"], o["altitude"], o["nic"]), (2, 240 * 25 - 1000, 10))
        self.assertEqual((o["ns_vel"], o["ew_vel"], o["vert_rate"], o["vert_rate_source"]), (87, -12, -128, 1))
        self.assertEqual((o["emitter_category"], o["callsign"], o["emergency_status"], o["nac_p"]), (14, "N825V", 3, 9))
        self.assertEqual((o["sec_altitude_type"], o["sec_altitude"]), (1, 299 * 25 - 1000))


class TestReedSolomonAgainstReedsolo(unittest.TestCase):
    """RS(48,34) and RS(30,18) correct at most t = nroots/2 byte errors. With t+1 or more errors a decoder must
    reject the block or return a valid codeword within t errors of it; it may never report more than t
    corrected errors. Codewords and the validity test come from reedsolo."""

    def check(self, impl, nroots, n, rng, nerr):
        import reedsolo
        rs = reedsolo.RSCodec(nroots, fcr=120, prim=0x187, generator=2, c_exp=8)
        data = bytes(rng.randrange(256) for _ in range(n - nroots))
        block = bytearray(rs.encode(data))
        for pos in rng.sample(range(n), nerr):
            block[pos] ^= rng.randrange(1, 256)
        result = impl(bytes(block), nroots)
        if result is None:
            return None if nerr > nroots // 2 else "rejected a correctable block"
        fixed, count = result
        if count > nroots // 2:
            return f"reported {count} corrected errors, more than t = {nroots // 2}"
        if not rs.check(rs.encode(fixed))[0] or sum(a != b for a, b in zip(rs.encode(fixed), block)) > nroots // 2:
            return "accepted output is not a codeword within t of the received block"
        if nerr <= nroots // 2 and fixed != data:
            return "wrong correction within t"
        return None

    def test_c_and_python_at_and_beyond_the_radius(self):
        import ctypes
        import random
        import uat as production_uat
        lib = harness.lib()
        lib.sb_uat_correct.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]

        def c_impl(block, nroots):
            out, nerr = ctypes.create_string_buffer(34), ctypes.c_int()
            if not lib.sb_uat_correct(block, len(block), out, ctypes.byref(nerr)):
                return None
            return out.raw[:len(block) - nroots], nerr.value

        rng = random.Random(978)
        bad = []
        for name, impl in (("c", c_impl), ("python", production_uat.rs_correct)):
            for nroots, n in ((14, 48), (12, 30)):
                t = nroots // 2
                for nerr in (t, t + 1, t + 2, t + 4):
                    for _ in range(300):
                        problem = self.check(impl, nroots, n, rng, nerr)
                        if problem:
                            bad.append((name, n, nerr, problem))
        self.assertEqual(bad[:10], [], f"{len(bad)} failures")


class TestRecordedCorpus(unittest.TestCase):
    def test_every_recorded_payload_decodes_as_dump978_does(self):
        payloads = harness.dump978_sample_payloads()
        self.assertEqual(len(payloads), 439)      # the pinned file; a different count means a different corpus
        unexplained, used = compare(payloads)
        self.assertEqual(unexplained, [], f"{len(unexplained)} disagreements, first: {unexplained[:3]}")
        self.assertEqual(sum(used.values()), 0, used)   # real traffic needs no adjudication


class TestConstructedCoverage(unittest.TestCase):
    def test_constructed_payloads_decode_as_dump978_does(self):
        payloads = cases()
        unexplained, used = compare(payloads)
        self.assertEqual(unexplained, [], f"{len(unexplained)} disagreements, first: {unexplained[:5]}")
        self.assertEqual(set(used), ADJUDICATIONS, "an adjudication no longer matches anything, or is missing")

    def test_constructed_set_reaches_every_state(self):
        rows = harness.dump978(cases())
        self.assertEqual({o["airground_state"] for o in rows}, {0, 1, 2, 3})
        self.assertEqual({o["track_type"] for o in rows if o["airground_state"] == 2}, {0, 1, 2, 3})
        self.assertTrue(any(o["track"] >= 180 for o in rows if o["airground_state"] == 2 and o["track_type"]))
        self.assertEqual({o["emitter_category"] for o in rows if o["has_ms"]}, set(range(40)))
        self.assertEqual({o["emergency_status"] for o in rows if o["has_ms"]}, set(range(8)))
        self.assertEqual({o["mdb_type"] for o in rows}, set(range(32)))


if __name__ == "__main__":
    unittest.main()
