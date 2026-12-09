#!/usr/bin/env python3
"""Listen to the Sentry's WebSocket status stream and report every field it carries.

The Sentry's own status page (http://192.168.4.1/) opens ws://192.168.4.1 and receives
JSON once a second, but shows only GPS fix, satellites, position, altitudes, NIC and
NACp. This records everything the stream sends, to find out whether CO, battery,
temperature, baro or attitude are in there too, even in compatibility mode.

Read-only: it sends nothing but the WebSocket handshake, pong replies and a close.
That is the same as having the status page open in a browser.

    python3 ws_probe.py                      # 60 s, saves ws-status.jsonl
    python3 ws_probe.py --seconds 180 --show # also print every message

Tip: hold the Sentry still for 20 s, then pitch it, then roll it, so any attitude
fields show up as changing values in the summary.
Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import errno
import json
import math
import os
import re
import select
import socket
import struct
import sys
import threading
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MESSAGE_LIMIT = 1024 * 1024           # per message, fragments included; the same limits as Android
RECORDING_LIMIT = 32 * 1024 * 1024    # per recording file
INTERESTING = re.compile(r"co|carbon|batt|volt|charg|temp|pitch|roll|bank|yaw|head|ahrs|att|"
                         r"press|baro|accel|gyro|mag|alarm|power|slip|turn|g_?load", re.I)


class WSError(Exception):
    pass


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise WSError("connection closed")
        buf += chunk
    return buf


def _send_frame(sock: socket.socket, opcode: int, payload: bytes = b"") -> None:
    """Client frames must be masked."""
    mask = os.urandom(4)
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
    sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


HANDSHAKE_LIMIT_S = 10.0  # the whole handshake, however slowly its bytes arrive; the same limit as Android
STEP_S = .5  # longest wait between cancellation checks while connecting or reading the handshake
# Non-blocking connect results that mean "still connecting" (WSAEWOULDBLOCK on Windows).
IN_PROGRESS = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN, errno.EALREADY, getattr(errno, "WSAEWOULDBLOCK", -1)}


def connect(host: str, port: int = 80, path: str = "/", timeout: float = 5.0,
            cancelled=lambda: False) -> tuple[socket.socket, bytes]:
    """Open the WebSocket. Returns the socket and any frame bytes that arrived with the handshake.
    cancelled is checked at least every STEP_S; once it is true, nothing more is sent."""
    deadline = time.monotonic() + timeout
    failure = None
    # Each resolved address in turn, as socket.create_connection does, within one overall deadline.
    for family, kind, proto, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        try:
            sock = _connect_one(family, kind, proto, address, deadline, cancelled)
        except (socket.timeout, WSError):
            raise
        except OSError as error:
            failure = error
            continue
        try:
            sock.settimeout(STEP_S)
            return sock, _handshake(sock, host, path, cancelled)
        except BaseException:
            sock.close()
            raise
    raise failure or OSError(f"{host} has no address")


def _connect_one(family, kind, proto, address, deadline, cancelled) -> socket.socket:
    """One connection attempt, polled in steps: a slow SYN-ACK still completes within the timeout."""
    sock = socket.socket(family, kind, proto)
    try:
        sock.setblocking(False)
        error = sock.connect_ex(address)
        # An immediate failure (Linux reports ENETUNREACH here, then a clean SO_ERROR) is final for this address.
        if error not in IN_PROGRESS and error not in (0, errno.EISCONN):
            raise OSError(error, os.strerror(error))
        while error not in (0, errno.EISCONN):
            if cancelled():
                raise WSError("cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("timed out")
            _, writable, failed = select.select([], [sock], [sock], min(STEP_S, remaining))
            if writable or failed:
                error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if error:
                    raise OSError(error, os.strerror(error))
        return sock
    except BaseException:
        sock.close()
        raise


def _handshake(sock: socket.socket, host: str, path: str, cancelled=lambda: False) -> bytes:
    key = base64.b64encode(os.urandom(16)).decode()
    req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: http://{host}\r\n\r\n")
    if cancelled():
        raise WSError("cancelled")
    sock.sendall(req.encode())
    resp = b""
    deadline = time.monotonic() + HANDSHAKE_LIMIT_S
    while b"\r\n\r\n" not in resp:
        if cancelled():
            raise WSError("cancelled")
        if time.monotonic() > deadline:
            raise WSError(f"handshake took longer than {HANDSHAKE_LIMIT_S:.0f} s")
        try:
            chunk = sock.recv(1024)
        except socket.timeout:
            continue
        if not chunk:
            raise WSError(f"closed during handshake, got: {resp[:300]!r}")
        resp += chunk
        if len(resp) > 16384:
            raise WSError("handshake response too large")
    head, _, rest = resp.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    if " 101 " not in lines[0] + " ":
        raise WSError("handshake refused:\n  " + "\n  ".join(lines))
    want = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    headers = {l.split(":", 1)[0].strip().lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
    if headers.get("sec-websocket-accept") != want:
        raise WSError("bad Sec-WebSocket-Accept from server")
    return rest


class Reader:
    """Frame reader. Only whole frames are consumed from the buffer, and fragment state
    lives on the object, so a socket timeout at any point loses nothing."""

    def __init__(self, sock: socket.socket, pending: bytes = b"", cancelled=lambda: False):
        self.sock = sock
        self.buf = pending
        self.cancelled = cancelled  # checked per frame and per read: pings or a trickled frame never hold it
        self.parts: list[bytes] = []
        self.first_op: int | None = None

    def _fill(self, n: int) -> None:
        while len(self.buf) < n:
            if self.cancelled():
                raise WSError("cancelled")
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WSError("connection closed")
            self.buf += chunk

    def _frame(self) -> tuple[bool, int, bytes]:
        self._fill(2)
        b0, b1 = self.buf[0], self.buf[1]
        n, hl = b1 & 0x7F, 2
        if n == 126:
            self._fill(4)
            n, hl = struct.unpack_from("!H", self.buf, 2)[0], 4
        elif n == 127:
            self._fill(10)
            n, hl = struct.unpack_from("!Q", self.buf, 2)[0], 10
        if n + sum(map(len, self.parts)) > MESSAGE_LIMIT:
            raise WSError(f"WebSocket message exceeds {MESSAGE_LIMIT // (1024 * 1024)} MiB")
        ml = 4 if b1 & 0x80 else 0
        self._fill(hl + ml + n)
        mask = self.buf[hl:hl + ml]
        data = self.buf[hl + ml:hl + ml + n]
        self.buf = self.buf[hl + ml + n:]
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return bool(b0 & 0x80), b0 & 0x0F, data

    def message(self) -> tuple[int, bytes] | None:
        """Next complete data message as (opcode, payload); None when the server closes or the
        reader is cancelled."""
        while True:
            if self.cancelled():
                return None
            fin, op, data = self._frame()
            if op == 0x9:              # ping
                if not self.cancelled():
                    _send_frame(self.sock, 0xA, data)
                continue
            if op == 0xA:              # pong
                continue
            if op == 0x8:              # close
                try:
                    _send_frame(self.sock, 0x8, data[:2])
                except OSError:
                    pass
                return None
            if op in (0x1, 0x2):
                self.first_op, self.parts = op, [data]
            elif op == 0x0 and self.first_op is not None:
                self.parts.append(data)
            if fin and self.first_op is not None:
                out = (self.first_op, b"".join(self.parts))
                self.first_op, self.parts = None, []
                return out


def flatten(obj, prefix: str = "") -> dict:
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.update(flatten(v, f"{prefix}[{i}]"))
    else:
        out[prefix] = obj
    return out


# Sensor values the bridge shows from the Sentry's /stats WebSocket: config/sensors.json, which Android
# and iOS read too (tests/data/stats-cases.json checks all three). Matched on the end of the flattened
# path, so the nesting may change; the first listed suffix with a plausible raw number (low..high) wins,
# then it is multiplied by the optional scale and rounded half up to digits.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "sensors.json"), encoding="utf-8") as _table:
    SENSORS = json.load(_table)


def sensor_values(obj) -> dict:
    """Plausible readings in a /stats message, by sensor name; absent ones are left out."""
    flat = {key.lower(): value for key, value in flatten(obj).items()}
    out = {}
    for sensor in SENSORS:
        low, high, digits = sensor["low"], sensor["high"], sensor["digits"]
        for suffix in sensor["suffixes"]:
            found = [v for k, v in flat.items() if (k == suffix or k.endswith("." + suffix))
                     and isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high]
            if found:
                scale = 10 ** digits  # half up, as Android and iOS round
                value = math.floor(found[0] * sensor.get("scale", 1) * scale + .5)
                out[sensor["name"]] = value / scale if digits else int(value)
                break
    return out


class SensorHistory:
    """Battery, CO and temperature over a run, one point a minute: the last battery and temperature reading and
    the highest CO in that minute, null for a minute without one. Android (NativeDiagnostics.kt) and iOS
    (ReceiverReadings.swift) keep the same; tests/data/history-cases.json checks all three."""
    STEP = 60
    NAMES = ("batteryPercent", "coPpm", "temperatureC")

    def __init__(self, max_points=600):   # 10 hours
        self.max, self.first, self.points = max_points, 0, []
        self.lock = threading.Lock()   # the reader thread adds while status requests read

    def add(self, t, values):
        """t: seconds since the run started; values: sensor_values()."""
        with self.lock:
            self._add(int(t // self.STEP), values)

    def _add(self, minute, values):
        last = self.first + len(self.points) - 1
        if self.points and minute < last:
            return
        if not self.points or minute - last >= self.max:   # a gap this long has nothing worth keeping
            self.first, self.points = minute, [{}]
        self.points += [{} for _ in range(minute - (self.first + len(self.points) - 1))]
        point = self.points[-1]
        for name in self.NAMES:
            if values.get(name) is not None:
                point[name] = max(point.get(name, values[name]), values[name]) if name == "coPpm" else values[name]
        del self.points[:-self.max]
        self.first = minute - len(self.points) + 1

    def json(self):
        with self.lock:
            return {"step": self.STEP, "first": self.first, **{name: [p.get(name) for p in self.points] for name in self.NAMES}}


class Summary:
    def __init__(self):
        self.fields: dict[str, dict] = {}
        self.messages = 0
        self.non_json = 0

    def add(self, flat: dict) -> None:
        self.messages += 1
        for k, v in flat.items():
            f = self.fields.setdefault(k, {"n": 0, "first": v, "last": v, "min": None, "max": None,
                                           "values": set(), "type": type(v).__name__})
            f["n"] += 1
            f["last"] = v
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                f["min"] = v if f["min"] is None else min(f["min"], v)
                f["max"] = v if f["max"] is None else max(f["max"], v)
            if len(f["values"]) < 1000:
                f["values"].add(json.dumps(v))

    def report(self) -> str:
        lines = [f"messages: {self.messages}   non-JSON: {self.non_json}   distinct fields: {len(self.fields)}", ""]
        lines.append(f"{'field':40} {'type':6} {'n':>5} {'distinct':>8}  first -> last   [min .. max]")
        for k in sorted(self.fields):
            f = self.fields[k]
            rng = f"  [{f['min']} .. {f['max']}]" if f["min"] is not None else ""
            flag = "  <==" if INTERESTING.search(k) else ""
            lines.append(f"{k:40} {f['type']:6} {f['n']:5d} {len(f['values']):8d}  "
                         f"{json.dumps(f['first'])} -> {json.dumps(f['last'])}{rng}{flag}")
        lines.append("")
        lines.append("<== marks names that look like CO, battery, temperature, baro or attitude.")
        lines.append("Fields with 'distinct' > 1 changed during the run.")
        return "\n".join(lines)


def collect(host: str, port: int, path: str, seconds: float, out_path: str | None = None,
            show: bool = False) -> Summary:
    sock, pending = connect(host, port, path)
    sock.settimeout(1.0)
    reader = Reader(sock, pending)
    summ = Summary()
    out = open(out_path, "w") if out_path else None
    end = time.monotonic() + seconds
    recorded = 0
    try:
        while time.monotonic() < end:
            try:
                msg = reader.message()
            except socket.timeout:
                continue
            if msg is None:
                print("server closed the connection", file=sys.stderr)
                break
            op, data = msg
            t = time.time()
            try:
                obj = json.loads(data.decode("utf-8"))
                summ.add(flatten(obj))
                rec = {"t": round(t, 3), "json": obj}
            except (UnicodeDecodeError, ValueError):
                summ.non_json += 1
                rec = {"t": round(t, 3), "op": op, "hex": data.hex()}
            if out:
                row = json.dumps(rec) + "\n"
                recorded += len(row)
                if recorded > RECORDING_LIMIT:
                    raise WSError(f"WebSocket recording reached {RECORDING_LIMIT // (1024 * 1024)} MiB")
                out.write(row)
                out.flush()
            if show:
                print(json.dumps(rec))
    finally:
        try:
            _send_frame(sock, 0x8, struct.pack("!H", 1000))
        except OSError:
            pass
        sock.close()
        if out:
            out.close()
    return summ


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="192.168.4.1")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--path", default="/")
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("-o", "--out", default="ws-status.jsonl")
    ap.add_argument("--report", default="ws-report.txt")
    ap.add_argument("--show", action="store_true", help="print every message as it arrives")
    a = ap.parse_args(argv)
    print(f"Listening to ws://{a.host}:{a.port}{a.path} for {a.seconds:.0f} s ...", file=sys.stderr)
    try:
        summ = collect(a.host, a.port, a.path, a.seconds, a.out, a.show)
    except (OSError, WSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    rep = summ.report()
    print(rep)
    if a.report:
        with open(a.report, "w") as f:
            f.write(rep + "\n")
        print(f"\nSaved {a.out} and {a.report}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
