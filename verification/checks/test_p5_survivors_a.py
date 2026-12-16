"""Pass-5 survivor review, part A: the C core's JSON readers (EFB announcements and the receiver's Power settings).

Expected values come from RFC 8259 and the documented contract, never from running production code:
- core/sbcore.h: sb_parse_announce returns "Port, or -1"; sb_power_savings_on returns 1, 0 or -1.
- SPECIFICATION-DECISIONS O9: the port is a whole JSON integer or a string of its digits, 1 to 5 digits without a
  leading zero, followed by `,` or `}` (so 4e3 and 4000.5 are rejected); O11: only the top-level object's own GDL90
  member and that object's own port count; the depth is capped at 32 (bridge.py ANNOUNCE_MAX_DEPTH).
- On text that is not valid JSON the bridges may reject or read the port the intact announcement has (O8, O9), so
  invalid inputs here are only ones whose every intact form is itself rejected.
- docs/Sentry-Protocol.md: the settings JSON holds Power.powerSavings.
"""
import ctypes
import unittest

import harness

LIB = harness.lib()
LIB.sb_parse_announce.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
LIB.sb_parse_announce.restype = ctypes.c_int
LIB.sb_power_savings_on.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
LIB.sb_power_savings_on.restype = ctypes.c_int


def announce(data, cap=64):
    app = ctypes.create_string_buffer(cap)
    return LIB.sb_parse_announce(data, len(data), app, cap), app.value


class TestPortDigits(unittest.TestCase):
    """O9: the port's digits, as a JSON integer or a string."""

    def test_string_ports_with_every_digit(self):
        """Every decimal digit is a port digit, 9 included (RFC 8259 digits are 0-9)."""
        for text, port in (("9", 9), ("19", 19), ("4999", 4999), ("59999", 59999), ("12345", 12345),
                           ("67890", None), ("65529", 65529), ("8090", 8090)):
            data = b'{"App":"X","GDL90":{"port":"%s"}}' % text.encode()
            self.assertEqual(announce(data)[0], -1 if port is None else port, data)

    def test_leading_zero_rejected_with_exactly_minus_one(self):
        """O9: no leading zero, as a number (not valid JSON) or as a string; core/sbcore.h: the rejection is -1
        (the Android JNI layer treats any value from 0 up as a port)."""
        for port in (b"04", b"04000", b"00", b"0400", b"01234", b'"04"', b'"04000"', b'"00"', b'"01234"'):
            data = b'{"GDL90":{"port":%s}}' % port
            self.assertEqual(announce(data)[0], -1, data)

    def test_too_many_digits_rejected_with_exactly_minus_one(self):
        """O9: at most 5 digits."""
        for port in (b"123456", b"4000000", b"100000", b'"123456"', b'"4000000"'):
            data = b'{"GDL90":{"port":%s}}' % port
            self.assertEqual(announce(data)[0], -1, data)

    def test_not_a_whole_number_rejected_with_exactly_minus_one(self):
        """O9: 4e3 and 4000.5 are not port 4 or 4000."""
        for port in (b"4e3", b"4E3", b"4000.5", b"4000.0", b"4000e0", b"4000x", b"40-0"):
            data = b'{"GDL90":{"port":%s}}' % port
            self.assertEqual(announce(data)[0], -1, data)

    def test_controls(self):
        for data, port in ((b'{"GDL90":{"port":4000}}', 4000), (b'{"GDL90":{"port":"4000"}}', 4000),
                           (b'{"GDL90":{"port":40}}', 40), (b'{"GDL90":{"port":"1"}}', 1)):
            self.assertEqual(announce(data)[0], port, data)


class TestNulEscape(unittest.TestCase):
    """RFC 8259 section 7: any code point may be escaped, U+0000 included; the escaped NUL is an ordinary character
    of the string and does not end or invalidate it."""

    def test_escaped_nul_in_the_label(self):
        data = b'{"App":"A\\u0000B","GDL90":{"port":4000}}'
        self.assertEqual(announce(data), (4000, b"AB"))   # the label keeps printable ASCII only

    def test_escaped_nul_in_another_member(self):
        for data in (b'{"x":"\\u0000","GDL90":{"port":4000}}', b'{"GDL90":{"note":"a\\u0000","port":4000}}',
                     b'{"GDL90":{"port":4000},"x":["\\u0000",{"y":"\\u0000"}]}'):
            self.assertEqual(announce(data)[0], 4000, data)

    def test_escaped_nul_makes_a_different_key(self):
        """"GDL90\\u0000" and "port\\u0000" are other keys than GDL90 and port."""
        data = b'{"GDL90\\u0000":{"port":5000},"GDL90":{"port":4000}}'
        self.assertEqual(announce(data)[0], 4000)
        data = b'{"GDL90":{"port\\u0000":5000,"port":4000}}'
        self.assertEqual(announce(data)[0], 4000)
        data = b'{"GDL90\\u0000":{"port":5000}}'
        self.assertEqual(announce(data)[0], -1)


class TestDepthCapBehindStrayQuotes(unittest.TestCase):
    """O11 and bfb3d1d: an announcement nested deeper than 32 is rejected. Here a member is nested 33 arrays deep
    inside the top-level object (34 levels) and other members hold stray quotes: unquoted values containing `"`
    and a broken string (cut off, a bad escape, a bad \\u escape, a raw control character). Not valid JSON (O9:
    C may reject or read the intact port), but every intact form keeps the deep member, so the only allowed
    answer is a rejection."""

    DEEP = b"[" * 33 + b"]" * 33

    def test_cut_off_string(self):
        data = b'{"a":x","d":' + self.DEEP + b',"GDL90":{"port":4000}}'
        self.assertEqual(announce(data)[0], -1)

    def test_broken_strings(self):
        for broken in (b"\\q", b"\\uZZZZ", b"\\u12G4", b"\x01", b"\x1f"):
            data = b'{"a":x"' + broken + b'","d":' + self.DEEP + b',"GDL90":{"port":4000},"b":y"}'
            self.assertEqual(announce(data)[0], -1, data)

    def test_controls(self):
        """Valid JSON: depth 32 is read, depth 34 rejected."""
        ok = b'{"a":"x","d":' + b"[" * 31 + b"]" * 31 + b',"GDL90":{"port":4000}}'
        self.assertEqual(announce(ok)[0], 4000)
        deep = b'{"a":"x","d":' + self.DEEP + b',"GDL90":{"port":4000}}'
        self.assertEqual(announce(deep)[0], -1)


class TestPowerSavingsSiblingKey(unittest.TestCase):
    """docs/Sentry-Protocol.md: Power.powerSavings. Another object holding a powerSavings member is not the
    Power settings, also when its key has the same length as "Power"."""

    def test_same_length_sibling_first(self):
        for doc, want in ((b'{"other":{"powerSavings":true},"Power":{"powerSavings":false}}', 0),
                          (b'{"other":{"powerSavings":false},"Power":{"powerSavings":true}}', 1),
                          (b'{"PowerX":{"powerSavings":true},"Power":{"powerSavings":false}}', 0),
                          (b'{"Power":{"xxxxxxxxxxxx":true,"powerSavings":false}}', 0),
                          (b'{"Power":{"xxxxxxxxxxxx":false,"powerSavings":true}}', 1),
                          (b'{"abcde":{"powerSavings":true}}', -1)):
            self.assertEqual(LIB.sb_power_savings_on(doc, len(doc)), want, doc)


if __name__ == "__main__":
    unittest.main()
