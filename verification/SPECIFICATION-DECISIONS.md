# Specification decisions

Behaviour where the specifications in hand are silent, ambiguous or unavailable, with what they do say, what
the code does, measured evidence, and the decision. "Provisional" means the owner kept current behaviour
pending further evidence; checks pin it as a requirement, not as proven correct. Sources and their hashes are
in `sources.json`; disagreements with oracles are in `adjudications.json`.

## 1. GDL90 latitude and longitude quantization (provisional: round to nearest)

**Normative text.** GDL 90 ICD Rev A section 3.5.1.3: latitude and longitude are "24-bit 'semicircle' 2-s
compliment units", encoded over +/-180 degrees, "a resolution of approximately 2.14577 x 10-5 degrees
(approximately 2.38 meters at the equator)"; latitude limited to +/-90, longitude to -180 .. +(180 - LSB); no
valid position is latitude, longitude and NIC all zero. The section's examples are exact multiples of the LSB.
No sentence states how a position between two codes is encoded.

**The worked example (3.5.2, Table 12).** From the stated decimals 44.90708 N, 122.99488 W, exact arithmetic
gives 2092821.614 and -5731976.857 LSB. The table has 0x1FEF15 (2092821) and 0xA88978 (-5731976): truncation
toward zero for both. It is not floor (longitude would be -5731977) and not rounding (2092822, -5731977). The
decimals are the source values, not a print of the codes: the codes decode to 44.907067 and -122.994862, which do
not round to the stated decimals. So the example consistently truncates toward zero, but it is an
illustration, not a requirement.

**Decision (owner, 2026-12-11).** No normative text requires truncation, so production keeps round to nearest:
worst-case error half a code (about 1.2 m) instead of one code (2.4 m, biased toward the equator and the prime
meridian). Revisit if a normative source (for example a later ICD revision or the DO-282 GDL90 annex) requires
truncation.

**Checks** (`checks/test_gdl90_icd.py`, class `TestCoordinateQuantization`): expected codes are computed with
exact rational arithmetic, never with production code.
- Python encoder at boundaries: 0, +/-LSB/4, +/-LSB/2 (ties: either neighbour), +/-3LSB/4, +/-45, +/-90, 90 -
  LSB/4, -180, 180 - LSB, 180 - LSB/4 (nearest code is -180, the same meridian: compared modulo 360), +/-1e-9,
  the example's decimals.
- Both bridges end to end: 154 positions (seeded random plus near the antimeridian and +/-85 degrees) as built
  1090ES CPR pairs; pyModeS supplies the true position; the reported code must be within half a code.
- Self-check of the arithmetic against the ICD's own examples.
Truncation in either implementation fails these checks (defects D34, D35).

## 2. Ownship position: availability, integrity, suitability

**What the ICD says.**
- Availability: section 3.4: "If the ownship GPS position fix is invalid, the Latitude, Longitude, and NIC
  fields in the Ownship Report all have the ZERO value." Section 3.5.1.3: "A target with no valid position has
  Latitude, Longitude, and NIC all set to zero." Heartbeat status byte 1 bit 7 (3.1.1): "GPS Position Valid ...
  a valid position fix that is being included in its transmitted ADS-B messages".
- Integrity: Table 10: NIC 0 is "Unknown", 1 to 11 are containment bounds from under 20 NM to under 7.5 m, 12
  to 15 "Unused". NACp likewise for accuracy.
- Suitability: nothing normative. One MFD recommendation: depict targets with NIC or NACp of 4 or lower as
  degraded.
So per the ICD, a report with NIC 0 and a non-zero position is an available position of unknown integrity,
not an invalid one.

**What the code does** (`core/sbcore.c` decode_ownship and the 0x0A handler; `bridge.py` `_ownship` with
`gdl90.decode_report`). One flag mixes the three questions: a position is used only if NIC is not 0, latitude
is within +/-90, and it is not within 1e-6 degrees of 0, 0. NACp and the heartbeat bit are not consulted. Once
accepted, the position is used for 10 s by every consumer alike:

| Consumer | What it needs |
|---|---|
| CPR reference for local and global decoding (`ref_pos`) | Error well under the 170 NM local radius (`MAX_LOCAL_REF_NM`); NIC 1 (under 20 NM) is enough |
| Ownship ghost filter (0.2 NM and 300 ft) | Error well under 0.2 NM: NACp 7 or better (under 0.1 NM) |
| Traffic callouts (distance, clock position) | Error small relative to callout range: NACp 5 or better |
| Flight log ownship track, range plot | Any available position; accuracy affects the record only |

**Proposed behaviour** (not implemented: owner decision required before production changes).
1. Availability: per the ICD, unavailable when latitude, longitude and NIC are all zero, or latitude is
   outside +/-90. Keep NIC, NACp and the heartbeat bit with the position.
2. Integrity: NIC 12 to 15 and NACp 12 to 15 treated as unknown (as the traffic encoder already does since
   e47b2fe).
3. Suitability per consumer, as in the table: CPR reference accepts NIC 0 (unknown) only while no better
   reference exists and the decoded target passes the existing range and speed checks; the ghost filter
   requires NACp 7 or better; callouts NACp 5 or better.
Current behaviour (NIC 0 means no ownship) is the conservative superset for the CPR reference and is kept
until then. Adjudication `GDL90-OWNSHIP-NIC0` stays open with this analysis.

## 3. Position-jump gate (provisional: 900 kt plus 0.1 NM, within 30 s)

**Rationale.** No specification defines it. It rejects a decoded position farther from the target's last
accepted one than 900 kt allows in the elapsed time plus 0.1 NM, when that position is under 30 s old. It
guards against CPR zone errors and corrupt messages that pass parity, both of which produce jumps of tens to
hundreds of NM. 900 kt is above any civil ground speed (record jet-stream-assisted airliner ground speeds are
about 700 kt); 0.1 NM covers CPR quantization (about 5 m airborne) and arrival jitter.

**Measured** (sanitized recording, 471 s, 8,266 Mode S messages, 3,013 successive accepted positions): no
rejection; highest implied speed 486 kt over at least 1 s, 629 kt over 0.2 s (arrival jitter inflates short
intervals).

**Edge cases found** (simulated through both bridges, identical results):
- Time base is arrival time. Sentry's Mode S messages carry a time-of-reception field, but in the recording
  it is never valid (0 of 8,266), so a burst of buffered datagrams looks like instant movement. At 450 kt with
  a position every 1 s or 2 s, delivered in 10 s bursts, the target was reported in 0 of 60 ticks; with the gate
  disabled, 50 of 60. Delivery in 2 s bursts at 600 kt: 58 of 60; 5 s bursts: 55 of 60. Wi-Fi power saving or a
  stalled link can produce such bursts; how often a real Sentry does is not measured.
- Fast targets: with positions every 0.5 s, the 0.1 NM slack lets even 1,200 kt pass (the gate only bites
  when (speed - 900 kt) x interval exceeds 360 NM-seconds). With a position every 2 s, 1,200 and 1,500 kt
  targets were reported in 4 of 58 ticks; every 4 s, 1,200 kt: 8 of 56. Supersonic military traffic that
  broadcasts ADS-B would flicker or disappear.
- After a rejection the target is marked lost (not reported) until a position passes the gate again or the
  30 s window expires and a fresh global pair is decoded.

**EFB implications.** A rejected target is not shown as wrong; it vanishes (no Traffic Report), so the failure
mode is a missing target, never a jump. GDL90 has no "target removed" message; the EFB ages the target out by
its own timer.

**Options for ratification.** (a) Ratify as is and document the burst limitation; (b) scale the slack with
the number of positions received in the burst (or use a minimum interval of 0.5 s per message), which
removes the burst failure without loosening the jump check; (c) raise the gate for targets whose own velocity
report exceeds 900 kt. Kept as is pending the decision; `requirements.json` REQ-SPEED-GATE is provisional.

## 4. Expiry (provisional: drop after 60 s of silence)

**Rationale.** A target stops being reported 15 s after its last position (`--stale`, documented). It stays
in the table until 60 s without any message, so a target that fades and returns within a minute keeps its
call sign, emitter category and local CPR reference. The 60 s also bounds local CPR decoding against the
target's own last position (`now - pos_t < 60`): at 900 kt that is 15 NM, far inside the 170 NM local radius.

**Edge cases.** A target silent for more than 60 s returns without its call sign until the next
identification message (about every 5 s) and needs a fresh even/odd pair within 10 s; a full table evicts
stale and lost targets first, so 60 s does not hold slots against new traffic. No output depends on 60 s
directly: the EFB sees the same thing at 16 s and at 59 s of silence (no report).

**EFB implications.** None beyond identity continuity; GDL90 output stops at the 15 s stale limit.

## 5. UAT questions that need DO-282B (unresolved)

DO-282B and ICAO Doc 9861 are not in hand (paywalled; see `sources.json`). UAT verification therefore means
agreement with dump978 on the recorded corpus and on constructed payloads, plus Reed-Solomon against reedsolo.
It is not a claim of conformance to DO-282B. Open questions:

| Id | Question | Current behaviour |
|---|---|---|
| UAT-ZERO-POSITION-WITH-NIC | Does a state vector with zero latitude and longitude codes and non-zero NIC mean a position at 0, 0? | Treated as no position |
| UAT-LENGTH-TYPE-MISMATCH | May a Basic (18-byte) payload carry a type other than 0, or a Long payload type 0? | Rejected |
| UAT-RESERVED-PAYLOAD-TYPE | Are payload types 11 to 31 reserved, and should their header be used? | Rejected |
| UAT-GROUND-SPEED-SPARE-BIT | Ground speed magnitude code 0 with the spare bit set | No speed (dump978 reads 65535 kt; judged an oracle defect, unconfirmed) |
| (no entry) | Emitter category coding, NIC from the UAT header, vertical-rate source bit, TIS-B and ADS-R qualifiers | Checked against dump978 only |
| (no entry) | FIS-B uplink content (weather, NOTAMs) | Passed through, not decoded; Reed-Solomon only |
