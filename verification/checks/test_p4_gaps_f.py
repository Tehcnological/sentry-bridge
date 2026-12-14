"""Pass-4 gap checks, sbcore part 2 (author F): ownship and traffic input, stream handling, status line, helpers,
feeds, ownship-ghost hint and callouts. Input: gaps/requirement-gaps-sbcore-2.md. Flight log, export and JSON
helpers: test_p4_gaps_f_export.py.

Every check names its evidence class in its docstring:
- independent: a specification, an external format or an oracle (GDL 90 ICD, RFC 8259, SBS-1);
- documented requirement: core/sbcore.h, docs/*.md or verification/SPECIFICATION-DECISIONS.md;
- proposed requirement: the gap list records current design and asks the owner to ratify it.
Expected values come from those statements, never from a run. Both bridges are driven where both expose the
behaviour; the C bridge's state is read with the sb_bridge and sb_target layouts of core/sbcore.h (checked against
sb_bridge_size), the Python bridge's through its public attributes.
"""
import ctypes
import json
import math
import re
import unittest

import harness
import p4c_common as C
import sbcore_ffi
import test_features as tf
import test_p4_callouts as tc
import test_p4_ownship as tow
from test_p4_table import Target
from independent import adsb_builder as adsb
from independent import gdl90_reader as icd
from independent import p4c_formats as F
from independent.uat_builder import signed11

SENTRY_IP = sbcore_ffi.ip(harness.SENTRY)
X = 0xADF00E


# ------------------------------------------------------------------ drivers
class BridgeState(ctypes.Structure):
    """sb_bridge as declared in core/sbcore.h (SB_MAX_TARGETS 1024).
    Changed after the closure phase: the header moved the target table to the end of the structure (so
    AddressSanitizer sees a read one past it); this mirror follows the header, nothing it checks changed."""
    _fields_ = [("cfg", sbcore_ffi.Config), ("stats", sbcore_ffi.Stats),
                ("has_own", ctypes.c_int), ("own_lat", ctypes.c_double), ("own_lon", ctypes.c_double),
                ("own_t", ctypes.c_double), ("own_nic", ctypes.c_int), ("own_nacp", ctypes.c_int),
                ("has_own_alt", ctypes.c_int), ("own_alt", ctypes.c_int32), ("has_own_trk", ctypes.c_int),
                ("own_trk", ctypes.c_double), ("gps_valid", ctypes.c_int), ("heartbeats", ctypes.c_uint32),
                ("mode", ctypes.c_int), ("has_last_rx", ctypes.c_int), ("last_rx", ctypes.c_double),
                ("fresh", ctypes.c_int), ("stream_starts", ctypes.c_uint32), ("encrypted_after_gap", ctypes.c_int),
                ("enable_tries", ctypes.c_int), ("enable_last", ctypes.c_double), ("ref_at_lat", ctypes.c_double),
                ("ref_at_lon", ctypes.c_double), ("ref_gen", ctypes.c_uint32), ("refuse_until", ctypes.c_double),
                ("range_nm", (ctypes.c_double * 36) * 2), ("targets", Target * 1024)]


class TestHeaderMirror(unittest.TestCase):
    def test_bridge_state_size(self):
        """Added after the closure phase (independent review): the ctypes mirror of sb_bridge above has the size of
        the header's structure, so a layout change in core/sbcore.h cannot go unnoticed here."""
        self.assertEqual(ctypes.sizeof(BridgeState), harness.lib().sb_bridge_size())


def cstate(b):
    return BridgeState.from_address(ctypes.addressof(b.buf))


def make(name, **kw):
    """(bridge, log lines) for either implementation."""
    if name == "python":
        import bridge
        logs = []
        return bridge.Bridge(sentry_ip=harness.SENTRY, log=logs.append, **kw), logs
    b = harness.c_bridge(**kw)
    return b, b.logs


def state(name, b, field):
    """A bridge state field: C through the header layout, Python through its public attribute of the same name."""
    return getattr(cstate(b), field) if name == "c" else getattr(b, field)


def stats(b):
    return b.stats


def frames(s, msg_id):
    """stats.frames[msg_id]: a C array, or a mapping in the Python bridge."""
    return s.frames.get(msg_id, 0) if hasattr(s.frames, "get") else s.frames[msg_id]


def frame(msg):
    return icd.stuff(bytes(msg))


def heartbeat(s1=0x81, s2=0x00, length=7):
    """GDL 90 ICD 3.1 Heartbeat (Message ID 0, 7 bytes): status byte 1 bit 7 GPS Position Valid, bit 0 UAT
    initialized; status byte 2; time stamp; message counts. length cuts or keeps the message (ID included)."""
    return frame(bytes([0x00, s1, s2, 0x00, 0x00, 0x00, 0x00])[:length])


def own_message(**kw):
    """The unframed 28-byte Ownship Report built by p4c_formats.ownship_report."""
    return icd.messages(F.ownship_report(*C.OWN, **kw))[0]


def encrypted():
    """docs/Sentry-Protocol.md: in ForeFlight mode the stream holds only 0x25 and the encrypted 0x26."""
    return frame(bytes([0x26]) + bytes(range(1, 41)))


def c_slots(b):
    out = []
    for i in range(1024):
        e = Target.from_address(b.lib.sb_target_at(b.buf, i))
        if e.used:
            out.append(e)
    return out


def tracked(name, b, address):
    if name == "python":
        return any(t.icao == address for t in b.targets.values())
    return any(e.icao == address for e in c_slots(b))


def reports(frames, address=None):
    return [r for r in harness.reports(frames) if r.message_id == 20 and (address is None or r.address == address)]


def uat(address, lat=C.OWN[0], lon=C.OWN[1], **kw):
    return C.uat(address, lat, lon, **kw)


# ------------------------------------------------------------------ ownship and traffic input
class TestOwnshipIcaoZero(unittest.TestCase):
    """OWNSHIP-ICAO-ZERO. core/sbcore.h ownship_icao "-1 = none": 000000 is a configured address like any other.
    docs/Command-Line.md --ownship-icao HEX; sbcore.h callouts paragraph; SPECIFICATION-DECISIONS 2 and 6."""

    KINDS = ("df17", "df18cf0", "df18cf2", "uatq0", "uatq2")      # GDL90 address types 0 and 2 (ICD 3.5.1.2)

    def test_traffic_from_000000_is_hidden(self):
        """Evidence: documented requirement. Ownship ICAO 000000 hides traffic from 000000 (1090ES address types 0
        and 2, UAT qualifiers 0 and 2); with none (-1) or 000001 configured the same traffic is shown."""
        bad = []
        for kind in self.KINDS:
            for impl in C.NAMES:
                got = (tow.shown(impl, kind, 0, 0), tow.shown(impl, kind, 0, None), tow.shown(impl, kind, 0, 1),
                       tow.shown(impl, kind, 1, 0))
                if got != (False, True, True, True):
                    bad.append((impl, kind, got))
        self.assertEqual(bad, [], "(impl, kind, (own 0 addr 0, own none addr 0, own 1 addr 0, own 0 addr 1))")

    def test_no_ghost_hint(self):
        """Evidence: documented requirement. The ownship-ghost hint is only given without an Ownship ICAO; 000000
        is one (control: none configured gives the hint)."""
        for impl in C.NAMES:
            self.assertEqual(len(tow.hints(impl, own_icao=0)), 0, impl)
            self.assertEqual(len(tow.hints(impl, own_icao=None)), 1, impl)

    def test_callout_own_transponder_rule_not_applied(self):
        """Evidence: documented requirement. sbcore.h: only "without an Ownship ICAO" is a target within 0.2 NM and
        300 ft skipped; with 000000 configured such a target is called (control: none configured, skipped)."""
        for name in C.NAMES:
            self.assertTrue(tc.say(name, 0.10, 5000, b=C.new(name, ownship_icao=0)), name)
            self.assertEqual(tc.say(name, 0.10, 5000, b=C.new(name)), "", name)


class TestUatAdmission(unittest.TestCase):
    """UAT-ADMISSION (proposed; SPECIFICATION-DECISIONS 5 UAT-ZERO-POSITION-WITH-NIC: zero codes are no position)."""

    def run_one(self, name, dgs):
        b, _ = make(name)
        before = stats(b).uat_skipped
        C.feed(b, dgs, 10.0)
        return b, stats(b).uat_skipped - before

    def test_each_qualifier(self):
        """Evidence: proposed requirement. Qualifiers 0-4 and 6 with a position are tracked and reported, not
        skipped; 5 and 7 create no target and count once in uat_skipped."""
        for q in range(8):
            want = q not in (5, 7)
            for name in C.NAMES:
                b, skipped = self.run_one(name, [uat(0xA90000 + q, qualifier=q)])
                case = (name, q)
                self.assertEqual(tracked(name, b, 0xA90000 + q), want, case)
                self.assertEqual(bool(reports(b.tick(11.0), 0xA90000 + q)), want, case)
                self.assertEqual(skipped, 0 if want else 1, case)

    def test_position_codes(self):
        """Evidence: proposed requirement. Latitude and longitude codes both zero: no target, uat_skipped + 1, never a
        target at 0,0; latitude code 0 with a longitude (equator) and longitude code 0 with a latitude (prime
        meridian) are positions."""
        for codes, want in (((0, 0), None), ((0, F.deg_code(-112.0)), (0.0, -112.0)),
                            ((F.deg_code(33.5), 0), (33.5, 0.0))):
            for name in C.NAMES:
                b, skipped = self.run_one(name, [C.uat(0xA90010, codes=codes)])
                rs = reports(b.tick(11.0), 0xA90010)
                case = (name, codes)
                self.assertEqual(tracked(name, b, 0xA90010), want is not None, case)
                self.assertEqual(skipped, 0 if want else 1, case)
                if want is None:
                    self.assertEqual(rs, [], case)
                else:
                    self.assertEqual(len(rs), 1, case)
                    self.assertAlmostEqual(rs[0].lat, want[0], delta=1e-4, msg=case)
                    self.assertAlmostEqual(rs[0].lon, want[1], delta=1e-4, msg=case)

    def test_no_update_of_an_existing_target(self):
        """Evidence: proposed requirement. A message without a position or with qualifier 5 or 7 from a tracked
        address updates nothing: the call sign stays (its own call sign differs)."""
        for second in ([C.uat(0xA90020, codes=(0, 0), callsign="NEW1")],
                       [uat(0xA90020, qualifier=5, callsign="NEW1")], [uat(0xA90020, qualifier=7, callsign="NEW1")]):
            for name in C.NAMES:
                b, _ = make(name)
                C.feed(b, [uat(0xA90020, callsign="OLD1")], 10.0)
                C.feed(b, second, 10.5)
                rs = reports(b.tick(11.0), 0xA90020)
                self.assertEqual([r.callsign for r in rs], ["OLD1"], name)


class TestUatIdentification(unittest.TestCase):
    """UAT-IDENTIFICATION (proposed)."""

    def test_one_character_and_blank(self):
        """Evidence: proposed requirement. A flight ID of one character sets the call sign; a later all-blank
        flight ID keeps it. Observed in the Traffic Report call sign (ICD 3.5.1.11)."""
        for name in C.NAMES:
            b, _ = make(name)
            C.feed(b, [uat(0xA91001, callsign="N")], 10.0)
            self.assertEqual([r.callsign for r in reports(b.tick(10.5), 0xA91001)], ["N"], name)
            C.feed(b, [uat(0xA91001, callsign="")], 11.0)
            self.assertEqual([r.callsign for r in reports(b.tick(11.5), 0xA91001)], ["N"], name)


class TestTypeCodeZero(unittest.TestCase):
    """TC0-NO-EFFECT (proposed; DO-260B type code 0 carries no identification, not in hand)."""

    def test_type_code_0_versus_1(self):
        """Evidence: proposed requirement. After an identification (TC 4, CA 1, "N123AB"), a DF17 TC 0 message
        whose ME bits look like an identification ("ZZZZ9999", CA 7) changes neither call sign nor emitter
        category; the same bits with TC 1 (an identification) change the call sign."""
        for name in C.NAMES:
            b, _ = make(name)
            C.feed(b, [C.ident(0xA92001, F.chars("N123AB  "))] + C.pair(0xA92001, *C.OWN), 10.0)
            r0, = reports(b.tick(11.0), 0xA92001)
            self.assertEqual(r0.callsign, "N123AB", name)
            C.feed(b, [C.modes(0xA92001, F.identification_me_codes(F.chars("ZZZZ9999"), tc=0, ca=7))], 11.25)
            r1, = reports(b.tick(11.5), 0xA92001)
            self.assertEqual((r1.callsign, r1.emitter), (r0.callsign, r0.emitter), name)
            C.feed(b, [C.modes(0xA92001, F.identification_me_codes(F.chars("ZZZZ9999"), tc=1, ca=0))], 11.75)
            r2, = reports(b.tick(12.0), 0xA92001)
            self.assertEqual(r2.callsign, "ZZZZ9999", name)


class TestUatSurfaceVerticalRate(unittest.TestCase):
    """SURFACE-VERTICAL-RATE-UAT (proposed; consistency with 1090ES surface targets)."""

    def test_air_ground_state(self):
        """Evidence: proposed requirement. Air/ground state 2 (on the ground): Traffic Report vertical velocity
        0x000 and aircraft.json "baro_rate":0. States 0 and 1 with the vertical rate field 0 (not available,
        docs/Decoder-Spec.md): 0x800 and no "baro_rate"."""
        for ag, vel_a, vel_b, vvel, rate in ((2, 21, (1 << 9) | 64, 0x000, 0), (0, signed11(100), signed11(0), 0x800, None),
                                            (1, signed11(100), signed11(0), 0x800, None)):
            for name in C.NAMES:
                b, _ = make(name)
                C.feed(b, [uat(0xA93000 + ag, airground=ag, vel_a=vel_a, vel_b=vel_b, vv_raw=0)], 10.0)
                r, = reports(b.tick(10.5), 0xA93000 + ag)
                (_, js), = C.outputs(name, b, 10.5)
                js = json.loads(js)
                case = (name, ag)
                self.assertEqual(r.vvel_code, vvel, case)
                self.assertEqual(js.get("baro_rate"), rate, case)
                self.assertEqual("baro_rate" in js, rate is not None, case)


class TestStoredRawMessages(unittest.TestCase):
    """STORED-RAW-MESSAGES (proposed; the owner may instead declare sb_target.even/odd internal)."""

    def test_complete_messages(self):
        """Evidence: proposed requirement. sb_target.even and .odd (C, through sb_target_at) hold the 14-byte
        messages as received, parity bytes 11-13 included."""
        b = harness.c_bridge()
        full = [adsb.df17(0xA94001, adsb.airborne_position_me(33.5, -112.0, 5000, odd)) for odd in (0, 1)]
        for m in full:
            b.feed(harness.sentry_modes_datagram(m), harness.SENTRY, 10.0)
        e, = [e for e in c_slots(b) if e.icao == 0xA94001]
        self.assertEqual((e.has_even, e.has_odd), (1, 1))
        self.assertEqual((bytes(e.even), bytes(e.odd)), (full[0], full[1]))


class TestOwnshipReport(unittest.TestCase):
    """OWNSHIP-REPORT. SPECIFICATION-DECISIONS 2 policy 1 (available when latitude within +/-90 and not 0,0) and
    2 (NIC and NACp 12-15 kept as 0), section 6 (within is inclusive); core/sbcore.h own_nacp comment."""

    LAT90 = 1 << 22            # ICD 3.5.1.3: LSB 180 / 2^23 degrees, so 90 degrees is code 2^22

    def available(self, name, codes_list):
        b, _ = make(name)
        for i, codes in enumerate(codes_list):
            C.feed(b, [C.own(codes=codes)], 10.0 + i)
        now = 10.0 + len(codes_list) - 0.5
        return bool(b.flight_points(now, 1765432100))

    def test_latitude_limits(self):
        """Evidence: documented requirement. Latitude exactly +90 and -90 (codes +/-2^22): available; one code
        beyond (+/-(2^22 + 1)): not available (the flight log writes an ownship line only with an available
        position)."""
        lon = F.semicircle24(-112.0)
        for lat_code, want in ((self.LAT90, True), (-self.LAT90, True), (self.LAT90 + 1, False),
                               (-self.LAT90 - 1, False)):
            for name in C.NAMES:
                self.assertEqual(self.available(name, [(lat_code, lon)]), want, (name, lat_code))

    def test_beyond_90_ends_availability(self):
        """Evidence: documented requirement. A report with latitude one code beyond 90 after a valid one ends
        availability at once."""
        lon = F.semicircle24(-112.0)
        for name in C.NAMES:
            self.assertFalse(self.available(name, [(F.semicircle24(33.5), lon), (self.LAT90 + 1, lon)]), name)

    def test_has_own_is_exactly_one(self):
        """Evidence: proposed requirement. C has_own is exactly 1 with an available position and 0 without (the
        cited ios/SentryBridge/BridgeIO.h, where own_valid copies it and is documented as 1, is not in this copy;
        core/sbcore.h says only "a position is available")."""
        lon = F.semicircle24(-112.0)
        for codes, want in (((self.LAT90, lon), 1), ((0, lon), 1), ((self.LAT90 + 1, lon), 0), ((0, 0), 0)):
            b = harness.c_bridge()
            b.feed(F.ownship_report(0, 0, codes=codes), harness.SENTRY, 10.0)
            self.assertEqual(cstate(b).has_own, want, codes)

    def test_zero_coordinates(self):
        """Evidence: documented requirement. Latitude 0 with a longitude, longitude 0 with a latitude: available;
        0,0: not."""
        for codes, want in (((0, F.semicircle24(-112.0)), True), ((F.semicircle24(33.5), 0), True), ((0, 0), False)):
            for name in C.NAMES:
                self.assertEqual(self.available(name, [codes]), want, (name, codes))

    def test_nic_nacp_unused_values(self):
        """Evidence: documented requirement. NIC and NACp 11 are kept; 12 to 15 read 0 (own_nic, own_nacp)."""
        for nic, nacp, want in ((11, 11, (11, 11)), (12, 12, (0, 0)), (15, 15, (0, 0)), (8, 12, (8, 0)),
                                (12, 9, (0, 9))):
            for name in C.NAMES:
                b, _ = make(name)
                C.feed(b, [C.own(nic=nic, nacp=nacp)], 10.0)
                self.assertEqual((state(name, b, "own_nic"), state(name, b, "own_nacp")), want, (name, nic, nacp))


class TestHeartbeatGpsValid(unittest.TestCase):
    """HEARTBEAT-GPS-VALID. GDL 90 ICD 3.1.1: status byte 1 bit 7 is GPS Position Valid. The status-line text
    gps=ok / gps=no is not in docs/Command-Line.md (its example elides it): the text is a proposed requirement."""

    def run_seq(self, name, beats):
        b, _ = make(name)
        out = []
        for i, (s1, s2) in enumerate(beats):
            b.feed(heartbeat(s1, s2), harness.SENTRY, 10.0 + i)
            out.append((state(name, b, "gps_valid"), re.search(r"\bgps=(\w+)", b.summary())))
        return out

    def test_follows_the_latest_heartbeat(self):
        """Evidence: proposed requirement. Byte 1 = 0x80 with byte 2 = 0x00 gives gps=ok and gps_valid 1; then
        byte 1 = 0x7F (every other bit set) with byte 2 = 0xFF gives gps=no and gps_valid 0; then ok again."""
        for name in C.NAMES:
            got = self.run_seq(name, [(0x80, 0x00), (0x7F, 0xFF), (0x80, 0x00)])
            self.assertEqual([bool(v) for v, _ in got], [True, False, True], name)
            self.assertTrue(all(m for _, m in got), (name, "no gps= field"))
            self.assertEqual([m.group(1) for _, m in got], ["ok", "no", "ok"], name)


class TestMinimumMessageLength(unittest.TestCase):
    """MIN-MESSAGE-LENGTH. GDL 90 ICD: a Heartbeat is 7 bytes (3.1), an Ownship Report 28 (3.4), Message ID
    included and FCS excluded."""

    def test_heartbeat(self):
        """Evidence: independent. A 6-byte heartbeat with GPS valid set is counted in frames[0x00] and otherwise
        ignored: gps_valid, the heartbeat count and the mode unchanged; the 7-byte one sets gps_valid and counts."""
        for name in C.NAMES:
            b, _ = make(name)
            mode0 = b.mode
            b.feed(heartbeat(0x81, 0, length=6), harness.SENTRY, 10.0)
            self.assertEqual(frames(stats(b), 0), 1, name)
            self.assertEqual((bool(state(name, b, "gps_valid")), state(name, b, "heartbeats"), b.mode),
                             (False, 0, mode0), name)
            b.feed(heartbeat(0x81, 0, length=7), harness.SENTRY, 11.0)
            self.assertEqual(frames(stats(b), 0), 2, name)
            self.assertEqual((bool(state(name, b, "gps_valid")), state(name, b, "heartbeats")), (True, 1), name)

    def test_ownship_report(self):
        """Evidence: independent. A 27-byte ownship report is counted in frames[0x0A] and gives no position; the
        28-byte one makes the position available (flight log ownship line; C has_own)."""
        msg = own_message()
        self.assertEqual(len(msg), 28)
        for length, want in ((27, False), (28, True)):
            for name in C.NAMES:
                b, _ = make(name)
                b.feed(frame(msg[:length]), harness.SENTRY, 10.0)
                self.assertEqual(frames(stats(b), 0x0A), 1, (name, length))
                self.assertEqual(bool(b.flight_points(10.5, 1765432100)), want, (name, length))
                if name == "c":
                    self.assertEqual(cstate(b).has_own, int(want), length)


class TestFrameLengthLimit(unittest.TestCase):
    """FRAME-LENGTH-LIMIT (proposed: "longer than any GDL90 frame"; core/sbcore.h relay description)."""

    @staticmethod
    def body(n, fill=0x55):
        """A clear message of n bytes (ID 0x07, FIS-B uplink, a standard frame) so that with the FCS it is n + 2."""
        return bytes([0x07]) + bytes([fill]) * (n - 1)

    def test_1024_and_1025(self):
        """Evidence: proposed requirement. 1024 unstuffed bytes (FCS included) is a frame: counted in frames[0x07];
        1025 is not (crc_bad + 1, frames unchanged), whether the FCS covers all 1023 data bytes or the first 1024
        bytes alone pass the FCS check (one byte appended)."""
        cases = [(frame(self.body(1022)), True), (frame(self.body(1023)), False),
                 (frame(self.body(1022))[:-1] + b"\x00\x7e", False)]
        for data, want in cases:
            for name in C.NAMES:
                b, _ = make(name)
                b.feed(data, harness.SENTRY, 10.0)
                s = stats(b)
                self.assertEqual((frames(s, 7), s.crc_bad), (1, 0) if want else (0, 1), (name, len(data), want))

    def test_relay_of_a_maximum_frame_of_escapes(self):
        """Evidence: proposed requirement. With relay on, a 1024-byte frame whose data bytes are almost all 0x7D and
        0x7E is relayed whole and byte-exact, re-stuffed per ICD 2.2.1 (2,000-odd bytes on the wire)."""
        data = bytes([0x07]) + bytes([0x7D, 0x7E]) * 510 + b"\x7d"
        self.assertEqual(len(data) + 2, 1024)
        want = icd.stuff(data)
        for name in C.NAMES:
            b, _ = make(name, relay=True)
            out = b.feed(want, harness.SENTRY, 10.0)
            self.assertEqual(out, [want], name)


class TestStreamGap(unittest.TestCase):
    """STREAM-GAP. core/sbcore.h sb_stream_starts ("bumps on the first datagram and after each gap") and
    sb_wants_enable (never after a mid-stream switch); "more than" per SPECIFICATION-DECISIONS 6. The 10 s value
    is proposed for documentation."""

    def run_gap(self, name, t2, second):
        """First datagram at 100.0, the second at t2."""
        b, _ = make(name)
        b.feed(heartbeat(), harness.SENTRY, 100.0)
        starts1 = b.stream_starts
        b.feed(second, harness.SENTRY, t2)
        return starts1, b.stream_starts, b.wants_enable(t2)

    def test_gap_boundary(self):
        """Evidence: proposed requirement. First datagram: 1 stream. A datagram exactly 10 s later continues it
        (and an encrypted frame then is a mid-stream switch: no re-enable); the next double above 10 s starts a
        new stream (an encrypted frame then asks for a re-enable). Times 100.0 and 110.0 (exact), and the double
        above 110.0 (a gap of 10 s plus 1.4e-14 s)."""
        for name in C.NAMES:
            self.assertEqual(self.run_gap(name, 110.0, heartbeat())[:2], (1, 1), name)
            self.assertEqual(self.run_gap(name, C.after(110.0), heartbeat())[:2], (1, 2), name)
            self.assertEqual(self.run_gap(name, 110.0, encrypted()), (1, 1, False), name)
            self.assertEqual(self.run_gap(name, C.after(110.0), encrypted()), (1, 2, True), name)


class TestFeedReturn(unittest.TestCase):
    """FEED-RETURN. core/sbcore.h sb_feed: "Returns the number of relayed frames"."""

    def c_feed(self, b, data, src):
        return b.lib.sb_feed(b.buf, data, len(data), src, 10.0, b._emit, None)

    def test_relay_off_and_other_source(self):
        """Evidence: documented requirement. sb_feed returns 0 with relay off (valid heartbeat and ownship frames),
        0 for a datagram from another address than sentry_ip with relay on, and 2 (the frames relayed) from the
        Sentry with relay on. The Python bridge returns the relayed frames: none, none, two."""
        data = heartbeat() + F.ownship_report(*C.OWN)
        other = sbcore_ffi.ip("192.168.4.2")
        self.assertEqual(self.c_feed(harness.c_bridge(), data, SENTRY_IP), 0)
        self.assertEqual(self.c_feed(harness.c_bridge(relay=True), data, other), 0)
        b = harness.c_bridge(relay=True)
        b._out = []
        self.assertEqual(self.c_feed(b, data, SENTRY_IP), 2)
        self.assertEqual(len(b._out), 2)
        self.assertEqual(len(harness.python_bridge().feed(data, harness.SENTRY, 10.0)), 0)
        self.assertEqual(len(harness.python_bridge(relay=True).feed(data, "192.168.4.2", 10.0)), 0)
        self.assertEqual(len(harness.python_bridge(relay=True).feed(data, harness.SENTRY, 10.0)), 2)


class TestModeLog(unittest.TestCase):
    """MODE-LOG (proposed; bridge.py reference text, not in the user documentation)."""

    def logs_after(self, name, seq):
        b, logs = make(name)
        out = []
        for t, data in seq:
            n = len(logs)
            b.feed(data, harness.SENTRY, t)
            out.append(logs[n:])
        return out

    def test_transitions(self):
        """Evidence: proposed requirement. Unknown to public: no mode line; public to encrypted mid-stream: a WARNING
        with "switched to"; encrypted to public: "Sentry is back in compatibility (public) mode"; encrypted after a
        stream gap or as the first datagram: a WARNING with "came up in"."""
        for name in C.NAMES:
            first, enc, back = self.logs_after(name, [(10.0, heartbeat()), (11.0, encrypted()), (12.0, heartbeat())])
            self.assertEqual([m for m in first if "mode" in m.lower() or "WARNING" in m], [], name)
            self.assertTrue(any("WARNING" in m and "switched to" in m for m in enc), (name, enc))
            self.assertTrue(any("Sentry is back in compatibility (public) mode" in m for m in back), (name, back))
            _, gap = self.logs_after(name, [(10.0, heartbeat()), (30.0, encrypted())])
            self.assertTrue(any("WARNING" in m and "came up in" in m for m in gap), (name, gap))
            start, = self.logs_after(name, [(10.0, encrypted())])
            self.assertTrue(any("WARNING" in m and "came up in" in m for m in start), (name, start))


# ------------------------------------------------------------------ status and helpers
SUMMARY = re.compile(r"mode=(\S+) dgrams=(\d+) frames\[([^\]]*)\].* positioned=(\d+) \(uat (\d+)\)")


class TestStatusSummary(unittest.TestCase):
    """STATUS-SUMMARY. docs/Command-Line.md status line ("mode=PUBLIC dgrams=926 ... targets=16 positioned=13 (uat
    2) ..."); core/sbcore.h sb_summary "one-line status, like bridge.py". The frames[...] list is not shown in the
    documentation: its format is a proposed requirement."""

    def summary(self, name, dgs, tick=11.0):
        b, _ = make(name)
        C.feed(b, dgs, 10.0)
        b.tick(tick)
        line = b.summary()
        m = SUMMARY.search(line)
        self.assertIsNotNone(m, (name, line))
        return m

    def test_frame_list(self):
        """Evidence: proposed requirement. Every ID with a non-zero count, two upper-case hex digits, ascending,
        single spaces, no space after "[": none; one heartbeat; ID 0xFF; ownship then heartbeat (two IDs, sorted)."""
        for dgs, want in (([], ""), ([heartbeat()], "00:1"), ([frame(b"\xff\x01\x02\x03")], "FF:1"),
                          ([F.ownship_report(*C.OWN), heartbeat(), heartbeat()], "00:2 0A:1")):
            for name in C.NAMES:
                self.assertEqual(self.summary(name, dgs).group(3), want, (name, want))

    def check_counts(self, cases):
        for dgs, want in cases:
            for name in C.NAMES:
                m = self.summary(name, dgs, tick=10.0 + 0.25 * len(dgs))
                self.assertEqual((m.group(4), m.group(5)), want, (name, want))
                self.assertEqual(m.group(2), str(len(dgs)), name)

    def test_positioned_counts(self):
        """Evidence: documented requirement. positioned=P (uat U): 0 (uat 0) with no targets; a positioned UAT
        target gives 1 (uat 1); with a positioned 1090ES target as well 2 (uat 1). dgrams is the number of
        datagrams fed."""
        self.check_counts([([], ("0", "0")), ([uat(0xA95001)], ("1", "1")),
                           ([uat(0xA95001)] + C.pair(0xA95002, *C.OWN), ("2", "1"))])

    def test_lost_and_unpositioned_not_counted(self):
        """Evidence: proposed requirement. P counts used, positioned, not-lost targets: a lost 1090ES target (a
        position 30 NM away 0.5 s later, SPECIFICATION-DECISIONS 3) and a target with no position are not counted."""
        lost = C.pair(0xA95003, *C.OWN) + C.pair(0xA95003, *F.offset(C.OWN, 0.0, 30.0))
        self.check_counts([([uat(0xA95001)] + lost + [C.ident(0xA95004, F.chars("NOPOS1  "))], ("1", "1"))])


class TestSummaryTruncation(unittest.TestCase):
    """SUMMARY-TRUNCATION (proposed: NUL-terminated prefix; the return value with a short buffer is an owner
    decision and not checked)."""

    def test_prefix_within_cap(self):
        """Evidence: proposed requirement. For every cap from 1 to the full length + 2: the buffer holds a
        NUL-terminated prefix of the full line within cap and nothing is written at or beyond cap."""
        b = harness.c_bridge()
        C.feed(b, [heartbeat(), F.ownship_report(*C.OWN), uat(0xA96001)] + C.pair(0xA96002, *C.OWN), 10.0)
        b.tick(11.0)
        full = b.summary().encode()
        for cap in range(1, len(full) + 3):
            _, raw = C.with_sentinel(cap, lambda r, n: b.lib.sb_summary(b.buf, r, n))
            self.assertEqual(raw[cap:], b"\xAA" * 16, cap)
            self.assertIn(b"\0", raw[:cap], cap)
            text = raw[:raw.index(b"\0")]
            self.assertTrue(full.startswith(text), (cap, text))
            if cap > len(full):
                self.assertEqual(text, full, cap)


class TestTargetAtRange(unittest.TestCase):
    """TARGET-AT-RANGE. core/sbcore.h sb_target_at: "&b->targets[i], NULL out of range"."""

    def test_bounds(self):
        """Evidence: documented requirement. NULL for INT_MIN, -1, SB_MAX_TARGETS and INT_MAX; the entry for 0 and
        SB_MAX_TARGETS - 1 (1024-target build and the 256-target build)."""
        import test_p4_table
        for n in (1024, 256):
            lib = test_p4_table.clib(n)
            b = sbcore_ffi.CBridge(lib, sentry_ip=harness.SENTRY)
            base = ctypes.addressof(b.buf)
            first = lib.sb_target_at(b.buf, 0)
            self.assertTrue(first and first >= base, n)
            self.assertEqual(lib.sb_target_at(b.buf, n - 1), first + (n - 1) * ctypes.sizeof(Target), n)
            for i in (-2 ** 31, -1, n, n + 1, 2 ** 31 - 1):
                self.assertIsNone(lib.sb_target_at(b.buf, i), (n, i))


class TestHelperReturnValues(unittest.TestCase):
    """HELPER-RETURN-VALUES. core/sbcore.h: sb_parse_announce "Port, or -1"; sb_parse_ref and sb_parse_ipv4 "1 ok,
    0 bad"; sb_wants_enable "True when ..." (exactly 1 is proposed)."""

    REJECTED = [b"[]", b'"GDL90"', b'{"App":"X"}', b'{"App":"X","GDL90":4000}', b'{"GDL90":{}}',
                b'{"GDL90":{"host":"x"}}', b'{"GDL90":{"port":"x"}}', b'{"GDL90":{"port":}}', b'{"GDL90":{"port":""}}',
                b'{"GDL90":{"port":0}}', b'{"GDL90":{"port":"0"}}', b'{"GDL90":{"port":65536}}',
                b'{"GDL90":{"port":"65536"}}']

    def test_parse_announce_rejections(self):
        """Evidence: documented requirement. Each rejection (not an object, no GDL90 object, no port, no digits,
        port 0 or above 65535) returns exactly -1 (C) and no port (Python); controls: 1 and 65535 accepted."""
        import bridge
        lib = harness.lib()
        app = ctypes.create_string_buffer(64)
        for data in self.REJECTED:
            self.assertEqual(lib.sb_parse_announce(data, len(data), app, 64), -1, data)
            self.assertIsNone(bridge.parse_announce(data)[1], data)
        for data, port in ((b'{"GDL90":{"port":1}}', 1), (b'{"GDL90":{"port":65535}}', 65535)):
            self.assertEqual(lib.sb_parse_announce(data, len(data), app, 64), port, data)
            self.assertEqual(bridge.parse_announce(data)[1], port, data)

    def test_parse_ref_and_ipv4(self):
        """Evidence: documented requirement. Success returns exactly 1, failure exactly 0."""
        lib = harness.lib()
        lib.sb_parse_ref.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
        lib.sb_parse_ref.restype = ctypes.c_int
        lat, lon, ip = ctypes.c_double(), ctypes.c_double(), ctypes.c_uint32()
        for text, want in ((b"33.5,-112", 1), (b"-90,180", 1), (b"91,0", 0), (b"x", 0)):
            self.assertEqual(lib.sb_parse_ref(text, ctypes.byref(lat), ctypes.byref(lon)), want, text)
        for text, want in ((b"192.168.4.1", 1), (b"256.0.0.1", 0)):
            self.assertEqual(lib.sb_parse_ipv4(text, ctypes.byref(ip)), want, text)

    def test_wants_enable_values(self):
        """Evidence: proposed requirement. sb_wants_enable returns exactly 1 when a re-enable is due (encrypted as
        the first datagram) and exactly 0 otherwise (public stream); Python True and False."""
        for data, want in ((encrypted(), 1), (heartbeat(), 0)):
            b = harness.c_bridge()
            b.feed(data, harness.SENTRY, 10.0)
            self.assertEqual(b.lib.sb_wants_enable(b.buf, 10.0), want)
            p = harness.python_bridge()
            p.feed(data, harness.SENTRY, 10.0)
            self.assertIs(p.wants_enable(10.0), bool(want))


# ------------------------------------------------------------------ feeds
class TestCallsignCharset(unittest.TestCase):
    """CALLSIGN-CHARSET. GDL 90 ICD 3.5.1.11: Traffic Report call sign characters are 0-9, A-Z and trailing spaces.
    For the SBS, aircraft.json and flight-log outputs no document states the character set (sbcore.h does not say
    "as in a Traffic Report"; docs/Decoder-Spec.md removes only trailing spaces from a UAT call sign): proposed."""

    CS = "AB.C D"          # UAT base-40 has space (36, 37) and '.' (38, 39)

    def run_one(self, name):
        b, _ = make(name)
        near = F.offset(C.OWN, 30.0, 4.0)
        C.feed(b, [C.own(), C.uat(0xA97001, *near, callsign=self.CS)], 10.0)
        frames = b.tick(10.75)
        return b, frames

    def test_traffic_report(self):
        """Evidence: independent. The Traffic Report call sign holds only 0-9 and A-Z before its trailing pad."""
        for name in C.NAMES:
            _, frames = self.run_one(name)
            r, = reports(frames, 0xA97001)
            self.assertRegex(r.callsign, r"\A[0-9A-Z]*\Z", name)

    def test_feeds_and_log(self):
        """Evidence: proposed requirement. SBS MSG,1, aircraft.json "flight" and the flight-log call sign are
        "ABCD": space and '.' dropped."""
        for name in C.NAMES:
            b, _ = self.run_one(name)
            (sbs, js), = C.outputs(name, b, 10.75)
            self.assertEqual(C.sbs_records(sbs)[1][10], "ABCD", name)
            self.assertEqual(json.loads(js)["flight"].rstrip(" "), "ABCD", name)
            t_lines = [ln for ln in b.flight_points(10.75, 1765432100).splitlines() if ln.startswith("T,")]
            self.assertEqual([ln.split(",")[3] for ln in t_lines], ["ABCD"], name)


def velocity_track_cases():
    """Integer north and west components (DF17 TC 19 subtype 1) whose true track atan2(-west, north) lies near each
    target: (track, north, west), never within 1e-6 of a half degree."""
    out = []
    for target in (359.4, 359.499, 359.501, 359.7):
        best = None
        for n in range(300, 1022):
            for w in range(1, 12):
                trk = math.degrees(math.atan2(-w, n)) % 360
                if abs(trk % 1 - 0.5) > 1e-6 and (best is None or abs(trk - target) < abs(best[0] - target)):
                    best = (trk, n, w)
        out.append(best)
    return out


class TestSbsTrackRange(unittest.TestCase):
    """SBS-TRACK-RANGE (SBS-1 track in whole degrees; the 0-359 range and 360 written as 0 are proposed)."""

    def test_near_north(self):
        """Evidence: proposed requirement. Tracks of about 359.40, 359.499 (written 359), 359.501 and 359.70
        degrees (round to 360, written 0). Exactly 359.5 is not reachable with integer velocity components."""
        for trk, n, w in velocity_track_cases():
            want = str(round(trk) % 360)
            for name in C.NAMES:
                b, _ = make(name)
                C.feed(b, C.pair(0xA98001, *C.OWN) + [C.velocity(0xA98001, n, -w, None)], 10.0)
                b.tick(11.0)
                (sbs, _), = C.outputs(name, b, 11.0)
                self.assertEqual(C.sbs_records(sbs)[4][13], want, (name, trk, n, w))


class TestSbsMsg4(unittest.TestCase):
    """SBS-MSG4. core/sbcore.h: "MSG,4 (airborne velocity) when a speed, track or vertical rate is fresh"."""

    def test_each_field_alone(self):
        """Evidence: documented requirement. An airborne reported target with only a vertical rate of 0 (DF17 TC 19
        subtype 1, both velocity fields 0, rate field 1) gets a MSG,4 line with vertical rate "0"; one with only a
        ground speed of 0 kt (UAT airborne state vector, both velocity magnitude codes 1: speed 0, no track,
        docs/Decoder-Spec.md) gets a MSG,4 line with speed "0" and no track. Not constructible: an airborne ground
        speed without a true track of non-zero value, and an airborne true track without a ground speed (no
        DO-260B or UAT velocity format carries one without the other; subtype 3 airspeed and heading are not
        ground speed and true track)."""
        cases = [("vertical rate 0", C.pair(0xA99001, *C.OWN) + [C.velocity(0xA99001, None, None, 0)], 16, "0"),
                 ("ground speed 0", [uat(0xA99002, vel_a=signed11(0), vel_b=signed11(0), vv_raw=0)], 12, "0")]
        for label, dgs, field, value in cases:
            for name in C.NAMES:
                b, _ = make(name)
                C.feed(b, dgs, 10.0)
                b.tick(11.0)
                (sbs, _), = C.outputs(name, b, 11.0)
                recs = C.sbs_records(sbs)
                self.assertIn(4, recs, (name, label, sbs))
                self.assertEqual(recs[4][field], value, (name, label))
                if label == "ground speed 0":
                    self.assertEqual((recs[4][13], recs[4][16]), ("", ""), (name, label))


# ------------------------------------------------------------------ ghost hint and callouts
def ghost_run(impl, pattern, kind="df17", own_icao=None, target_alt_known=True, **own_kw):
    """One tick per entry of pattern: an ownship report (p4c_formats, altitude 5000 ft unless own_kw says) and the
    target 0.05 NM east at 5000 + entry ft (None: no target). Returns the hint lines naming the target."""
    b, logs = make(impl, ownship_icao=own_icao)
    pos = tf.offset(tf.OWN, 90.0, 0.05)
    for t, dfeet in enumerate(pattern):
        dgs = [C.own(*tf.OWN, **own_kw)]
        if dfeet is not None:
            if target_alt_known:
                dgs += tow.target(kind, X, pos, 5000 + dfeet)
            else:
                dgs += [tf.uat_datagram(X, *pos, qualifier=int(kind[4:]), alt_raw=0)]
        tf.feed_all(b, dgs, 10.0 + t)
        b.tick(10.5 + t)
    return [m for m in logs if "HINT" in m and f"{X:06X}" in m.upper()]


class TestGhostHint(unittest.TestCase):
    """GHOST-HINT. SPECIFICATION-DECISIONS 2 (table: NACp 7 or better) and 6 (10 consecutive ticks, within 0.2 NM
    and 300 ft inclusive; address types 0 and 2 can be ownship); docs/Command-Line.md."""

    def count(self, pattern, **kw):
        return {impl: len(ghost_run(impl, pattern, **kw)) for impl in C.NAMES}

    def test_address_types(self):
        """Evidence: documented requirement. Address type 2 (UAT qualifier 2, DF18 CF 2) gives the hint; types 3
        (UAT qualifier 3) and 4 (UAT qualifier 4) never do."""
        for kind, want in (("uatq2", 1), ("df18cf2", 1), ("uatq3", 0), ("uatq4", 0)):
            self.assertEqual(self.count([0] * 11, kind=kind), {"python": want, "c": want}, kind)

    def test_ownship_conditions(self):
        """Evidence: documented requirement. NIC 0 with NACp 8: hint (NIC not required); ownship altitude invalid
        (0xFFF): none; target altitude unknown (UAT altitude code 0): none."""
        self.assertEqual(self.count([0] * 11, nic=0, nacp=8), {"python": 1, "c": 1})
        self.assertEqual(self.count([0] * 11, alt_ft=None), {"python": 0, "c": 0})
        self.assertEqual(self.count([0] * 11, kind="uatq0", target_alt_known=False), {"python": 0, "c": 0})

    def test_restart_after_a_tick_outside(self):
        """Evidence: documented requirement. One close tick, one tick 400 ft away (outside 300 ft), then 9 close
        ticks: no hint; then 10 close ticks: one."""
        self.assertEqual(self.count([0, 400] + [0] * 9), {"python": 0, "c": 0})
        self.assertEqual(self.count([0, 400] + [0] * 10), {"python": 1, "c": 1})


class TestCalloutAltitudeAge(unittest.TestCase):
    """CALLOUT-BOUNDARIES. core/sbcore.h callouts: "airborne with a fresh altitude"; SPECIFICATION-DECISIONS 4
    (altitude stops stale_s after its last update; exactly stale_s is still fresh) and 6. The distance limits
    (2.0, 3.0, 0.2 NM) are checked at the nearest representable positions by test_p4_callouts; no input lies
    exactly on them."""

    def run_age(self, name, now):
        b = C.new(name)
        icao = 0xA9A001
        C.feed(b, C.pair(icao, *F.offset(C.OWN, 90.0, 3.0), 5000), 10.0)      # pressure altitude last at 10.25
        for t in (12.0, 14.0, 16.0, 18.0):
            C.feed(b, [C.own()] + C.pair(icao, *F.offset(C.OWN, 90.0, 3.0), 5000, tc=20), t)
        for t in (20.0, 22.0, 24.0):                                          # inside 2 NM, GNSS height only
            C.feed(b, [C.own()] + C.pair(icao, *F.offset(C.OWN, 90.0, 1.5), 5000, tc=20), t)
        self.assertIn(icao, C.report_addresses(b.tick(now)), name)
        return b.callouts(now)

    def test_altitude_exactly_stale(self):
        """Evidence: documented requirement. Altitude age just under, exactly 15 s: called; just over: not."""
        for now, said in C.around(10.25 + 15.0):
            for name in C.NAMES:
                self.assertEqual(bool(self.run_age(name, now)), said, (name, repr(now)))


if __name__ == "__main__":
    unittest.main()
