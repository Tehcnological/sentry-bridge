"""Drivers for the production code under test, and runners for the independent oracles.

Drivers (production side): the Python bridge, the C core through tests/sbcore_ffi.py, and the C decoder entry
points declared in core/sbdecode.h. Drivers only call production code; they never compute expected values.

Oracles (independent side): dump978 (UAT), pyModeS (1090ES), reedsolo (Reed-Solomon), and the ICD-based
GDL90 reader in verification/independent/. Expected values in verification tests come only from these, from
the cited specification vectors in verification/vectors/, or from verification/requirements.json.
"""
import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "verification"))

import sbcore_ffi  # noqa: E402  (driver for the production C library)
from independent import gdl90_reader  # noqa: E402
from oracles.dump978 import build as dump978_build  # noqa: E402

SENTRY = "192.168.4.1"
VECTORS = ROOT / "verification" / "vectors"


def vectors(name):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ production C decoder (core/sbdecode.h)
class SbdVelocity(ctypes.Structure):
    _fields_ = [("has_spd", ctypes.c_int), ("spd", ctypes.c_double), ("has_trk", ctypes.c_int),
                ("trk", ctypes.c_double), ("has_vs", ctypes.c_int), ("vs", ctypes.c_int32),
                ("gs_type", ctypes.c_int), ("tas", ctypes.c_int)]


class SbdUat(ctypes.Structure):
    _fields_ = ([(n, ctypes.c_int) for n in ("payload_type", "qualifier", "fec_errors")]
                + [("address", ctypes.c_uint32), ("has_pos", ctypes.c_int), ("lat", ctypes.c_double),
                   ("lon", ctypes.c_double)]
                + [(n, ctypes.c_int) for n in ("has_alt", "alt_geo", "has_alt2")]
                + [("alt_ft", ctypes.c_int32), ("alt2_ft", ctypes.c_int32)]
                + [(n, ctypes.c_int) for n in ("nic", "airground", "has_gs", "has_trk", "has_vs", "track_type")]
                + [("gs_kt", ctypes.c_double), ("track_deg", ctypes.c_double), ("vs_fpm", ctypes.c_int32)]
                + [(n, ctypes.c_int) for n in ("has_ms", "emitter", "emergency", "nacp", "callsign_is_flight_id")]
                + [("callsign", ctypes.c_char * 9)])


class SbdModes(ctypes.Structure):
    _fields_ = ([("df", ctypes.c_int), ("tc", ctypes.c_int), ("icao", ctypes.c_uint32), ("addr_type", ctypes.c_int),
                 ("has_callsign", ctypes.c_int), ("callsign", ctypes.c_char * 9), ("emitter", ctypes.c_int),
                 ("has_alt", ctypes.c_int), ("alt_ft", ctypes.c_int32), ("has_cpr", ctypes.c_int),
                 ("surface", ctypes.c_int), ("cpr_odd", ctypes.c_int), ("has_vel", ctypes.c_int),
                 ("vel", SbdVelocity)]
                + [(n, ctypes.c_int) for n in ("has_opstatus", "adsb_version", "nic_sup_a", "nacp")])


_LIB = None


def lib():
    """The production C core (SBCORE_LIB, or built by tests/sbcore_ffi.py). Missing is an error, not a skip."""
    global _LIB
    if _LIB is None:
        _LIB = sbcore_ffi.load()
        if _LIB is None:
            raise RuntimeError("the C core is required: set SBCORE_LIB or install a C compiler")
        _LIB.sbd_decode_uat.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(SbdUat)]
        _LIB.sbd_decode_uat.restype = ctypes.c_int
        _LIB.sbd_decode_modes.argtypes = [ctypes.c_char_p, ctypes.POINTER(SbdModes)]
        _LIB.sbd_decode_modes.restype = ctypes.c_int
    return _LIB


def c_decode_uat(payload: bytes):
    r = SbdUat()
    return r if lib().sbd_decode_uat(payload, len(payload), ctypes.byref(r)) else None


def c_decode_modes(msg: bytes):
    r = SbdModes()
    return r if lib().sbd_decode_modes(msg, ctypes.byref(r)) else None


# ------------------------------------------------------------------ bridges (Python reference and C core)
def python_bridge(**kw):
    import bridge
    return bridge.Bridge(sentry_ip=SENTRY, log=lambda message: None, **kw)


def c_bridge(**kw):
    return sbcore_ffi.CBridge(lib(), sentry_ip=SENTRY, **kw)


def both_bridges(**kw):
    return {"python": python_bridge(**kw), "c": c_bridge(**kw)}


def reports(frames):
    """Decode a bridge's output frames with the independent ICD reader: every frame must pass its checks."""
    out = []
    for frame in frames:
        for msg in gdl90_reader.messages(frame):
            if msg[0] in (10, 20):
                out.append(gdl90_reader.report(msg))
    return out


# ------------------------------------------------------------------ Sentry transport (docs/Sentry-Protocol.md)
def uat_block(payload: bytes) -> bytes:
    """Append Reed-Solomon parity with reedsolo (independent): RS(48,34) for long, RS(30,18) for basic."""
    import reedsolo
    nroots = 14 if len(payload) == 34 else 12
    return bytes(reedsolo.RSCodec(nroots, fcr=120, prim=0x187, generator=2, c_exp=8).encode(payload))


def sentry_uat_datagram(payload: bytes) -> bytes:
    """uAvionix message 0x24: ID, 3-byte time of reception (0xFFFFFF = not valid), the FEC block; framed per ICD."""
    return gdl90_reader.stuff(b"\x24\xff\xff\xff" + uat_block(payload))


def sentry_modes_datagram(msg14: bytes) -> bytes:
    """uAvionix message 0x21: ID, 3-byte time of reception, the 14-byte DF17/18 message; framed per ICD."""
    return gdl90_reader.stuff(b"\x21\xff\xff\xff" + msg14)


# ------------------------------------------------------------------ dump978 oracle
def dump978(payloads):
    """Decode UAT payloads with the pinned dump978 decoder. Returns one dict per payload, in order."""
    exe = dump978_build.build()
    text = "".join(p.hex() + "\n" for p in payloads)
    out = subprocess.run([str(exe)], input=text, capture_output=True, text=True, check=True).stdout
    rows = [json.loads(line) for line in out.splitlines()]
    if len(rows) != len(payloads) or any("error" in r for r in rows):
        raise RuntimeError("dump978 oracle did not decode every payload")
    return rows


def dump978_sample_payloads():
    """Real downlink payloads recorded by dump978's author (sample-data.txt.gz at the pinned commit)."""
    import gzip
    path = dump978_build.fetch() / "sample-data.txt.gz"
    out = []
    for line in gzip.decompress(path.read_bytes()).decode().splitlines():
        if line.startswith("-"):
            out.append(bytes.fromhex(line[1:].split(";")[0]))
    return out


def env_report():
    return {k: os.environ.get(k) for k in ("SBCORE_LIB", "SB_ORACLE_CACHE")}
