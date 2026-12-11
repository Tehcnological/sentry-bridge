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
