"""The general-purpose decoder API (core/sbdecode.h, sb_feed_modes/sb_feed_uat) and the sbdecode CLI."""
import ctypes
import json
import os
import random
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import sbcore_ffi  # noqa: E402
import sim  # noqa: E402
import uat  # noqa: E402

LIB = sbcore_ffi.load()
EXE = ".exe" if sys.platform == "win32" else ""


class Velocity(ctypes.Structure):
    _fields_ = [("has_spd", ctypes.c_int), ("spd", ctypes.c_double), ("has_trk", ctypes.c_int),
                ("trk", ctypes.c_double), ("has_vs", ctypes.c_int), ("vs", ctypes.c_int32), ("gs_type", ctypes.c_int),
                ("tas", ctypes.c_int)]


class Modes(ctypes.Structure):
    _fields_ = [("df", ctypes.c_int), ("tc", ctypes.c_int), ("icao", ctypes.c_uint32), ("addr_type", ctypes.c_int),
                ("has_callsign", ctypes.c_int), ("callsign", ctypes.c_char * 9), ("emitter", ctypes.c_int),
                ("has_alt", ctypes.c_int), ("alt_ft", ctypes.c_int32),
                ("has_cpr", ctypes.c_int), ("surface", ctypes.c_int), ("cpr_odd", ctypes.c_int),
                ("has_vel", ctypes.c_int), ("vel", Velocity),
                ("has_opstatus", ctypes.c_int), ("adsb_version", ctypes.c_int), ("nic_sup_a", ctypes.c_int), ("nacp", ctypes.c_int)]


class Uat(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int) for n in ("payload_type", "qualifier", "fec_errors")] + [
        ("address", ctypes.c_uint32), ("has_pos", ctypes.c_int), ("lat", ctypes.c_double), ("lon", ctypes.c_double)] + [
        (n, ctypes.c_int) for n in ("has_alt", "alt_geo", "has_alt2")] + [
        ("alt_ft", ctypes.c_int32), ("alt2_ft", ctypes.c_int32)] + [
        (n, ctypes.c_int) for n in ("nic", "airground", "has_gs", "has_trk", "has_vs", "track_type")] + [
        ("gs_kt", ctypes.c_double), ("track_deg", ctypes.c_double), ("vs_fpm", ctypes.c_int32)] + [
        (n, ctypes.c_int) for n in ("has_ms", "emitter", "emergency", "nacp", "callsign_is_flight_id")] + [
        ("callsign", ctypes.c_char * 9)]


if LIB:
    LIB.sbd_decode_modes.argtypes = [ctypes.c_char_p, ctypes.POINTER(Modes)]
    LIB.sbd_decode_uat.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(Uat)]
    LIB.sbd_cpr_global.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
                                   ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]
    LIB.sb_feed_modes.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_double]
    LIB.sb_feed_uat.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_double]
    LIB.sb_parse_ref.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double)]

# Public example messages (also in pyModeS's documentation)
IDENT = bytes.fromhex("8D4840D6202CC371C32CE0576098")
VELOCITY = bytes.fromhex("8D485020994409940838175B284F")
EVEN = bytes.fromhex("8D40621D58C382D690C8AC2863A7")
ODD = bytes.fromhex("8D40621D58C386435CC412692AD6")


def modes(msg):
    r = Modes()
    return r if LIB.sbd_decode_modes(msg, ctypes.byref(r)) else None


def uat_decode(data):
    r = Uat()
    return r if LIB.sbd_decode_uat(data, len(data), ctypes.byref(r)) else None


@unittest.skipUnless(LIB, "no C compiler or SBCORE_LIB")
class TestDecodeApi(unittest.TestCase):
    def test_identification(self):
        r = modes(IDENT)
        self.assertEqual((r.df, r.tc, r.icao, r.has_callsign, r.callsign), (17, 4, 0x4840D6, 1, b"KLM1023"))
        self.assertFalse(r.has_cpr or r.has_vel)

    def test_airborne_velocity(self):
        r = modes(VELOCITY)
        self.assertEqual((r.tc, r.has_vel, r.vel.gs_type, r.vel.spd, r.vel.vs), (19, 1, 1, 159.0, -832))
        self.assertAlmostEqual(r.vel.trk, 182.88, places=2)

    def test_position_and_global_cpr(self):
        even, odd = modes(EVEN), modes(ODD)
        self.assertEqual((even.has_alt, even.alt_ft, even.has_cpr, even.cpr_odd, even.surface), (1, 38000, 1, 0, 0))
        self.assertEqual(odd.cpr_odd, 1)
        lat, lon = ctypes.c_double(), ctypes.c_double()
        self.assertTrue(LIB.sbd_cpr_global(EVEN, ODD, 0.0, 1.0, ctypes.byref(lat), ctypes.byref(lon)))
        self.assertAlmostEqual(lat.value, 52.26578, places=5)
        self.assertAlmostEqual(lon.value, 3.93891, places=5)

    def test_operational_status(self):
        r = modes(sim.df17(0xABCDEF, sim.me_operational_status(nacp=9, version=2, nic_sup_a=1)))
        self.assertEqual((r.has_opstatus, r.adsb_version, r.nic_sup_a, r.nacp), (1, 2, 1, 9))

    def test_rejects(self):
        bad = bytearray(IDENT)
        bad[-1] ^= 1
        self.assertIsNone(modes(bytes(bad)))                                   # parity
        self.assertIsNone(modes(bytes.fromhex("5D4840D6A1B2C3") + bytes(7)))   # DF11
        self.assertIsNone(modes(sim.df17(0x123456, sim.me_identification("X"), ca=3, df=18)))  # DF18 CF 3
        tisb = modes(sim.df17(0x123456, sim.me_identification("TISB"), ca=2, df=18))
        self.assertEqual(tisb.addr_type, 2)

    def test_uat_payload_and_fec_block_agree_with_reference(self):
        payload = sim.uat_payload(0xA1B2C3, 33.4, -112.1, 4500, 120, 270, -500, callsign="N12345", nacp=9)
        block = uat.rs_encode(payload, 14)
        noisy = sim.corrupt(block, 3, random.Random(1))
        ref = uat.decode_mdb(payload)
        for data, errors in ((payload, 0), (block, 0), (noisy, 3)):
            r = uat_decode(data)
            self.assertEqual((r.address, r.fec_errors, r.alt_ft, r.nic), (ref.address, errors, ref.alt_ft, ref.nic))
            self.assertAlmostEqual(r.lat, ref.lat, places=6)
            self.assertAlmostEqual(r.lon, ref.lon, places=6)
            self.assertAlmostEqual(r.gs_kt, ref.gs_kt, places=6)
            self.assertEqual((r.vs_fpm, r.callsign.decode()), (ref.vs_fpm, ref.callsign))
        self.assertIsNone(uat_decode(payload[:20]))
        self.assertIsNone(uat_decode(sim.corrupt(block, 9, random.Random(2))))  # past what RS(48,34) corrects

    def test_flags_are_one(self):
        """Flags in sbdecode.h are 0 or 1 (the FFI reads them as ints): has_alt for every Gillham (Q bit 0)
        altitude of a position message, and the 25-ft one."""
        seen = set()
        for alt in range(4096):
            r = modes(sim.df17(0x4840D6, (11 << 51) | (alt << 36)))
            seen.add(r.has_alt)
        self.assertEqual(seen, {0, 1})

    def test_uat_callsign_of_spaces(self):
        """A UAT call sign of eight spaces is empty, and its trailing-space trim stops at the first character
        (under the sanitizers: no read before the array)."""
        p = sim.uat_payload(0xA1B2C3, 40.0, -100.0, 5000, 100, 90, 0, ptype=1, callsign="")
        r = uat_decode(p)
        self.assertEqual((r.has_ms, r.callsign), (1, b""))

    def test_parse_ref(self):
        lat, lon = ctypes.c_double(), ctypes.c_double()
        self.assertTrue(LIB.sb_parse_ref(b"-33.9,151.2", ctypes.byref(lat), ctypes.byref(lon)))
        self.assertEqual((lat.value, lon.value), (-33.9, 151.2))
        for bad in (b"", b"91,0", b"0,181", b"nan,0", b"1e300,0", b"1,2,3", b"1, 2", b"0x21,1"):
            self.assertFalse(LIB.sb_parse_ref(bad, ctypes.byref(lat), ctypes.byref(lon)), bad)


@unittest.skipUnless(LIB, "no C compiler or SBCORE_LIB")
class TestFeedApi(unittest.TestCase):
    """sb_feed_modes / sb_feed_uat track exactly as the Sentry datagram path does."""

    def run_both(self, items, ref=None):
        a, b = sbcore_ffi.CBridge(LIB, ref=ref), sbcore_ffi.CBridge(LIB, ref=ref)
        out_a, out_b = [], []
        for t, kind, data in items:
            if kind == "modes":
                a.feed(sim.wrap_0x21(data), "192.168.4.1", t)
                LIB.sb_feed_modes(b.buf, data, t)
            else:
                a.feed(sim.wrap_0x24(data), "192.168.4.1", t)
                LIB.sb_feed_uat(b.buf, data, len(data), t)
            if t == int(t):
                out_a += a.tick(t)
                out_b += b.tick(t)
        return out_a, out_b

    def test_same_traffic_reports(self):
        rng = random.Random(5)
        items = []
        for i in range(40):
            t = i * 0.5
            lat, lon = 33.4 + i * 0.001, -112.1
            items.append((t, "modes", sim.df17(0x4840D6, sim.me_airborne_position(lat, lon, 5000, i % 2))))
            items.append((t, "modes", sim.df17(0x4840D6, sim.me_velocity(150, 10, 300))))
            block = uat.rs_encode(sim.uat_payload(0xA1B2C3, lat, lon + 0.2, 3000, 90, 45, 0, callsign="N1"), 14)
            items.append((t, "uat", sim.corrupt(block, rng.randrange(3), rng)))
        sentry, direct = self.run_both(items, ref=(33.4, -112.1))
        self.assertTrue(sentry)
        self.assertEqual(sentry, direct)


def sbdecode_binary():
    env = os.environ.get("SBDECODE_BIN")
    if env:
        return env
    sources = ("cli/sbdecode.c", "core/sbcore.c", "core/sbdecode.c", "core/sbcore.h", "core/sbdecode.h")
    newest = max((ROOT / n).stat().st_mtime for n in sources)
    for p in (ROOT / "build" / "windows" / f"sbdecode{EXE}", ROOT / "build" / f"sbdecode{EXE}"):
        if p.exists() and p.stat().st_mtime >= newest:
            return str(p)
    cc = next((c for c in (os.environ.get("CC"), "cc", "gcc", "clang") if c and shutil.which(c)), None)
    if not cc or sys.platform == "win32":
        return None
    out = ROOT / "build" / "sbdecode"
    out.parent.mkdir(exist_ok=True)
    try:
        subprocess.run([cc, "-std=c99", "-O2", "-Icore", "-o", str(out), "cli/sbdecode.c", "core/sbcore.c", "-lm"],
                       cwd=ROOT, check=True, capture_output=True, timeout=120)
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return None
    return str(out)


SBDECODE = sbdecode_binary()


@unittest.skipUnless(SBDECODE, "no sbdecode build (set SBDECODE_BIN)")
class TestSbdecodeCli(unittest.TestCase):
    def run_cli(self, text, *args):
        p = subprocess.run([SBDECODE, *args], input=text, capture_output=True, text=True, timeout=30)
        return p.returncode, [json.loads(line) for line in p.stdout.splitlines()], p.stderr

    def test_avr_hex_and_dump978_lines(self):
        payload = sim.uat_payload(0xA1B2C3, 33.4, -112.1, 4500, 120, 270, -500, callsign="N12345")
        lines = [f"*{IDENT.hex().upper()};", f"@0123456789AB{VELOCITY.hex()};", EVEN.hex(), f"*{ODD.hex()};",
                 "*5D4840D6A1B2C3;", "garbage", f"+{payload.hex()};", f"-{payload.hex()};rs=2;ss=210;"]
        code, out, _ = self.run_cli("\n".join(lines) + "\n")
        self.assertEqual(code, 0)
        self.assertEqual([o["type"] for o in out], ["1090es"] * 4 + ["uat"])
        self.assertEqual(out[0]["callsign"], "KLM1023")
        self.assertEqual((out[1]["gs_kt"], out[1]["vs_fpm"]), (159.0, -832))
        self.assertNotIn("lat", out[2])
        self.assertEqual((out[3]["lat"], out[3]["lon"]), (52.26578, 3.938913))
        self.assertEqual((out[4]["address"], out[4]["callsign"], out[4]["alt_ft"]), ("A1B2C3", "N12345", 4500))

    def test_timestamped_replay_keeps_tracking_and_only_position_lines_get_lat(self):
        lines = []
        for i in range(60):  # 30 s at 0.5 s, about 120 kt north: past the speed check without timestamps
            ts = int(i * 0.5 * 12e6)
            pos = sim.df17(0x4840D6, sim.me_airborne_position(33.4 + i * 0.0003, -112.1, 5000, i % 2))
            vel = sim.df17(0x4840D6, sim.me_velocity(120, 0, 0))
            lines += [f"@{ts:012X}{pos.hex()};", f"@{ts + 1:012X}{vel.hex()};"]
        # a plain line first (arrival time, usually far past the 12 MHz clock) and an over-long junk line
        # ending in a valid message must not freeze the clock or be decoded
        lines = [f"*{IDENT.hex()};", "x" * 600 + f"*{VELOCITY.hex()};"] + lines
        code, out, _ = self.run_cli("\n".join(lines) + "\n")
        self.assertEqual(code, 0)
        self.assertNotIn("485020", [o["icao"] for o in out])
        positions = [o for o in out if "cpr" in o]
        self.assertTrue(all("lat" in o for o in positions[1:]), "every position after the first pair is placed")
        self.assertAlmostEqual(positions[-1]["lat"], 33.4 + 59 * 0.0003, places=3)
        self.assertFalse(any("lat" in o for o in out if "cpr" not in o))

    def test_ref_places_a_single_message(self):
        """Changed in the closure phase (open item O2): with --ref a single airborne message is no longer placed
        (docs/Command-Line.md); only an even/odd pair places a new aircraft."""
        code, out, _ = self.run_cli(EVEN.hex() + "\n", "--ref=52.2,3.9")
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 1)
        self.assertNotIn("lat", out[0])

    def test_sbs_out(self):
        payload = sim.uat_payload(0xA1B2C3, 33.4, -112.1, 4500, 120, 270, -500, callsign="N12345")
        text = "\n".join((IDENT.hex(), EVEN.hex(), ODD.hex(), f"-{payload.hex()};")) + "\n"
        p = subprocess.run([SBDECODE, "--sbs-out"], input=text, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        lines = [line.split(",") for line in p.stdout.splitlines()]   # nothing until a target is positioned
        self.assertEqual([(f[1], f[4]) for f in lines], [("3", "40621D"), ("1", "A1B2C3"), ("3", "A1B2C3"), ("4", "A1B2C3")])
        self.assertTrue(all(len(f) == 22 for f in lines))
        self.assertEqual((lines[0][11], lines[0][14], lines[0][15]), ("38000", "52.26578", "3.93891"))
        self.assertEqual((lines[1][10], lines[2][11], lines[3][12], lines[3][13], lines[3][16]),
                         ("N12345", "4500", "120", "270", "-512"))   # UAT rates come in 64 fpm steps

    def test_bad_arguments(self):
        self.assertEqual(self.run_cli("", "--ref", "91,0")[0], 2)
        self.assertEqual(self.run_cli("", "--bogus")[0], 2)
        self.assertEqual(self.run_cli("", "--help")[0], 0)


if __name__ == "__main__":
    unittest.main()
