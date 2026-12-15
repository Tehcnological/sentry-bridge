"""1090ES type-code, subtype, downlink-format and integrity handling, checked from the specifications.

Sources (verification/sources.json): DO-260B message formats as reproduced in J. Sun, The 1090 Megahertz Riddle
("1090-riddle") and implemented by pyModeS (independent oracle); the emitter categories of EASA CS-ACNS Table 13
(vectors/adsb_emitter_categories.json); the GDL90 ICD Rev A for the output fields; docs/Decoder-Spec.md and the
public header core/sbdecode.h for what the decoder documents it extracts.

Drivers: the C decoder (sbd_decode_modes) and both bridges (Python reference and C core) end to end, read back
with the independent ICD reader. No expected value here comes from running or reading the product.
"""
import random
import unittest

import pyModeS as pms
from pyModeS.decoder import uncertainty as pms_uncertainty

import harness
from independent import adsb_builder as adsb

ICAO = 0xA4B5C6
ORIGIN = (33.5, -112.0)
SURFACE = (33.4300, -112.0100)
SURFACE_REF = (33.4, -112.0)


# ------------------------------------------------------------------ message construction (ME bit k = value bit 55 - k)
def put(value, first, last, field):
    """Place field in ME bits first..last (bit 0 is the most significant ME bit)."""
    width = last - first + 1
    assert 0 <= field < (1 << width)
    mask = ((1 << width) - 1) << (55 - last)
    return (value & ~mask) | field << (55 - last)


def me_bytes(value):
    return value.to_bytes(7, "big")


def message(value, icao=ICAO, df=17, ca=5):
    return adsb.df17(icao, me_bytes(value), ca=ca, df=df)


def velocity_me(sub, ew=0, ns=0, vr=0, west=0, south=0, down=0, bit13=None, bit24=None, vr_source=1):
    """Airborne velocity, TC 19 (DO-260B 2.2.3.2.6; 1090 Riddle, airborne velocity chapter). For subtypes 1-2
    bits 13/24 are the E-W and N-S signs; for 3-4 bit 13 is the heading status and bit 24 the airspeed type."""
    v = put(0, 0, 4, 19)
    v = put(v, 5, 7, sub)
    v = put(v, 13, 13, west if bit13 is None else bit13)
    v = put(v, 14, 23, ew)
    v = put(v, 24, 24, south if bit24 is None else bit24)
    v = put(v, 25, 34, ns)
    v = put(v, 35, 35, vr_source)
    v = put(v, 36, 36, down)
    return put(v, 37, 45, vr)


def opstatus_me(sub, version, nic_a, nacp, nic_c=0):
    """Operational status, TC 31 (DO-260B 2.2.3.2.7.2): version ME 40-42, NIC supplement-A 43, NACp 44-47;
    surface (subtype 1) NIC supplement-C at ME 19 (pyModeS nic_a_c reads the same bits)."""
    v = put(put(0, 0, 4, 31), 5, 7, sub)
    v = put(v, 40, 42, version)
    v = put(v, 43, 43, nic_a)
    v = put(v, 44, 47, nacp)
    if sub == 1:
        v = put(v, 19, 19, nic_c)
    return v


def airborne_pair(lat, lon, feet, tc=11, flag48=0, icao=ICAO, df=17, ca=5):
    """Even and odd airborne position messages; flag48 is ME bit 7 (single antenna / NIC supplement-B in DF17,
    IMF in fine TIS-B)."""
    out = []
    for odd in (0, 1):
        v = int.from_bytes(adsb.airborne_position_me(lat, lon, feet, odd, tc=tc), "big")
        v = put(v, 7, 7, flag48)
        out.append(message(v, icao=icao, df=df, ca=ca))
    return out


def surface_pair(tc, icao=ICAO):
    return [adsb.df17(icao, adsb.surface_position_me(*SURFACE, odd, 10.0, 45.0, tc=tc)) for odd in (0, 1)]


def decode_spec_altitude(raw):
    """docs/Decoder-Spec.md "Altitude (type codes 9-18)", written from the text: insert M = 0 after six bits,
    Q = 1 is 25 ft steps, Q = 0 is Gillham with the 500/100 ft Gray codes."""
    code = ((raw >> 6) << 7) | (raw & 0x3F)
    if code == 0:
        return None

    def bit(i):            # C1 A1 C2 A2 C4 A4 M B1 Q B2 D2 B4 D4, index 0 first
        return (code >> (12 - i)) & 1

    if bit(8):
        n = 0
        for i in (0, 1, 2, 3, 4, 5, 7, 9, 10, 11, 12):
            n = n << 1 | bit(i)
        return n * 25 - 1000

    def gray(bits):
        n = acc = 0
        for b in bits:
            acc ^= b
            n = n << 1 | acc
        return n

    n500 = gray([bit(i) for i in (10, 12, 1, 3, 5, 7, 9, 11)])
    n100 = gray([bit(i) for i in (0, 2, 4)])
    if n100 in (0, 5, 6):
        return None
    if n100 == 7:
        n100 = 5
    if n500 % 2:
        n100 = 6 - n100
    return n500 * 500 + n100 * 100 - 1300


def bridge_reports(name, msgs, address, ref=None):
    """Feed messages (0.1 s apart) to a fresh bridge and return the ICD-read reports for address."""
    b = harness.both_bridges(**({"ref": ref} if ref else {}))[name]
    for i, m in enumerate(msgs):
        b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0 + i * 0.1)
    return [r for r in harness.reports(b.tick(10.0 + len(msgs) * 0.1 + 0.2)) if r.address == address]


# ------------------------------------------------------------------ type codes 0-31
def what_the_type_code_defines(tc):
    """DO-260B ME type codes: 0 no position; 1-4 identification and category; 5-8 surface position; 9-18
    airborne position with barometric altitude; 19 airborne velocity; 20-22 airborne position with GNSS height;
    23 test; 24 surface system status; 25-27 reserved; 28 aircraft status; 29 target state and status;
    30 reserved; 31 operational status."""
    return {
        "callsign": 1 <= tc <= 4,
        "cpr": 5 <= tc <= 18 or 20 <= tc <= 22,
        "surface": 5 <= tc <= 8,
        "baro_altitude": 9 <= tc <= 18,
        "velocity": 5 <= tc <= 8 or tc == 19,
        "opstatus": tc == 31,
    }


class TestTypeCodeSweep(unittest.TestCase):
    """REQ-P4-1090-TC-FIELDS. Every type code 0-31 with fixed-seed random ME contents: the decoder extracts only
    the fields that type code defines (first and last code of each range and the first code outside it are all
    in the sweep: 0/1, 4/5, 8/9, 18/19, 19/20, 22/23, 30/31)."""

    def test_every_type_code_extracts_only_its_fields(self):
        rng = random.Random(260)
        bad = []
        for tc in range(32):
            allowed = what_the_type_code_defines(tc)
            for _ in range(40):
                v = put(rng.randrange(1 << 51), 0, 4, tc)
                if tc == 31:     # defined subtypes and versions only (reserved: TestOperationalStatus)
                    v = put(put(v, 5, 7, rng.choice((0, 1))), 40, 42, rng.randrange(3))
                if tc == 19:
                    v = put(v, 5, 7, rng.randrange(1, 5))
                m = message(v)
                r = harness.c_decode_modes(m)
                if r is None:
                    bad.append((tc, m.hex(), "DF17 with valid parity rejected (sbdecode.h: 1 for any DF17)"))
                    continue
                if (r.df, r.tc, r.icao) != (17, tc, ICAO):
                    bad.append((tc, m.hex(), "header", r.df, r.tc, hex(r.icao)))
                if bool(r.has_callsign) and not allowed["callsign"]:
                    bad.append((tc, m.hex(), "callsign from a non-identification code"))
                if r.emitter and not allowed["callsign"]:
                    bad.append((tc, m.hex(), "emitter category from a non-identification code", r.emitter))
                if bool(r.has_cpr) != allowed["cpr"]:
                    bad.append((tc, m.hex(), "has_cpr", r.has_cpr))
                if bool(r.surface) != allowed["surface"]:
                    bad.append((tc, m.hex(), "surface", r.surface))
                if r.has_alt and not allowed["baro_altitude"]:
                    bad.append((tc, m.hex(), "pressure altitude from a code without one", r.alt_ft))
                if (r.vel.has_spd or r.vel.has_trk or r.vel.has_vs) and not allowed["velocity"]:
                    bad.append((tc, m.hex(), "velocity from a code without one"))
                if r.has_opstatus and not allowed["opstatus"]:
                    bad.append((tc, m.hex(), "operational status from another code"))
                if allowed["callsign"] and not r.has_callsign:
                    bad.append((tc, m.hex(), "identification without a callsign"))
                if allowed["opstatus"] and not r.has_opstatus:
                    bad.append((tc, m.hex(), "operational status not extracted"))
        self.assertEqual(bad[:10], [], f"{len(bad)} problems")

    def test_identification_callsign_matches_pymodes_at_tc_1_and_4(self):
        """REQ-P4-1090-IDENT: the first and last identification codes carry the callsign (pyModeS)."""
        for tc in (1, 2, 3, 4):
            for cs in ("A", "N825V", "UAL1234", "12345678"):
                m = adsb.df17(ICAO, adsb.identification_me(tc, 1, cs))
                r = harness.c_decode_modes(m)
                want = pms.adsb.callsign(m.hex()).replace("_", "").replace(" ", "")
                self.assertEqual((r.has_callsign, r.callsign.decode()), (1, want), (tc, cs))


class TestAltitudeCodes(unittest.TestCase):
    """REQ-P4-1090-ALT: barometric altitude for TC 9-18 only, every one of the 4096 altitude codes, expected from
    docs/Decoder-Spec.md and pyModeS (which agree on every code: self-check)."""

    def test_spec_formula_and_pymodes_agree(self):
        for raw in range(4096):
            m = message(put(put(0, 0, 4, 11), 8, 19, raw)).hex()
            self.assertEqual(pms.adsb.altitude(m), decode_spec_altitude(raw), raw)

    def test_every_code_at_the_first_and_last_barometric_type_code(self):
        """Boundaries: code 0 (no altitude), Q = 1 with n = 0 (-1000 ft) and n = 2047 (50175 ft), Gillham codes
        with n100 = 0, 5, 6 (invalid) and 7 (read as 5), the highest Gillham altitude; TC 9 and TC 18."""
        bad = []
        for tc in (9, 13, 18):
            for raw in range(4096):
                r = harness.c_decode_modes(message(put(put(0, 0, 4, tc), 8, 19, raw)))
                want = decode_spec_altitude(raw)
                got = r.alt_ft if r.has_alt else None
                if got != want:
                    bad.append((tc, raw, want, got))
        self.assertEqual(bad[:10], [], f"{len(bad)} codes")

    def test_q_bit_extremes(self):
        top = (0x7F0 << 1) | 0x10 | 0x0F           # n = 2047 with Q = 1
        self.assertEqual(decode_spec_altitude(top), 50175)
        self.assertEqual(decode_spec_altitude(0x010), -1000)
        for raw, want in ((0x010, -1000), (top, 50175), (0, None)):
            r = harness.c_decode_modes(message(put(put(0, 0, 4, 9), 8, 19, raw)))
            self.assertEqual(r.alt_ft if r.has_alt else None, want, raw)

    def test_gnss_and_surface_codes_never_give_pressure_altitude(self):
        """Decoder-Spec: TC 20-22 carry GNSS height, which a traffic report has no field for; surface TC 5-8 has no
        altitude field. Both bridges: a TC 20-22 track is reported with altitude invalid (ICD 0xFFF)."""
        for tc in (5, 8, 20, 21, 22):
            for raw in (0x010, 0x0C8, 0xFFF):
                r = harness.c_decode_modes(message(put(put(0, 0, 4, tc), 8, 19, raw)))
                self.assertFalse(r.has_alt, (tc, raw))
        for name in ("python", "c"):
            for tc in (20, 21, 22):
                reps = bridge_reports(name, airborne_pair(*ORIGIN, 4500, tc=tc, icao=ICAO + tc), ICAO + tc)
                self.assertEqual(len(reps), 1, (name, tc))
                self.assertEqual(reps[0].alt_code, 0xFFF, (name, tc))


# ------------------------------------------------------------------ TC 19 airborne velocity
class TestAirborneVelocity(unittest.TestCase):
    """REQ-P4-1090-VEL: subtypes 1-4 against pyModeS at the code edges: velocity 0 (not available), 1 (0 kt),
    2 (1 kt), 1022 and 1023 (the top code); x4 for the supersonic subtypes 2 and 4; vertical rate 0 (none),
    1 (0 fpm), 2 (64 fpm), 510 and 511 (32640 fpm); every sign."""

    EDGES = (0, 1, 2, 1022, 1023)

    def test_ground_speed_subtypes(self):
        bad = []
        for sub in (1, 2):
            for ew in self.EDGES:
                for ns in self.EDGES:
                    for west, south in ((0, 0), (1, 1), (1, 0)):
                        h = message(velocity_me(sub, ew, ns, 5, west, south)).hex()
                        spd, trk, vr, kind = pms.adsb.velocity(h)
                        r = harness.c_decode_modes(bytes.fromhex(h)).vel
                        if kind != "GS" or r.gs_type != 1:
                            bad.append((sub, ew, ns, "type"))
                        if (spd is None) != (not r.has_spd) or (spd is not None and abs(r.spd - spd) > 0.5):
                            bad.append((sub, ew, ns, west, south, "speed", spd, r.has_spd, r.spd))
                        if (trk is None) != (not r.has_trk) or (
                                trk is not None and abs((r.trk - trk + 180) % 360 - 180) > 0.01):
                            bad.append((sub, ew, ns, west, south, "track", trk, r.has_trk, r.trk))
        self.assertEqual(bad[:10], [], f"{len(bad)} problems")

    def test_airspeed_subtypes_heading_and_airspeed_type(self):
        """Subtypes 3-4: heading only with the status bit set; IAS/TAS from ME bit 24 (sbdecode.h tas, which
        describes an airspeed, so it is checked only when the airspeed code is not 0, unavailable)."""
        bad = []
        for sub in (3, 4):
            for hdg_ok in (0, 1):
                for hdg in (0, 1, 512, 1023):
                    for asp in self.EDGES:
                        for tas in (0, 1):
                            h = message(velocity_me(sub, hdg, asp, 5, bit13=hdg_ok, bit24=tas)).hex()
                            spd, trk, vr, kind = pms.adsb.velocity(h)
                            r = harness.c_decode_modes(bytes.fromhex(h)).vel
                            if r.gs_type != 0 or kind != ("TAS" if tas else "IAS") or (asp and r.tas != tas):
                                bad.append((sub, hdg_ok, hdg, asp, tas, "type", r.gs_type, r.tas, kind))
                            if (spd is None) != (not r.has_spd) or (spd is not None and abs(r.spd - spd) > 1e-9):
                                bad.append((sub, asp, "airspeed", spd, r.has_spd, r.spd))
                            if (trk is None) != (not r.has_trk) or (trk is not None and abs(r.trk - trk) > 1e-9):
                                bad.append((sub, hdg_ok, hdg, "heading", trk, r.has_trk, r.trk))
        self.assertEqual(bad[:10], [], f"{len(bad)} problems")

    def test_vertical_rate_edges(self):
        bad = []
        for sub in (1, 2, 3, 4):
            for vr in (0, 1, 2, 510, 511):
                for down in (0, 1):
                    h = message(velocity_me(sub, 10, 20, vr, down=down, bit13=1)).hex()
                    want = pms.adsb.velocity(h)[2]
                    r = harness.c_decode_modes(bytes.fromhex(h)).vel
                    got = r.vs if r.has_vs else None
                    if got != want:
                        bad.append((sub, vr, down, want, got))
        self.assertEqual(bad, [])
        self.assertEqual(pms.adsb.velocity(message(velocity_me(1, 10, 20, 511)).hex())[2], 32640)

    def test_reserved_subtypes_give_no_velocity(self):
        """DO-260B 2.2.3.2.6 (1090 Riddle, airborne velocity): only subtypes 1-4 are defined; 0 and 5-7 are
        reserved and must not produce a speed, heading or vertical rate (C decoder API)."""
        bad = []
        for sub in (0, 5, 6, 7):
            r = harness.c_decode_modes(message(velocity_me(sub, 100, 200, 30, bit13=1)))
            if r is None:
                continue
            if r.has_vel and (r.vel.has_spd or r.vel.has_trk or r.vel.has_vs):
                bad.append((sub, r.vel.has_spd, r.vel.spd, r.vel.has_trk, r.vel.has_vs, r.vel.vs))
        self.assertEqual(bad, [])

    def test_reserved_subtypes_reach_no_report_end_to_end(self):
        """Same requirement through both bridges: a position pair, then a reserved-subtype velocity message; the
        report's horizontal velocity, vertical velocity and track stay unavailable (ICD 0xFFF, 0x800, type 0)."""
        # Found as a suspected defect by this check (pass 4) and fixed in both bridges. Was:
        # DO-260B TC 19 subtypes 0 and 5-7 are reserved; expected hvel 0xFFF, vvel 0x800, track
        # type 0. Observed in both bridges the airspeed-format reading (hvel = airspeed code - 1, vvel set, track
        # type 2 magnetic heading). sbd_decode_modes rejects them, but docs/Decoder-Spec.md describes the path the
        # bridges use (sbd_airborne_velocity, "Any other sub (airspeed)"): documentation and specification disagree.
        bad = []
        for name in ("python", "c"):
            for sub in (0, 5, 6, 7):
                icao = ICAO + 0x100 + sub
                msgs = airborne_pair(*ORIGIN, 4500, icao=icao) + [message(velocity_me(sub, 100, 200, 30, bit13=1),
                                                                          icao=icao)]
                r, = bridge_reports(name, msgs, icao)
                if (r.hvel_code, r.vvel_code, r.misc & 3) != (0xFFF, 0x800, 0):
                    bad.append((name, sub, hex(r.hvel_code), hex(r.vvel_code), r.misc & 3))
        self.assertEqual(bad, [])

    def test_ground_speed_end_to_end(self):
        """Subtype 1 through both bridges: ground speed (ICD 3.5.1.7) and true track (misc type 1, 3.5.1.9) at
        0 kt (code 1 on both axes), the top subsonic code (1022 kt north), and the four cardinal tracks."""
        cases = [(1, 1, 0, 0, 0, None), (1, 1023, 0, 0, 1022, 0), (1023, 1, 0, 0, 1022, 64),
                 (1, 101, 0, 1, 100, 128), (101, 1, 1, 0, 100, 192)]
        for name in ("python", "c"):
            for k, (ew, ns, west, south, kt, track_code) in enumerate(cases):
                icao = ICAO + 0x200 + k
                msgs = airborne_pair(*ORIGIN, 4500, icao=icao) + [message(velocity_me(1, ew, ns, 1, west, south),
                                                                          icao=icao)]
                r, = bridge_reports(name, msgs, icao)
                self.assertEqual(r.hvel_code, kt, (name, ew, ns))
                if track_code is not None:
                    self.assertEqual((r.misc & 3, r.track_code), (1, track_code), (name, ew, ns))


# ------------------------------------------------------------------ TC 31 operational status
class TestOperationalStatus(unittest.TestCase):
    """REQ-P4-1090-OPSTATUS: TC 31 subtypes 0 (airborne) and 1 (surface) carry the ADS-B version (0-2 defined),
    NIC supplement-A and NACp (version 1 and later); subtypes 2-7 are reserved."""

    def test_defined_subtypes_and_versions(self):
        bad = []
        for sub in (0, 1):
            for version in (0, 1, 2):
                for nic_a in (0, 1):
                    for nacp in (0, 1, 10, 11):
                        h = message(opstatus_me(sub, version, nic_a, nacp)).hex()
                        r = harness.c_decode_modes(bytes.fromhex(h))
                        want_v = pms.adsb.version(h)
                        if not r.has_opstatus or r.adsb_version != want_v:
                            bad.append((sub, version, "version", r.has_opstatus, r.adsb_version))
                            continue
                        if version >= 1:
                            want = (pms.adsb.nic_a_c(h)[0], pms.adsb.nac_p(h)[0])
                        else:
                            want = (0, 0)   # sbdecode.h: nic_sup_a and nacp from version 1 (reserved bits in v0)
                        if (r.nic_sup_a, r.nacp) != want:
                            bad.append((sub, version, nic_a, nacp, want, (r.nic_sup_a, r.nacp)))
        self.assertEqual(bad, [])

    def test_reserved_subtypes_are_not_operational_status(self):
        for sub in range(2, 8):
            r = harness.c_decode_modes(message(opstatus_me(sub, 2, 1, 9)))
            self.assertTrue(r is None or not r.has_opstatus, sub)

    def test_nacp_reaches_the_report_and_is_unknown_without_status(self):
        """GDL90 ICD 3.5.1.6 Table 10: NACp 0 is 'Unknown'. Without operational status nothing states the
        accuracy (0); after a version 1 or 2 status the report carries its NACp, at the edges 1 and 11."""
        for name in ("python", "c"):
            r, = bridge_reports(name, airborne_pair(*ORIGIN, 4500, icao=0xA00300), 0xA00300)
            self.assertEqual(r.nacp, 0, name)
            for k, (version, nacp) in enumerate(((1, 1), (1, 11), (2, 1), (2, 11), (2, 9))):
                icao = 0xA00310 + k
                status = message(opstatus_me(0, version, 0, nacp), icao=icao)
                r, = bridge_reports(name, [status] + airborne_pair(*ORIGIN, 4500, icao=icao) + [status], icao)
                self.assertEqual(r.nacp, nacp, (name, version, nacp))


# ------------------------------------------------------------------ NIC from type code and supplements
NIC_BY_TC = {5: 11, 6: 10, 9: 11, 10: 10, 12: 7, 13: 6, 14: 5, 15: 4, 17: 1, 18: 0, 20: 11, 21: 10, 22: 0}
NIC_V1 = {11: {0: 8, 1: 9}, 16: {0: 2, 1: 3}}                                 # NIC supplement (opstatus bit 43)
NIC_V2_AIR = {11: {(0, 0): 8, (1, 1): 9}, 16: {(0, 0): 2, (1, 1): 3}}         # (supplement-A, supplement-B)
NIC_V2_SURFACE = {7: {0: 8, 1: 9}, 8: {0: 0, 1: 6}}                           # supplement-A, with supplement-C 0


class TestNicFromTypeCode(unittest.TestCase):
    """REQ-P4-1090-NIC: the report's NIC (GDL90 ICD 3.5.1.6) is the DO-260B NIC of the position message: from the
    type code alone where every supplement gives the same value, otherwise from the type code with the version
    and supplements of the operational status (DO-260A/B tables as reproduced in the 1090 Riddle, uncertainty
    chapter; the tables above are cross-checked against pyModeS)."""

    def test_tables_agree_with_pymodes(self):
        for tc, nic in NIC_BY_TC.items():
            self.assertEqual(pms_uncertainty.TC_NICv1_lookup[tc], nic, tc)
            self.assertEqual(pms_uncertainty.TC_NICv2_lookup[tc], nic, tc)
        for tc, by in NIC_V1.items():
            self.assertEqual(pms_uncertainty.TC_NICv1_lookup[tc], by)
        for tc, by in NIC_V2_AIR.items():
            self.assertEqual({k: pms_uncertainty.TC_NICv2_lookup[tc][k[0] * 2 + k[1]] for k in by}, by)
        for tc, by in NIC_V2_SURFACE.items():
            self.assertEqual({a: pms_uncertainty.TC_NICv2_lookup[tc][a * 2] for a in by}, by)

    def positions(self, tc, icao, flag48=0):
        return surface_pair(tc, icao) if tc <= 8 else airborne_pair(*ORIGIN, 4500, tc=tc, flag48=flag48, icao=icao)

    def check(self, name, tc, icao, msgs, want):
        reps = bridge_reports(name, msgs, icao, ref=SURFACE_REF if tc <= 8 else None)
        if want == 0 and not reps:
            return None      # NIC 0: a report is not required, only a correct NIC if one is sent
        if len(reps) != 1 or reps[0].nic != want:
            return (name, tc, want, [r.nic for r in reps])
        return None

    def test_type_code_alone(self):
        """No operational status: the codes whose NIC does not depend on a supplement (first and last of each
        range: 5, 6, 9, 10, 12-15, 17, 18, 20-22)."""
        bad = []
        for name in ("python", "c"):
            for tc, want in NIC_BY_TC.items():
                icao = 0xB00000 + tc
                bad.append(self.check(name, tc, icao, self.positions(tc, icao), want))
        self.assertEqual([b for b in bad if b], [])

    def test_version_1_supplement(self):
        bad = []
        for name in ("python", "c"):
            for tc, by in NIC_V1.items():
                for sup, want in by.items():
                    icao = 0xB10000 + tc * 4 + sup
                    status = message(opstatus_me(0, 1, sup, 9), icao=icao)
                    msgs = [status] + self.positions(tc, icao) + [status] + self.positions(tc, icao)
                    bad.append(self.check(name, tc, icao, msgs, want))
            for tc in (9, 13, 17):      # supplement-independent codes stay put whatever the supplement
                for sup in (0, 1):
                    icao = 0xB18000 + tc * 4 + sup
                    status = message(opstatus_me(0, 1, sup, 9), icao=icao)
                    msgs = [status] + self.positions(tc, icao) + [status] + self.positions(tc, icao)
                    bad.append(self.check(name, tc, icao, msgs, NIC_BY_TC[tc]))
        self.assertEqual([b for b in bad if b], [])

    def test_version_2_supplements_a_and_b(self):
        bad = []
        for name in ("python", "c"):
            for tc, by in NIC_V2_AIR.items():
                for (sup_a, sup_b), want in by.items():
                    icao = 0xB20000 + tc * 4 + sup_a * 2 + sup_b
                    status = message(opstatus_me(0, 2, sup_a, 9), icao=icao)
                    pos = self.positions(tc, icao, flag48=sup_b)
                    bad.append(self.check(name, tc, icao, [status] + pos + [status] + pos, want))
        self.assertEqual([b for b in bad if b], [])

    def test_version_2_surface_supplement_a(self):
        """Surface operational status (TC 31 subtype 1, version 2) with NIC supplements A and C, then surface
        positions. Changed after the closure phase (open item O5, resolved by ICAO Doc 9871, 2nd edition with
        Amendment 1, Table C-28): this was an expected failure (supplement-A not applied on the surface); it now also
        checks supplement-C, which the table needs for TC 8: A1 C1 is NIC 7, A1 C0 and A0 C1 are NIC 6, A0 C0 NIC 0;
        TC 7 A1 C0 is NIC 9. The version 1 table (Doc 9871 B.2.3.10.6) gives TC 7 with its supplement NIC 9."""
        surface_v2 = {7: {(0, 0): 8, (1, 0): 9}, 8: {(0, 0): 0, (1, 0): 6, (0, 1): 6, (1, 1): 7}}
        bad = []
        for name in ("python", "c"):
            for tc, by in surface_v2.items():
                for (sup_a, sup_c), want in by.items():
                    icao = 0xB30000 + tc * 4 + sup_a * 2 + sup_c
                    status = message(opstatus_me(1, 2, sup_a, 9, nic_c=sup_c), icao=icao)
                    pos = self.positions(tc, icao)
                    bad.append(self.check(name, tc, icao, [status] + pos + [status] + pos, want))
            for sup, want in ((0, 8), (1, 9)):
                icao = 0xB38000 + sup
                status = message(opstatus_me(1, 1, sup, 9), icao=icao)
                pos = self.positions(7, icao)
                bad.append(self.check(name, 7, icao, [status] + pos + [status] + pos, want))
        self.assertEqual([b for b in bad if b], [])

    def test_supplement_c_source_and_unknown_versions(self):
        """Added after the closure phase (O5). ICAO Doc 9871 Table C-24: supplement-C is ME bit 20 of the surface
        (subtype 1) operational status of version 2; bit 20 of an airborne status (its capability class) and
        bit 21 of a surface status are not it, so TC 8 with supplement-A 1 stays NIC 6. Versions 3 to 7 are
        reserved (Table C-27): they keep the lower NIC (TC 7 and TC 11 with every supplement set: NIC 8)."""
        cases = [(put(opstatus_me(0, 2, 1, 9), 19, 19, 1), 8, 6), (put(opstatus_me(1, 2, 1, 9), 20, 20, 1), 8, 6),
                 (opstatus_me(1, 3, 1, 9, nic_c=0), 7, 8), (opstatus_me(0, 3, 1, 9), 11, 8)]
        # supplement-B is ME bit 8 only: ME bit 7 (surveillance status) set and bit 8 clear stays NIC 8
        bad = []
        for name in ("python", "c"):
            icao = 0xB40100
            status = message(opstatus_me(0, 2, 1, 9), icao=icao)
            pos = [message(put(int.from_bytes(adsb.airborne_position_me(*ORIGIN, 4500, odd, tc=11), "big"), 6, 6, 1),
                           icao=icao) for odd in (0, 1)]
            bad.append(self.check(name, 11, icao, [status] + pos + [status] + pos, 8))
        for name in ("python", "c"):
            for k, (status_me, tc, want) in enumerate(cases):
                icao = 0xB40000 + k
                status = message(status_me, icao=icao)
                pos = self.positions(tc, icao, flag48=1)
                bad.append(self.check(name, tc, icao, [status] + pos + [status] + pos, want))
        self.assertEqual([b for b in bad if b], [])

    def test_adsr_status_and_supplement_b(self):
        """Added after the closure phase (O4). DF18 CF 6 with IMF 1 (ME bit 56 of the operational status, Doc 9871
        C.4.4.7): the status belongs to the anonymous ADS-R target, whose report carries its NACp 9. ME bit 8 of an
        ADS-R position is the IMF, not NIC supplement-B (C.4.4.1), so TC 11 with supplement-A stays NIC 8 (ADS-R
        sends supplement-B in ME bit 20 of its operational status, clear here). Control: DF18 CF 1 reads
        ME bit 8 as supplement-B (NIC 9). With IMF 0 the status belongs to the ICAO-addressed ADS-R target, for two
        NACp values (so the parity bits after ME bit 56 differ). An ADS-R identification has no IMF (C.4.4.3): a call
        sign whose last character ends in a 1 bit (ME bit 56) still names the ICAO-addressed target."""
        for name in ("python", "c"):
            for nacp in (9, 10):
                icao = 0xB50200 + nacp
                status = message(opstatus_me(0, 2, 0, nacp), icao=icao, df=18, ca=6)
                ident = adsb.df17(icao, adsb.identification_me(4, 0, "ADSRTSTA"), ca=6, df=18)
                pos = airborne_pair(*ORIGIN, 4500, tc=11, icao=icao, df=18, ca=6)
                b = harness.both_bridges()[name]
                for i, m in enumerate([status, ident] + pos):
                    b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0 + i * 0.1)
                reps = [r for r in harness.reports(b.tick(11.0)) if r.address == icao]
                self.assertEqual([(r.address_type, r.nacp, r.callsign.strip()) for r in reps], [(0, nacp, "ADSRTSTA")],
                                 (name, nacp))
            for ca, icao, status_me, want in ((6, 0xB50001, put(opstatus_me(0, 2, 1, 9), 55, 55, 1), (1, 9, 8)),
                                              (1, 0xB50101, opstatus_me(0, 2, 1, 9), (1, 9, 9))):
                status = message(status_me, icao=icao, df=18, ca=ca)
                pos = airborne_pair(*ORIGIN, 4500, tc=11, flag48=1, icao=icao, df=18, ca=ca)
                reps = bridge_reports(name, [status] + pos + [status] + pos, icao)
                self.assertEqual([(r.address_type, r.nacp, r.nic) for r in reps], [want], (name, ca))

    def test_adsr_supplement_b_from_operational_status(self):
        """Added in the follow-up round (ADS-R supplement-B). Doc 9871 C.4.4.7: the ADS-R operational status is
        the ADS-B one except that ME bit 56 is the IMF and bit 20 of the capability class conveys NIC
        supplement-B; Table C-23 marks airborne ME bit 20 "reserved for ADS-R". Version 2 TC 11 needs
        supplement-A and supplement-B for NIC 9 (Table C-28 as above), TC 16 for NIC 3. So an ADS-R target (DF18
        CF 6) whose airborne status sets ME bits 44 and 20 is NIC 9 (TC 11) or 3 (TC 16); with ME bit 20 clear, or
        supplement-A clear, it keeps 8 or 2. ADS-B (DF17) has its supplement-B in ME bit 8 of the position, so its
        status's ME bit 20 changes nothing (TC 11, position ME bit 8 clear: NIC 8)."""
        cases = [(18, 6, 11, 1, 1, 9), (18, 6, 16, 1, 1, 3), (18, 6, 11, 1, 0, 8), (18, 6, 11, 0, 1, 8),
                 (17, 5, 11, 1, 1, 8)]
        # the subtype is ME bits 6-8 (Table C-23) only: the capability class that follows it (ME bits 9-24) may
        # have any bits set; every one but bit 20 (the case's own) is set, so only bit 20 can be supplement-B
        cc_set = lambda v: put(put(v, 8, 18, 0x7FF), 20, 23, 0xF)
        bad = []
        for name in ("python", "c"):
            for k, (df, ca, tc, sup_a, bit20, want) in enumerate(cases):
                for cc in (False, True):
                    icao = 0xB50400 + 2 * k + cc
                    v = put(opstatus_me(0, 2, sup_a, 9), 19, 19, bit20)
                    status = message(cc_set(v) if cc else v, icao=icao, df=df, ca=ca)
                    pos = airborne_pair(*ORIGIN, 4500, tc=tc, flag48=0, icao=icao, df=df, ca=ca)
                    reps = bridge_reports(name, [status] + pos + [status] + pos, icao)
                    if [r.nic for r in reps] != [want]:
                        bad.append((name, df, tc, sup_a, bit20, cc, want, [r.nic for r in reps]))
        self.assertEqual(bad, [])

    def test_supplement_b_only_where_carried(self):
        """Added in the follow-up round. Version 2, supplement-A set, TC 11 airborne positions (NIC 9 needs
        supplement-B, Table C-28). (a) An ADS-R surface status (subtype 1) with ME bit 20 set: on the surface that
        bit is supplement-C (Table C-24), so the airborne NIC stays 8. (b) Fine TIS-B: ME bit 8 of a TIS-B
        position is the IMF (C.3.4), never supplement-B: a TIS-B target (address type 3: a CF 5 status with IMF 0,
        positions in CF 2 with IMF 1) stays NIC 8."""
        cases = [("adsr surface status", message(put(opstatus_me(1, 2, 1, 9), 19, 19, 1), icao=0xB50410, df=18, ca=6),
                  airborne_pair(*ORIGIN, 4500, icao=0xB50410, df=18, ca=6), 0xB50410),
                 ("tisb imf", message(opstatus_me(0, 2, 1, 9), icao=0xB50411, df=18, ca=5),
                  airborne_pair(*ORIGIN, 4500, flag48=1, icao=0xB50411, df=18, ca=2), 0xB50411)]
        bad = []
        for name in ("python", "c"):
            for label, status, pos, icao in cases:
                nics = [r.nic for r in bridge_reports(name, [status] + pos + [status] + pos, icao)]
                if nics != [8]:
                    bad.append((name, label, nics))
        self.assertEqual(bad, [])


# ------------------------------------------------------------------ downlink format, CA, CF, address type
class TestDownlinkFormatAndAddressType(unittest.TestCase):
    """REQ-P4-1090-DF-CF: DF17 is ADS-B with an ICAO address whatever its capability (CA); DF18 control field
    (DO-260B 2.2.3.1, 1090 Riddle 'ADS-B' chapter): CF 0 ADS-B with ICAO address, CF 1 ADS-B with other
    (non-ICAO) address, CF 2 fine TIS-B (ME bit 7 IMF: 0 ICAO, 1 other), CF 3 coarse TIS-B (a different ME
    layout), CF 4 TIS-B/ADS-R management, CF 5 fine TIS-B with an anonymous address, CF 6 ADS-R, CF 7 reserved.
    GDL90 address type (ICD 3.5.1.2): 0 ADS-B ICAO, 1 ADS-B self-assigned, 2 TIS-B ICAO, 3 TIS-B track file ID;
    sbdecode.h uses the same numbers."""

    def reported_type(self, name, icao, msgs):
        reps = bridge_reports(name, msgs, icao)
        return reps[0].address_type if reps else None

    def test_df17_every_defined_capability_is_adsb_icao(self):
        for ca in (0, 4, 5, 6, 7):
            icao = 0xC10000 + ca
            msgs = airborne_pair(*ORIGIN, 4500, icao=icao, ca=ca)
            self.assertEqual(harness.c_decode_modes(msgs[0]).addr_type, 0, ca)
            for name in ("python", "c"):
                self.assertEqual(self.reported_type(name, icao, msgs), 0, (name, ca))

    def test_df18_adsb_control_fields(self):
        for cf, want in ((0, 0), (1, 1)):
            icao = 0xC20000 + cf
            msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=cf)
            r = harness.c_decode_modes(msgs[0])
            self.assertEqual((r.df, r.addr_type), (18, want), cf)
            for name in ("python", "c"):
                self.assertEqual(self.reported_type(name, icao, msgs), want, (name, cf))

    def test_df18_fine_tisb_icao_address(self):
        icao = 0xC30000
        msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=2, flag48=0)
        r = harness.c_decode_modes(msgs[0])
        self.assertTrue(r is not None and r.addr_type == 2, r and r.addr_type)
        for name in ("python", "c"):
            self.assertEqual(self.reported_type(name, icao, msgs), 2, name)

    def test_df18_fine_tisb_imf(self):
        """IMF = 1 in a fine TIS-B airborne position: the AA field is not an ICAO address (TIS-B track file).
        Changed after the closure phase (open item O4, resolved by ICAO Doc 9871, 2nd edition with Amendment 1,
        Table C-37 and C.3.4.1.1: CF 2 with IMF 1 is a 12-bit Mode A code and a 12-bit track file number; GDL90 ICD
        3.5.1.2 address type 3). This was an expected failure; it now also covers ADS-R (CF 6: IMF 1 is an anonymous
        or ground vehicle address, address type 1, C.4.4.1)."""
        for imf, want in ((0, 0), (1, 1)):
            icao = 0xC36000 + imf
            msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=6, flag48=imf)
            self.assertEqual(harness.c_decode_modes(msgs[0]).addr_type, want, ("ADS-R", imf))
            for name in ("python", "c"):
                self.assertEqual(self.reported_type(name, icao, msgs), want, (name, "ADS-R", imf))
        for imf, want in ((0, 2), (1, 3)):
            icao = 0xC30000 + imf
            msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=2, flag48=imf)
            r = harness.c_decode_modes(msgs[0])
            self.assertTrue(r is not None and r.addr_type == want, (imf, r and r.addr_type))
            for name in ("python", "c"):
                self.assertEqual(self.reported_type(name, icao, msgs), want, (name, imf))

    def test_df18_tisb_imf_in_surface_and_velocity(self):
        """Added after the closure phase (O4). Doc 9871: the IMF of a fine TIS-B surface position is ME bit 21
        (C.3.4.2.1.2), TC 8 included, and of a velocity ME bit 9 (C.3.4.4.2). A track-file target (IMF 1) gets the
        velocity sent with IMF 1, and its surface positions are reported as address type 3."""
        for tc in (7, 8):
            for imf, want in ((0, 2), (1, 3)):
                icao = 0xC37000 + tc * 2 + imf
                msgs = [message(put(int.from_bytes(adsb.surface_position_me(*SURFACE, odd, 10.0, 45.0, tc=tc), "big"),
                                    20, 20, imf), icao=icao, df=18, ca=2) for odd in (0, 1)]
                self.assertEqual(harness.c_decode_modes(msgs[0]).addr_type, want, (tc, imf))
                for name in ("python", "c"):
                    reps = bridge_reports(name, msgs, icao, ref=SURFACE_REF)
                    self.assertEqual([r.address_type for r in reps], [want], (name, tc, imf))
        icao = 0xC37101
        msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=2, flag48=1)
        msgs.append(message(put(velocity_me(1, ew=1, ns=201), 8, 8, 1), icao=icao, df=18, ca=2))
        for name in ("python", "c"):
            reps = bridge_reports(name, msgs, icao)
            self.assertEqual([(r.address_type, r.hvel_code) for r in reps], [(3, 200)], name)

    def test_df18_anonymous_tisb_is_never_adsb_or_icao(self):
        """CF 5 relays traffic under an anonymous address: if reported at all, as TIS-B other (3)."""
        icao = 0xC40005
        msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=5)
        r = harness.c_decode_modes(msgs[0])
        self.assertTrue(r is None or r.addr_type == 3, r and r.addr_type)
        for name in ("python", "c"):
            self.assertIn(self.reported_type(name, icao, msgs), (None, 3), name)

    def test_df18_coarse_management_and_reserved_are_not_read_as_fine_positions(self):
        """CF 3 (coarse TIS-B), CF 4 (management) and CF 7 (reserved) do not use the DF17 layout: a pair built in
        the fine layout must not become a report at the fine-decoded position (nor any position from the
        decoder's CPR fields)."""
        for cf in (3, 4, 7):
            icao = 0xC50000 + cf
            msgs = airborne_pair(*ORIGIN, 4500, icao=icao, df=18, ca=cf)
            r = harness.c_decode_modes(msgs[0])
            self.assertTrue(r is None or not (r.has_cpr or r.has_alt), (cf, r and (r.has_cpr, r.has_alt)))
            for name in ("python", "c"):
                reps = bridge_reports(name, msgs, icao)
                self.assertFalse([x for x in reps if abs(x.lat - ORIGIN[0]) < 0.01 and abs(x.lon - ORIGIN[1]) < 0.01],
                                 (name, cf))

    def test_other_downlink_formats_are_rejected(self):
        """sbdecode.h: 0 for other formats, with or without matching parity (DF 0, 4, 5, 11, 16, 19, 20, 21, 24)."""
        me = adsb.airborne_position_me(*ORIGIN, 4500, 0)
        for df in (0, 4, 5, 11, 16, 19, 20, 21, 24):
            m = adsb.df17(ICAO, me, ca=5, df=df & 0x1F)
            self.assertIsNone(harness.c_decode_modes(m), df)

    def test_any_single_bit_error_is_rejected(self):
        """Decoder-Spec 'Parity': a DF17/18 message whose CRC-24 remainder is not 0 is dropped. All 112 single-bit
        errors of one valid message (pyModeS agrees each fails parity), by the C decoder and both bridges."""
        good = airborne_pair(*ORIGIN, 4500, icao=0xC60000)
        self.assertIsNotNone(harness.c_decode_modes(good[0]))
        for bit in range(112):
            bad = bytearray(good[0])
            bad[bit // 8] ^= 0x80 >> (bit % 8)
            self.assertNotEqual(pms.crc(bytes(bad).hex()), 0, bit)
            self.assertIsNone(harness.c_decode_modes(bytes(bad)), bit)
        for name in ("python", "c"):
            corrupt = []
            for bit in range(112):
                pair = [bytearray(m) for m in good]
                for m in pair:
                    m[bit // 8] ^= 0x80 >> (bit % 8)
                corrupt += [bytes(m) for m in pair]
            b = harness.both_bridges()[name]
            for i, m in enumerate(corrupt):
                b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0 + i * 0.001)
            self.assertEqual(harness.reports(b.tick(11.0)), [], name)


if __name__ == "__main__":
    unittest.main()
