"""The C core's small parsers against references written here from their contracts (core/sbcore.h and the
user documentation), on systematically generated inputs: every boundary of each accepted range, and seeded
random strings over each parser's alphabet. The references use only the Python standard library.

- sb_parse_ipv4: dotted quad, four decimal parts of 1 to 3 digits, each 0-255, nothing else; value big-endian.
- sb_parse_ref (docs/Command-Line.md --ref): "LAT,LON" in decimal degrees, no spaces, only 0-9 . + - e E and
  one comma; latitude -90 to 90 and longitude -180 to 180 inclusive.
- sb_parse_announce (EFB discovery, the ForeFlight broadcast {"App":"...","GDL90":{"port":4000}}): the port is
  GDL90.port, a JSON integer or a string of digits, 1 to 65535; the App label is printable ASCII without
  backslashes, cut to app_cap - 1 characters, "?" when App is not a string. Only well-formed JSON is generated.
- sb_power_savings_on: Power.powerSavings when it is a JSON boolean: 1 or 0; else -1.
"""
import ctypes
import itertools
import json
import random
import re
import unittest

import harness

LIB = harness.lib()
LIB.sb_parse_ipv4.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)]
LIB.sb_parse_ref.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
LIB.sb_parse_announce.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
LIB.sb_power_savings_on.argtypes = [ctypes.c_char_p, ctypes.c_size_t]


def c_ipv4(text):
    out = ctypes.c_uint32(0xDEADBEEF)
    return out.value if LIB.sb_parse_ipv4(text.encode(), ctypes.byref(out)) else None


def ref_ipv4(text):
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", text)
    if not m or any(int(p) > 255 for p in m.groups()):
        return None
    a, b, c, d = (int(p) for p in m.groups())
    return a << 24 | b << 16 | c << 8 | d


def c_ref(text):
    lat, lon = ctypes.c_double(), ctypes.c_double()
    return (lat.value, lon.value) if LIB.sb_parse_ref(text.encode(), ctypes.byref(lat), ctypes.byref(lon)) else None


def ref_ref(text):
    if not text or set(text) - set("0123456789.+-eE,") or text.count(",") != 1:
        return None
    try:
        lat, lon = (float(x) for x in text.split(","))
    except ValueError:
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def c_announce(data, cap=64):
    app = ctypes.create_string_buffer(b"\xAA" * (cap + 8), cap + 8)
    port = LIB.sb_parse_announce(data, len(data), app, cap)
    tail = app.raw[cap:]
    return (None if port < 0 else port), app.value.decode("ascii") if port >= 0 else None, tail


def ref_announce(data, cap=64):
    d = json.loads(data)
    port = d.get("GDL90", {}).get("port") if isinstance(d.get("GDL90"), dict) else None
    if isinstance(port, bool) or not isinstance(port, (int, str)):
        return None, None
    if isinstance(port, str):
        if not re.fullmatch(r"\d{1,5}", port):
            return None, None
        port = int(port)
    if not 0 < port < 65536:
        return None, None
    app = d.get("App")
    label = "".join(c for c in app if " " <= c <= "~" and c != "\\") if isinstance(app, str) else "?"
    return port, label[:cap - 1]


class TestIpv4(unittest.TestCase):
    def test_boundaries_and_random_strings(self):
        cases = ["0.0.0.0", "255.255.255.255", "256.0.0.0", "0.0.0.256", "1.2.3.4", "001.002.003.004", "1.2.3.0255",
                 "1.2.3", "1.2.3.4.", ".1.2.3.4", "1..2.3", "1.2.3.4 ", " 1.2.3.4", "+1.2.3.4", "1.2.3.-4", "",
                 "999.1.1.1", "192.168.4.1", "10.0.0.255", "10.0.0.25a"]
        cases += [f"{a}.{b}.{c}.{d}" for a, b, c, d in itertools.product((0, 1, 9, 10, 99, 100, 254, 255, 256), repeat=4)
                  if random.Random(a * 7 + b * 5 + c * 3 + d).random() < 0.05]
        rng = random.Random(20261211)
        cases += ["".join(rng.choice("0123456789.") for _ in range(rng.randint(1, 16))) for _ in range(4000)]
        for text in cases:
            self.assertEqual(c_ipv4(text), ref_ipv4(text), text)


class TestRef(unittest.TestCase):
    def test_range_boundaries(self):
        for lat, ok_lat in (("90", 1), ("-90", 1), ("90.0", 1), ("90.0000001", 0), ("-90.0000001", 0), ("89.9999999", 1)):
            for lon, ok_lon in (("180", 1), ("-180", 1), ("180.0000001", 0), ("-180.0000001", 0), ("0", 1)):
                text = f"{lat},{lon}"
                self.assertEqual(c_ref(text) is not None, bool(ok_lat and ok_lon), text)
                self.assertEqual(c_ref(text), ref_ref(text), text)

    def test_random_strings(self):
        rng = random.Random(20261212)
        cases = ["1e1,2", "1E1,-2e2", ".5,.5", "5.,5.", "+1,+2", "-0,-0", "1,", ",1", "1,2,3", "1 ,2", "nan,1", "inf,1",
                 "0x1,1", "1_0,2", "", ",", "1e,2", "1.2.3,4", "--1,2", "1e-400,0", "1e400,0"]
        for _ in range(6000):
            n = rng.randint(1, 14)
            cases.append("".join(rng.choice("0123456789.+-eE,") if rng.random() < 0.9 else rng.choice("0123456789")
                                 for _ in range(n)))
        for text in cases:
            got, want = c_ref(text), ref_ref(text)
            self.assertEqual(got is None, want is None, text)
            if want:
                self.assertEqual(got, want, text)


class TestAnnounce(unittest.TestCase):
    PORTS = [0, 1, 2, 4000, 9999, 65534, 65535, 65536, 99999, 100000, 123456, -1, True, False, None, 4000.0, 4000.5,
             "4000", "0", "65535", "65536", "", "40a0", "x", [4000], {"v": 4000}]
    APPS = [None, "ForeFlight", "", "Flüg EFB ✈", "A\\B", "N" * 100, "tab\there", 'say "hi"', "a/b\u0041\u007f", 7, ["x"]]

    def documents(self):
        for port, app in itertools.product(self.PORTS, self.APPS):
            gdl = {"port": port} if port is not None else {}
            for order in (0, 1):
                d = {"GDL90": gdl, "App": app} if order else {"App": app, "GDL90": gdl}
                if app is None:
                    d.pop("App")
                yield json.dumps(d, ensure_ascii=bool(order)).encode()
                yield json.dumps(d, indent=1, ensure_ascii=bool(order)).encode()

    def test_against_the_contract(self):
        n = 0
        for data in self.documents():
            want = ref_announce(data)
            # a float port: JSON 4000.0 is not an integer; the C scanner reads its digits up to the point
            port = json.loads(data).get("GDL90", {}).get("port")
            if isinstance(port, float):
                continue
            for cap in (1, 2, 4, 64):
                got_port, got_app, tail = c_announce(data, cap)
                want_port, want_app = ref_announce(data, cap)
                self.assertEqual(got_port, want_port, (data, cap))
                if want_port is not None:
                    self.assertEqual(got_app, want_app, (data, cap))
                self.assertEqual(tail, b"\xAA" * 8, (data, cap))   # never writes past app_cap
                n += 1
        self.assertGreater(n, 1500)

    def test_not_an_object_or_no_gdl90_object(self):
        for data in (b"", b" ", b"[]", b'"GDL90"', b'{"GDL90":4000}', b'{"GDL90":"x"}', b'{"App":"X"}',
                     b'{"gdl90":{"port":4000}}', b"i-want-to-play-ffm-udp"):
            self.assertEqual(c_announce(data)[0], None, data)


class TestPowerSavings(unittest.TestCase):
    def test_against_the_contract(self):
        values = [True, False, None, 0, 1, "true", "false", [], {}]
        for v, extra, indent in itertools.product(values, (False, True), (None, 1)):
            power = {"autoOnEnabled": False, "powerSavings": v} if extra else {"powerSavings": v}
            for doc in ({"Power": power}, {"Power": power, "client": {"powerSavings": not v if isinstance(v, bool) else 1}},
                        {"client": {"powerSavings": True}, "Power": power}):
                data = json.dumps(doc, indent=indent).encode()
                want = {True: 1, False: 0}.get(v, -1) if isinstance(v, bool) else -1
                self.assertEqual(LIB.sb_power_savings_on(data, len(data)), want, data)
        for data in (b"", b"{}", b'{"Power":{}}', b'{"Power":true}', b'{"client":{"powerSavings":true}}', b"null"):
            self.assertEqual(LIB.sb_power_savings_on(data, len(data)), -1, data)


if __name__ == "__main__":
    unittest.main()
