"""Target table: admission and eviction (SPECIFICATION-DECISIONS.md section 7), both bridges.

Requirements. Section 7 (recorded from the design, proposed): the table holds SB_MAX_TARGETS targets (core/sbcore.h:
1024, 256 in microcontroller builds; the Python bridge 1024); a target silent for more than 60 s is removed. A
message from an address not in the table:
1. takes a free slot, the lowest;
2. otherwise evicts a victim, the first rule that applies, ties to the lowest slot:
   a. a target not being reported (lost; stale beyond the output staleness; never positioned and first heard more
      than 10 s ago), the one heard least recently;
   b. when more than 32 targets are acquiring (first heard under 10 s ago, no position), the acquiring target first
      heard earliest;
   c. a positioned, reported target: the one farthest from the reference (ownship or --ref); without a reference,
      the one heard least recently;
   d. an acquiring target (32 or fewer acquiring), the one first heard earliest;
3. when the 2b victim was first heard under 2 s ago the newcomer is refused instead, unless its own message places
   it at once (UAT only since the closure phase, open items O1 and O2; before: 1090ES airborne within 60 NM of the
   reference, surface under 40 NM); after a
   refusal, newcomers that cannot be placed at once are refused without a scan until that victim has had its 2 s.
Section 4: a target is reported while its last position is at most the output staleness (--stale, 15 s) old.
Section 2: the eviction reference is the Sentry's fix with NIC 1 to 11, used while no older than 10 s (exactly 10 s
used, section 6), else --ref. Section 6: "under", "more than" and "beyond" exclude the limit, "within" includes it;
distance is haversine on a 3440.065 NM sphere (verification/independent/p4a_boundary.py).

Observation, public behaviour only: GDL90 traffic reports (independent ICD reader); table slots through sb_target_at
(C, read with the sb_target layout of core/sbcore.h); and, for an entry that is not being reported, a probe: a fresh
position for its address (a 1090ES even/odd pair, or a UAT Basic payload, which carries no call sign). It is
reported with the call sign the address sent earlier only if the entry survived (section 4: an entry keeps its call
sign); an evicted address comes back as a new entry without one, or is not admitted at all. Probes expected to find
a surviving entry run first and change nothing; at most one probe per run expects an evicted entry, and it runs last.

Implementations: the Python bridge (1024 targets), the C core (1024, SBCORE_LIB) and its 256-target build
(SBCORE256_LIB). Every scenario fills the table from empty in time order, so the expected slot of every target
follows from rule 1; expected outcomes are computed here from the rules, never taken from a run. Slot order is not
an observable or documented notion of the Python bridge, so tie-breaking (lowest slot) is checked on the C core only.
"""
import ctypes
import math
import unittest
from dataclasses import dataclass
from functools import lru_cache

import harness
import p4c_common as pc
import sbcore_ffi
import test_features as tf
from independent import adsb_builder as adsb
from independent import p4a_boundary as pb

STALE = 15.0          # section 4, output staleness default (--stale)
EXPIRE = 60.0         # section 4 and 7, removal after more than 60 s of silence
OWN_AGE = 10.0        # section 2 and 6, ownship fix used while no older than 10 s
AIR_NM = 60.0         # section 6, single-message airborne placement (within)
SURF_NM = 40.0        # section 6, single-message surface placement (under)

REF = (33.5, -112.0)
NEAR = pb.offset(REF, 0.0, 2.0)          # fillers
PROBE = pb.offset(REF, 0.0, 3.0)         # where an entry that never had a position is probed
X_POS = pb.offset(REF, 0.0, 1.0)
X2_POS = pb.offset(REF, 90.0, 1.0)
MID = pb.offset(REF, 180.0, 10.0)
FAR = pb.offset(REF, 90.0, 50.0)
NEW_POS = pb.offset(REF, 270.0, 3.0)

FILL, ACQ = 0xF00000, 0xC00000
X, X1, X2, X3, F, L, P0, S, Y = 0xA00001, 0xA00011, 0xA00012, 0xA00013, 0xA000F0, 0xA000E0, 0xA000D0, 0xA000C0, 0xA000B0
NEW, NEW2 = 0xB00001, 0xB00002
FREE = "free slot"
IMPLS = ("python", "c256", "c1024")
C_IMPLS = ("c256", "c1024")


def before(t):
    return math.nextafter(t, -math.inf)


def after(t):
    return math.nextafter(t, math.inf)


def callsign(addr):
    return f"T{addr:06X}"


def hx(addr):
    return None if addr is None else f"{addr:06X}"


# ------------------------------------------------------------------ inputs (independent builders, cached)
@lru_cache(maxsize=None)
def dg_pair(addr, pos):
    return tuple(harness.sentry_modes_datagram(adsb.df17(addr, adsb.airborne_position_me(pos[0], pos[1], 5000, odd)))
                 for odd in (0, 1))


@lru_cache(maxsize=None)
def dg_ident(addr):
    return harness.sentry_modes_datagram(adsb.df17(addr, adsb.identification_me(4, 0, callsign(addr))))


@lru_cache(maxsize=None)
def dg_uat(addr, pos, basic=False):
    if basic:
        return pc.uat(addr, pos[0], pos[1], mdb_type=0, long=False)
    return pc.uat(addr, pos[0], pos[1], callsign=callsign(addr))


def dg_airborne(addr, codes, odd):
    return harness.sentry_modes_datagram(pb.airborne_msg(addr, *codes, odd))


def dg_surface(addr, codes, odd):
    """Surface position (type code 7, 12 kt, track 90 degrees) from raw CPR codes; field layout as adsb_builder."""
    me = 7 << 51 | adsb.movement_code(12.0) << 44 | 1 << 43 | 32 << 36 | odd << 34 | codes[0] << 17 | codes[1]
    return harness.sentry_modes_datagram(adsb.df17(addr, me.to_bytes(7, "big")))


@dataclass
class Newcomer:
    addr: int
    data: bytes
    kind: str                 # "uat" or "1090" (how a probe reaches it)
    pos: tuple = None         # where its own message places it; None when it cannot be placed at once


def nc_ident(addr=NEW):
    return Newcomer(addr, dg_ident(addr), "1090")


def nc_even(addr=NEW, pos=NEW_POS):
    """One even airborne position: it does not place the newcomer (O2), but tells a full table with a reference
    how far it is (section 7, rule 4). Its identification follows in the same datagram, so a probe can name it."""
    return Newcomer(addr, dg_pair(addr, pos)[0] + dg_ident(addr), "1090")


def nc_uat(addr=NEW, pos=NEW_POS):
    return Newcomer(addr, dg_uat(addr, pos), "uat", pos)


# ------------------------------------------------------------------ driver: the C table through the public header
class Target(ctypes.Structure):
    """sb_target as declared in core/sbcore.h (public header)."""
    _fields_ = ([(n, ctypes.c_uint8) for n in (
        "used", "addr_type", "emitter", "nic", "nacp", "emergency", "track_type", "uat", "airborne", "spd_type",
        "has_pos", "has_alt", "has_gs", "has_trk", "has_vs", "has_even", "has_odd", "lost")]
        + [("icao", ctypes.c_uint32), ("callsign", ctypes.c_char * 9)]
        + [(n, ctypes.c_double) for n in ("lat", "lon", "pos_t", "last_seen", "alt_t", "first_seen", "ref_nm")]
        + [("ref_gen", ctypes.c_uint32), ("pos_hb", ctypes.c_uint32), ("alt_ft", ctypes.c_int32),
           ("vs_fpm", ctypes.c_int32), ("gs_kt", ctypes.c_double), ("track_deg", ctypes.c_double)]
        + [(n, ctypes.c_double) for n in ("gs_t", "trk_t", "vs_t")]
        + [("adsb_version", ctypes.c_int8), ("nic_sup_a", ctypes.c_uint8), ("even", ctypes.c_uint8 * 14),
           ("odd", ctypes.c_uint8 * 14), ("even_t", ctypes.c_double), ("odd_t", ctypes.c_double),
           ("msgs", ctypes.c_uint32), ("ghost_hits", ctypes.c_uint16), ("ghost_reported", ctypes.c_uint8),
           ("called", ctypes.c_uint8), ("nic_sup_c", ctypes.c_uint8), ("nic_sup_b", ctypes.c_uint8),
           ("sure", ctypes.c_uint8)])   # nic_sup_c: added after the closure
                                                                            # phase (O5), following the header


_LIBS = {}


def clib(size):
    if size not in _LIBS:
        lib = harness.lib() if size == 1024 else sbcore_ffi.load(256)
        if lib is None:
            raise RuntimeError("the 256-target C core is required: set SBCORE256_LIB")
        _LIBS[size] = lib
    return _LIBS[size]


# ------------------------------------------------------------------ rig: one bridge plus the expected table
class Rig:
    """A bridge and the table the requirements predict. Inputs are queued with their times and run in time order
    (section 6: time is monotonic). The model: slot of each address (rule 1), last heard, last accepted position,
    lost; reported = positioned, not lost, position at most stale_s old (section 4)."""

    def __init__(self, impl, **kw):
        self.impl, self.c = impl, impl != "python"
        self.stale = kw.get("stale_s", STALE)
        if self.c:
            self.n = 256 if impl == "c256" else 1024
            self.b = sbcore_ffi.CBridge(clib(self.n), sentry_ip=harness.SENTRY, **kw)
        else:
            self.n = 1024
            self.b = harness.python_bridge(**kw)
        self.slotmap, self.heard, self.pos_t, self.lost, self.kind, self.where = [], {}, {}, set(), {}, {}
        self.fillers, self.queue = [], []

    # ---- queued inputs
    def at(self, t, fn):
        self.queue.append((t, len(self.queue), fn))

    def run(self):
        for t, _, fn in sorted(self.queue, key=lambda e: e[:2]):
            fn(t)
        self.queue = []

    def _admit(self, addr):
        if addr in self.slotmap:
            return
        if None in self.slotmap:
            self.slotmap[self.slotmap.index(None)] = addr
        else:
            assert len(self.slotmap) < self.n, "the setup overfills the table"
            self.slotmap.append(addr)

    def _msg(self, t, addr, kind, data, pos=None, lost=False):
        self._admit(addr)
        self.kind[addr], self.heard[addr] = kind, t
        if lost:
            self.lost.add(addr)
        elif pos is not None:
            self.pos_t[addr], self.where[addr] = t, pos
            self.lost.discard(addr)
        for d in data:
            self.b.feed(d, harness.SENTRY, t)

    def uat(self, addr, pos, t):
        self.at(t, lambda t, a=addr, p=pos: self._msg(t, a, "uat", [dg_uat(a, p)], p))

    def jump(self, addr, t, nm=30.0):
        """A 1090ES pair nm from the last accepted position about 1 s later: implausible (section 3), so the target
        is lost (core/sbcore.h sb_target.lost; built as in test_p4_feeds and test_p4_flightlog)."""
        self.at(t, lambda t, a=addr: self._msg(t, a, "1090", dg_pair(a, pb.offset(self.where[a], 0.0, nm)),
                                                lost=True))

    def lost_target(self, addr, pos, t):
        """Identification at t - 1.5, a position at t - 1, the implausible pair at t."""
        self.ident(addr, t - 1.5)
        self.pair(addr, pos, t - 1)
        self.jump(addr, t)

    def pair(self, addr, pos, t):
        self.at(t, lambda t, a=addr, p=pos: self._msg(t, a, "1090", dg_pair(a, p), p))

    def ident(self, addr, t):
        self.at(t, lambda t, a=addr: self._msg(t, a, "1090", [dg_ident(a)]))

    def fill(self, t, count, pos=NEAR):
        start = len(self.fillers)
        self.fillers += [FILL + start + i for i in range(count)]
        for i in range(count):
            self.pair(FILL + start + i, pos, t)

    def refill(self, t, skip=()):
        for a in self.fillers:
            if a not in skip:
                self.at(t, lambda t, a=a: self._msg(t, a, "1090", dg_pair(a, self.where[a]), self.where[a]))

    def own(self, pos, t, nic=8):
        self.at(t, lambda t: self.b.feed(tf.ownship(lat=pos[0], lon=pos[1], nic=nic), harness.SENTRY, t))

    def tick_at(self, t):
        self.at(t, lambda t: self.tick(t))

    # ---- observation
    def tick(self, t):
        for a in [a for a in self.slotmap if a is not None and t - self.heard[a] > EXPIRE]:
            self.slotmap[self.slotmap.index(a)] = None
            self._forget(a)
        return {r.address: r.callsign for r in harness.reports(self.b.tick(t)) if r.message_id == 20}

    def _forget(self, addr):
        for d in (self.heard, self.pos_t):     # where stays: a later probe sends the same position
            d.pop(addr, None)
        self.lost.discard(addr)

    def expected(self, t):
        return {a for a in self.slotmap if a in self.pos_t and a not in self.lost and t - self.pos_t[a] <= self.stale}

    def slots(self):
        lib, out = self.b.lib, []
        for i in range(self.n):
            p = lib.sb_target_at(self.b.buf, i)
            e = Target.from_address(p)
            out.append(e.icao if e.used else None)
        return out

    def check_layout(self):
        """The driver reads sb_target with the header's layout: slot stride and table size."""
        lib = self.b.lib
        return (lib.sb_target_at(self.b.buf, 1) - lib.sb_target_at(self.b.buf, 0) == ctypes.sizeof(Target)
                and not lib.sb_target_at(self.b.buf, self.n) and lib.sb_target_at(self.b.buf, self.n - 1))

    def compare(self, label, t):
        out = []
        got, want = set(self.tick(t)), self.expected(t)
        if got != want:
            out.append((self.impl, label, t, "reported: missing", sorted(map(hx, want - got)),
                        "extra", sorted(map(hx, got - want))))
        if self.c:
            have, want_s = self.slots(), self.slotmap + [None] * (self.n - len(self.slotmap))
            diff = [(i, hx(want_s[i]), hx(have[i])) for i in range(self.n) if have[i] != want_s[i]]
            if diff:
                out.append((self.impl, label, t, "slots (slot, expected, got)", diff[:6]))
        return out

    def event(self, t, nc, victim):
        """A newcomer at t. victim: the address expected to be evicted, FREE for a free slot, None when the
        newcomer is expected to be refused. Checks reports and slots before and after."""
        self.kind[nc.addr] = nc.kind
        out = self.compare("before", t)
        self.b.feed(nc.data, harness.SENTRY, t)
        if victim is not None:
            if victim == FREE:
                self._admit(nc.addr)
            else:
                self.slotmap[self.slotmap.index(victim)] = nc.addr
                self._forget(victim)
            self.heard[nc.addr] = t
            if nc.pos is not None:
                self.pos_t[nc.addr], self.where[nc.addr] = t, nc.pos
        return out + self.compare("after", t)

    def probe(self, addr, t):
        if self.kind[addr] == "uat":
            data = [dg_uat(addr, self.where[addr], basic=True)]
        else:
            data = list(dg_pair(addr, self.where.get(addr, PROBE)))
        for d in data:
            self.b.feed(d, harness.SENTRY, t)
        return self.tick(t).get(addr) == callsign(addr)

    def probes(self, t, checks):
        """checks: [(address, expected to have survived)]. Survivors first; at most one expected gone."""
        assert sum(not keep for _, keep in checks) <= 1
        out = []
        for k, (addr, keep) in enumerate(sorted(checks, key=lambda c: not c[1])):
            if self.probe(addr, t + 0.25 * (k + 1)) != keep:
                out.append((self.impl, "probe", hx(addr), "expected to survive" if keep else "expected evicted"))
        return out


def full(rig):
    """The setup filled the table exactly."""
    assert len(rig.slotmap) == rig.n and None not in rig.slotmap, (rig.impl, len(rig.slotmap))


# ------------------------------------------------------------------ checks
class TestDriver(unittest.TestCase):
    def test_c_table_layout_matches_header(self):
        for impl in C_IMPLS:
            self.assertTrue(Rig(impl).check_layout(), impl)


class TestFreeSlot(unittest.TestCase):
    """Rule 1: a newcomer takes a free slot, the lowest, and evicts nobody. One free slot vs none (L is heard least
    recently, no reference: with no free slot rule 2c evicts L). Slots follow admission order from empty (C)."""

    def test_one_free_slot_vs_full(self):
        bad = []
        for impl in IMPLS:
            for free in (True, False):
                rig = Rig(impl)
                rig.pair(L, MID, 1000.0)
                rig.fill(1001.0, rig.n - 1 - int(free))
                rig.run()
                bad += rig.event(1002.0, nc_uat(), FREE if free else L)
        self.assertEqual(bad, [])

    def test_lowest_freed_slot(self):
        """Slots 3 and 7 freed by removal (silent more than 60 s, then a tick): newcomers take 3, then 7 (C); in
        both bridges nobody else is evicted."""
        bad = []
        for impl in IMPLS:
            rig = Rig(impl)
            rig.fill(1000.0, rig.n)
            rig.refill(1050.0, skip=(FILL + 3, FILL + 7))
            rig.tick_at(1060.5)
            rig.run()
            bad += rig.event(1061.0, nc_uat(NEW, NEW_POS), FREE)
            bad += rig.event(1061.0, nc_uat(NEW2, X_POS), FREE)
        self.assertEqual(bad, [])


class TestRemoval(unittest.TestCase):
    """Sections 4 and 7: removed after more than 60 s of silence (the bridges expire targets when they tick):
    kept at 60 s less one ulp and at exactly 60 s, removed one ulp later. C: the slot; both: the call sign."""

    def test_sixty_seconds(self):
        bad = []
        for t in (before(1060.0), 1060.0, after(1060.0)):
            for impl in IMPLS:
                rig = Rig(impl)
                rig.uat(X, X_POS, 1000.0)
                rig.run()
                bad += rig.compare("tick", t)          # the model removes X only when t - 1000 > 60
                if rig.probe(X, t) != (t - 1000.0 <= EXPIRE):
                    bad.append((impl, t - 1000.0, "identity"))
        self.assertEqual(bad, [])


class TestNotReported(unittest.TestCase):
    """Rule 2a, each cause on its own, against rule 2c (with --ref: F at 50 NM is the farthest reported target).
    X is 1 NM from the reference; it is the victim only when it is not being reported."""

    def run_a(self, build, victim, keep, t):
        bad = []
        for impl in IMPLS:
            rig = Rig(impl, **build.kw)
            build(rig, t)
            rig.run()
            full(rig)
            bad += rig.event(t, nc_uat(), victim)
            bad += rig.probes(t, [(a, True) for a in keep] + ([(victim, False)] if victim in (X, X1, X2, X3) else []))
        return bad

    def test_stale_beyond_output_staleness(self):
        """X's last position at 1000: reported at age stale_s less one ulp and exactly stale_s (section 4), not
        reported one ulp later; --stale 15 (default) and 5."""
        bad = []
        for s in (STALE, 5.0):
            def build(rig, t):
                rig.uat(X, X_POS, 1000.0)
                rig.uat(F, FAR, t - 1)
                rig.fill(t - 1, rig.n - 2)
            build.kw = {"ref": REF, "stale_s": s}
            for t in (before(1000.0 + s), 1000.0 + s, after(1000.0 + s)):
                out = t - 1000.0 > s
                bad += [(s, t - 1000.0) + e for e in self.run_a(build, X if out else F, [] if out else [X], t)]
        self.assertEqual(bad, [])

    def test_lost(self):
        """X positioned (1090ES pair), then a pair 30 NM away 1 s later (section 3: rejected): lost, so not
        reported. Control: the same position again."""
        bad = []
        for lost in (False, True):
            def build(rig, t):
                rig.uat(F, FAR, t - 3)
                rig.fill(t - 3, rig.n - 2)
                rig.ident(X, t - 2.5)
                rig.pair(X, X_POS, t - 2)
                if lost:
                    rig.jump(X, t - 1)
                else:
                    rig.pair(X, X_POS, t - 1)
            build.kw = {"ref": REF}
            bad += [(lost,) + e for e in self.run_a(build, X if lost else F, [] if lost else [X], 1100.0)]
        self.assertEqual(bad, [])

    def test_never_positioned(self):
        """X heard (identification only, first at 1000, again 1 s before the newcomer), never positioned. First
        heard 10 s less one ulp ago: acquiring (one target, rule 2c applies first); one ulp more than 10 s: 2a.
        Exactly 10 s is not tested (documentation gap: neither "more than 10 s" nor "under 10 s")."""
        bad = []

        def build(rig, t):
            rig.ident(X, 1000.0)
            rig.ident(X, t - 1)
            rig.uat(F, FAR, t - 3)
            rig.fill(t - 3, rig.n - 2)
        build.kw = {"ref": REF}
        for t, out in ((before(1010.0), False), (after(1010.0), True)):
            bad += [(t - 1000.0,) + e for e in self.run_a(build, X if out else F, [] if out else [X], t)]
        self.assertEqual(bad, [])

    def test_least_recently_heard(self):
        """Two targets not reported: the one heard least recently goes, whatever its slot, its cause or when it
        was first heard. T = 1100."""
        T = 1100.0

        def stale_pair(x1_heard, x2_heard):
            def build(rig, t):
                rig.uat(X1, X_POS, t - 30)                       # slot 0
                rig.uat(X2, X2_POS, t - 29)                      # slot 1
                for h in x1_heard:
                    rig.uat(X1, X_POS, h)
                for h in x2_heard:
                    rig.uat(X2, X2_POS, h)
                rig.uat(F, FAR, t - 3)
                rig.fill(t - 3, rig.n - 3)
            return build

        def lost_vs_stale(lost_heard, stale_heard):
            def build(rig, t):
                rig.pair(X1, X_POS, t - 25)                      # slot 0: stale 1090ES target
                rig.ident(X1, stale_heard)
                rig.lost_target(X2, X2_POS, lost_heard)
                rig.uat(F, FAR, t - 3)
                rig.fill(t - 3, rig.n - 3)
            return build

        def stale_vs_never(stale_heard, never_heard):
            def build(rig, t):
                rig.pair(X1, X_POS, t - 25)                      # stale, positioned
                rig.ident(X3, t - 12)                            # never positioned, first heard 12 s ago
                rig.ident(X1, stale_heard)
                rig.ident(X3, never_heard)
                rig.uat(F, FAR, t - 3)
                rig.fill(t - 3, rig.n - 3)
            return build

        cases = [(stale_pair([T - 27], []), X2, X1), (stale_pair([], [T - 27]), X1, X2),
                 (lost_vs_stale(T - 1, T - 20), X1, X2), (lost_vs_stale(T - 13.5, T - 5), X2, X1),
                 (stale_vs_never(T - 6, T - 4), X1, X3), (stale_vs_never(T - 4, T - 6), X3, X1)]
        bad = []
        for k, (build, victim, keep) in enumerate(cases):
            build.kw = {"ref": REF}
            bad += [(k,) + e for e in self.run_a(build, victim, [keep], T)]
        self.assertEqual(bad, [])

    def test_a_before_b(self):
        """33 acquiring targets (rule 2b would apply) and one stale target S: S goes (2a first)."""
        bad = []
        for impl in IMPLS:
            T = 1100.0
            rig = Rig(impl)
            rig.uat(S, MID, T - 20)
            rig.fill(T - 19, rig.n - 34)
            for i in range(33):
                rig.ident(ACQ + i, T - 9 + 0.125 * i)
            rig.refill(T - 3)
            rig.run()
            full(rig)
            bad += rig.event(T, nc_ident(), S)
            bad += rig.probes(T, [(ACQ, True), (NEW, True), (S, False)])
        self.assertEqual(bad, [])

    def test_tie_lowest_slot(self):
        """C: X1 and X2 stale and heard last at the same time: the lowest slot goes. X1 entered after X2 but into
        the lower slot (slot 0, freed by removal), so neither first heard nor admission order decides."""
        bad = []
        for impl in C_IMPLS:
            rig = Rig(impl, ref=REF)
            rig.uat(Y, MID, 1000.0)
            rig.uat(X2, X2_POS, 1000.0)
            rig.fill(1000.0, rig.n - 2)
            rig.uat(X2, X2_POS, 1050.0)
            rig.refill(1050.0)
            rig.tick_at(1060.5)                                  # Y removed: slot 0 free
            rig.uat(X1, X_POS, 1061.0)
            rig.uat(X2, X2_POS, 1061.0)
            rig.refill(1075.0)
            rig.run()
            full(rig)
            if rig.slotmap[0] != X1:
                bad.append((impl, "setup"))
            bad += rig.event(1080.0, nc_uat(), X1)
        self.assertEqual(bad, [])


class TestCrowding(unittest.TestCase):
    """Rule 2b: more than 32 acquiring targets. No reference: rule 2c would evict P0 (positioned, heard least
    recently, slot 0). Acquiring targets are heard by identification only, first heard 9 to 5 s before the
    newcomer (at least 2 s: no refusal)."""

    def build(self, impl, t, k, f0=None):
        rig = Rig(impl)
        rig.pair(P0, MID, t - 20)
        rig.fill(t - 19, rig.n - 1 - k)
        for i in range(k):
            rig.ident(ACQ + i, f0 if (i == 0 and f0 is not None) else t - 9 + 0.125 * i)
        rig.pair(P0, MID, t - 4)
        rig.refill(t - 3)
        rig.run()
        full(rig)
        return rig

    def test_32_vs_33(self):
        bad = []
        for impl in IMPLS:
            for k in (32, 33):
                rig = self.build(impl, 1100.0, k)
                if k == 33:
                    bad += [(k,) + e for e in rig.event(1100.0, nc_ident(), ACQ)]
                    bad += [(k,) + e for e in rig.probes(1100.0, [(NEW, True), (ACQ, False)])]
                else:                                            # 2c before 2d
                    bad += [(k,) + e for e in rig.event(1100.0, nc_ident(), P0)]
                    bad += [(k,) + e for e in rig.probes(1100.0, [(NEW, True), (ACQ, True)])]
        self.assertEqual(bad, [])

    def test_first_heard_just_under_10_s_is_acquiring(self):
        """33 acquiring of which the earliest was first heard 10 s less one ulp ago: it still counts, so 2b
        applies (not 2c) and it is the victim."""
        bad = []
        for impl in IMPLS:
            t = before(1010.0)
            rig = self.build(impl, t, 33, f0=1000.0)
            bad += rig.event(t, nc_ident(), ACQ)
            bad += rig.probes(t, [(NEW, True), (ACQ + 1, True), (ACQ, False)])
        self.assertEqual(bad, [])

    def test_earliest_first_heard_not_lowest_slot(self):
        """The acquiring target first heard earliest goes, not the lowest acquiring slot: ACQ (first heard at 1060,
        slot 1) and ACQ+1 (1061, slot 0, freed by removing Y). Newcomer at 1068: 33 acquiring, all 3 to 7 s old."""
        bad = []
        for impl in IMPLS:
            rig = Rig(impl)
            rig.uat(Y, MID, 1000.0)                              # slot 0
            rig.ident(ACQ, 1060.0)                               # slot 1
            rig.tick_at(1060.5)                                  # Y silent 60.5 s: removed, slot 0 free
            rig.ident(ACQ + 1, 1061.0)                           # slot 0
            for i in range(2, 33):
                rig.ident(ACQ + i, 1061.0 + 0.125 * i)
            rig.fill(1062.0, rig.n - 33)
            rig.run()
            full(rig)
            if rig.slotmap[:2] != [ACQ + 1, ACQ]:
                bad.append((impl, "setup", list(map(hx, rig.slotmap[:2]))))
            bad += rig.event(1068.0, nc_ident(), ACQ)
            bad += rig.probes(1068.0, [(ACQ + 1, True), (NEW, True), (ACQ, False)])
        self.assertEqual(bad, [])

    def test_tie_lowest_slot(self):
        """C: two acquiring targets first heard at the same time: the lower slot goes."""
        bad = []
        for impl in C_IMPLS:
            t = 1100.0
            rig = Rig(impl)
            rig.fill(t - 19, rig.n - 33)
            rig.ident(ACQ + 5, t - 9)                            # lower slot, same time as ACQ
            rig.ident(ACQ, t - 9)
            for i in range(1, 5):
                rig.ident(ACQ + i, t - 8 + 0.125 * i)
            for i in range(6, 33):
                rig.ident(ACQ + i, t - 8 + 0.125 * i)
            rig.refill(t - 3)
            rig.run()
            full(rig)
            bad += rig.event(t, nc_ident(), ACQ + 5)
        self.assertEqual(bad, [])


class TestPositioned(unittest.TestCase):
    """Rule 2c: every target reported. L (slot 0) heard least recently at 10 NM; F (slot 1) heard most recently,
    50 NM from the reference; fillers 2 NM."""

    def build(self, impl, t, **kw):
        rig = Rig(impl, **kw)
        rig.uat(L, MID, t - 12)
        rig.uat(F, FAR, t - 11)
        rig.fill(t - 10, rig.n - 2)
        rig.refill(t - 3)
        rig.uat(F, FAR, t - 1)
        return rig

    def test_reference_kinds(self):
        bad = []
        t = 1100.0
        for impl in IMPLS:
            for mode, victim in (("ref", F), ("own", F), ("none", L)):
                rig = self.build(impl, t, **({"ref": REF} if mode == "ref" else {}))
                if mode == "own":
                    rig.own(REF, t - 0.5)
                rig.run()
                full(rig)
                bad += [(mode,) + e for e in rig.event(t, nc_uat(), victim)]
        self.assertEqual(bad, [])

    def test_ownship_before_ref_and_fix_age(self):
        """--ref R and a Sentry fix O 30 NM east of it. G1 is farthest from O, G2 from R (asserted). The fix is
        the reference with NIC 8 and age 0.5 s or exactly 10 s; with NIC 0 or age 10 s plus one ulp, --ref is."""
        R, O = REF, pb.offset(REF, 90.0, 30.0)
        G1, G2, near = pb.offset(R, 270.0, 45.0), pb.offset(R, 90.0, 55.0), pb.offset(R, 90.0, 15.0)
        Oq = pb.gdl90_quantized(O)
        self.assertGreater(pb.dist_nm(Oq, G1), pb.dist_nm(Oq, G2) + 10)
        self.assertGreater(pb.dist_nm(R, G2), pb.dist_nm(R, G1) + 5)
        self.assertLess(max(pb.dist_nm(Oq, near), pb.dist_nm(R, near)), 20)
        bad = []
        for own_t, nic, t, victim in ((1009.5, 8, 1010.0, X1), (1009.5, 0, 1010.0, X2),
                                      (1000.0, 8, 1010.0, X1), (1000.0, 8, after(1010.0), X2)):
            for impl in IMPLS:
                rig = Rig(impl, ref=R)
                rig.uat(X1, G1, t - 5)
                rig.uat(X2, G2, t - 5)
                rig.fill(t - 5, rig.n - 2, pos=near)
                rig.own(O, own_t, nic=nic)
                rig.run()
                full(rig)
                bad += [(own_t, nic, t - own_t) + e for e in rig.event(t, nc_uat(pos=near), victim)]
        self.assertEqual(bad, [])

    def test_ties_lowest_slot(self):
        """C: equal distance (same position, with --ref) and equal last heard (no reference): the lowest slot goes;
        X1 entered later than X2 but into slot 0 (freed by removal)."""
        bad = []
        for impl in C_IMPLS:
            for kw in ({"ref": REF}, {}):
                rig = Rig(impl, **kw)
                rig.uat(Y, MID, 1000.0)
                rig.uat(X2, FAR, 1000.0)
                rig.fill(1000.0, rig.n - 2)
                rig.uat(X2, FAR, 1050.0)
                rig.refill(1050.0)
                rig.tick_at(1060.5)
                rig.uat(X1, FAR, 1061.0)
                rig.uat(X2, FAR, 1061.0)
                rig.refill(1062.0)
                rig.run()
                full(rig)
                bad += [(bool(kw),) + e for e in rig.event(1065.0, nc_uat(), X1)]
        self.assertEqual(bad, [])

    def test_recent_victim_outside_2b_is_not_refused(self):
        """Rule 3 applies only to a 2b victim: a 2c victim (L, positioned, heard least recently, no reference) and
        a 2a victim (X, lost) first heard 1.5 and 1.75 s ago are evicted and the unplaceable newcomer is admitted."""
        bad = []
        t = 1100.0
        for impl in IMPLS:
            for cls in ("c", "a"):
                rig = Rig(impl)
                rig.fill(t - 5, rig.n - 1)
                if cls == "c":
                    rig.uat(L, MID, t - 1.5)
                else:
                    rig.lost_target(X, X_POS, t - 1.25)    # first heard 1.75 s before the newcomer
                rig.refill(t - 1)
                rig.run()
                full(rig)
                victim = L if cls == "c" else X
                bad += [(cls,) + e for e in rig.event(t, nc_ident(), victim)]
                bad += [(cls,) + e for e in rig.probes(t, [(NEW, True)] + ([(X, False)] if cls == "a" else []))]
        self.assertEqual(bad, [])


class TestRefusal(unittest.TestCase):
    """Rule 3. 33 acquiring targets (identification only); the earliest, A0 = ACQ, first heard at f0; the others
    after it. Fillers positioned at 2 NM. No class-a target, so rule 2b chooses A0."""

    def build(self, impl, f0, **kw):
        rig = Rig(impl, **kw)
        rig.fill(1097.0, rig.n - 33)
        rig.ident(ACQ, f0)
        for i in range(1, 33):
            rig.ident(ACQ + i, f0 + i / 128)
        rig.run()
        full(rig)
        return rig

    def test_residence_two_seconds(self):
        """Victim first heard 1 s and 2 s less one ulp ago: refused; exactly 2 s and 3 s: evicted."""
        bad = []
        for f0, t, refused in ((1098.0, 1099.0, True), (after(1098.0), 1100.0, True),
                               (1098.0, 1100.0, False), (1098.0, 1101.0, False)):
            for impl in IMPLS:
                rig = self.build(impl, f0)
                case = (t - f0,)
                bad += [case + e for e in rig.event(t, nc_ident(), None if refused else ACQ)]
                checks = [(ACQ, True), (NEW, False)] if refused else [(NEW, True), (ACQ, False)]
                bad += [case + e for e in rig.probes(t, checks)]
        self.assertEqual(bad, [])

    def test_unplaceable_position_is_refused(self):
        """No reference: a single airborne position cannot place the newcomer: refused like an identification."""
        bad = []
        for impl in IMPLS:
            rig = self.build(impl, 1098.0)
            nc = Newcomer(NEW, dg_pair(NEW, NEW_POS)[0], "1090")
            bad += rig.event(1099.0, nc, None)
            bad += rig.probes(1099.0, [(ACQ, True)])
        self.assertEqual(bad, [])

    def test_uat_newcomer_is_admitted(self):
        bad = []
        for impl in IMPLS:
            rig = self.build(impl, 1098.0)
            bad += rig.event(1099.0, nc_uat(), ACQ)
            bad += rig.probes(1099.0, [(ACQ, False)])
        self.assertEqual(bad, [])

    def boundary(self, sides, bad, make, label, **kw):
        for (codes, pos, d), placed, odd in sides:
            for impl in IMPLS:
                rig = self.build(impl, 1098.0, **kw)
                if "own" in label:
                    rig.own(REF, 1098.75)
                    rig.run()
                nc = Newcomer(NEW, make(NEW, codes, odd), "1090")   # one 1090ES message places nothing (O2)
                case = (label, round(d, 9), odd)
                bad += [case + e for e in rig.event(1099.0, nc, ACQ if placed else None)]   # placed: admitted
                bad += [case + e for e in rig.probes(1099.0, [(ACQ, not placed)])]

    def test_airborne_within_60_nm(self):
        """The newcomer's single airborne message decodes nearest below 60 NM from the reference or nearest above.
        --ref, bearings 0, 90, 225, even and odd; and the Sentry's fix (NIC 8) as the reference, bearings 0 and 225.
        Changed in the closure phase (open item O2): a single airborne message never places a new target against
        the reference. Changed in the follow-up round (section 7 rule 3): below 60 NM its distance is sure, so the
        newcomer is admitted in place of A0 (admitted on no distance), still without a position; above, refused."""
        bad, skipped = [], 0
        for label, ref, bearings, kw in (("ref", REF, (0.0, 90.0, 225.0), {"ref": REF}),
                                         ("own", pb.gdl90_quantized(REF), (0.0, 225.0), {})):
            sides = []
            for bearing in bearings:
                for odd in (0, 1):
                    below, above, sk = pb.straddle(pb.cpr_local_cands(pb.offset(ref, bearing, AIR_NM), odd, ref),
                                                   ref, AIR_NM)
                    skipped += sk
                    sides += [(below, True, odd), (above, False, odd)]
            self.boundary(sides, bad, dg_airborne, label, **kw)
        self.assertEqual(skipped, 0)
        self.assertEqual(bad, [])

    def test_surface_under_40_nm(self):
        """Section 6, open item O1 (decided in the closure phase): a single surface message never places a new
        target against the reference, so a crowded table refuses the newcomer on both sides of the old 40 NM
        limit (nearest below and nearest above). --ref, bearings 0, 90, 225."""
        bad, skipped, sides = [], 0, []
        for bearing in (0.0, 90.0, 225.0):
            for odd in (0, 1):
                below, above, sk = pb.straddle(pb.cpr_local_cands(pb.offset(REF, bearing, SURF_NM), odd, REF,
                                                                  cpr_span=90), REF, SURF_NM)
                skipped += sk
                sides += [(below, False, odd), (above, False, odd)]
        self.boundary(sides, bad, dg_surface, "surface ref", ref=REF)
        self.assertEqual(skipped, 0)
        self.assertEqual(bad, [])

    def test_no_scan_until_victim_has_two_seconds(self):
        """A refusal at 1100 (A0 first heard at 1098.5) starts a period to 1100.5 in which unplaceable newcomers
        are refused without a scan: S (position at 1085.125) is stale from 1100.125 on, so a scan would evict it
        (2a). N2 at 1100.25 and at 1100.5 less one ulp: refused, S kept; at 1100.5: S evicted. Controls: no
        refusal before (S evicted at 1100.25), and a placeable N2 (UAT) during the period (S evicted)."""
        bad = []
        cases = ((True, 1100.25, "ident", False), (True, before(1100.5), "ident", False),
                 (True, 1100.5, "ident", True), (False, 1100.25, "ident", True), (True, 1100.25, "uat", True))
        for refusal, t2, kind, evicted in cases:
            for impl in IMPLS:
                rig = Rig(impl)
                rig.uat(S, MID, 1085.125)
                rig.fill(1097.0, rig.n - 34)
                rig.ident(ACQ, 1098.5)
                for i in range(1, 33):
                    rig.ident(ACQ + i, 1098.5 + i / 128)
                rig.run()
                full(rig)
                case = (refusal, t2, kind)
                if refusal:
                    bad += [case + e for e in rig.event(1100.0, nc_ident(), None)]
                n2 = nc_ident(NEW2) if kind == "ident" else nc_uat(NEW2, X_POS)
                bad += [case + e for e in rig.event(t2, n2, S if evicted else None)]
                checks = [(ACQ, True)] + ([(NEW2, True)] if evicted and kind == "ident" else [])
                checks += [(S, False)] if evicted else [(S, True), (NEW2, False)]
                bad += [case + e for e in rig.probes(t2, checks)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
