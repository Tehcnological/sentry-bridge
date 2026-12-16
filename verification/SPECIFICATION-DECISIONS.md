# Specification decisions

Behaviour where the specifications in hand are silent, ambiguous or unavailable, with what they do say, what
the code does, measured evidence, and the decision. "Provisional" means the owner kept current behaviour
pending further evidence; checks pin it as a requirement, not as proven correct. Sources and their hashes are
in `sources.json`; disagreements with oracles are in `adjudications.json`.

## 1. GDL90 latitude and longitude quantization (decided: round to nearest)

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

**Decision (owner, 2026-12-11; approved and closed in pass 3).** No normative text requires truncation, so
production keeps round to nearest:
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

## 2. Ownship position: availability, integrity, suitability (implemented in pass 3, awaiting review)

**What the ICD says.**
- Availability: section 3.4: "The Ownship Report is output by the GDL 90 regardless of whether a valid GPS
  position fix is available. If the ownship GPS position fix is invalid, the Latitude, Longitude, and NIC fields
  in the Ownship Report all have the ZERO value." Section 3.5.1.3: "A target with no valid position has
  Latitude, Longitude, and NIC all set to zero." Heartbeat status byte 1 bit 7 (3.1.1): "GPS Position Valid ...
  a valid position fix that is being included in its transmitted ADS-B messages".
- Integrity and accuracy (3.5.1.6, Table 10): NIC encodes the containment radius (HPL), NACp the estimated
  position uncertainty (HFOM); 0 is "Unknown", 1 to 11 are bounds from under 20 NM (NIC) or 10 NM (NACp) down to
  7.5 m or 3 m, 12 to 15 "Unused".
- Suitability: one MFD recommendation (after Table 10): "Targets with either a NIC or NACp value that is 4 or
  lower (HPL >= 1.0 NM, or HFOM >= 0.5 NM) should be depicted using an icon that denotes a degraded target."
So per the ICD, a report with NIC 0 and a non-zero position is an available position of unknown integrity,
not an invalid one, and the latest report (sent every second) is the current state of the fix.

**Before pass 3.** One test mixed the three questions: a position was used only if NIC was not 0 (so NIC 12 to
15 counted as valid), and once accepted it was used by every consumer for 10 s, even after a report saying
the fix was invalid. NACp was ignored. The ownship-ghost hint used the last position with no age limit.

**Policy (pass 3, `core/sbcore.c` `own_for` and the 0x0A handler, `bridge.py` `Bridge.own_for` and
`_ownship`).**
1. Availability: a 0x0A whose latitude is within +/-90 and whose position is not 0, 0 makes the position
   available; any other 0x0A ends availability at once. The ICD's invalid encoding (all three ZERO) falls in
   the second group. Beyond the ICD, 0, 0 with a non-zero NIC is also treated as no fix: a device that zeroes
   the position but not NIC must not become a CPR reference (an aircraft at exactly 0, 0 loses the ownship
   features; it can still use the fixed reference).
2. Integrity and accuracy: NIC and NACp kept with the position; 12 to 15 (unused) count as 0, unknown.
3. Suitability per use (a position older than 10 s is used by none):

| Use | Needs | Why |
|---|---|---|
| CPR reference for surface pairs (hemisphere and quadrant), global-fix range check, eviction ranking, range plot | NIC 1 to 11 | A reference wrong by more than about 120 NM decodes traffic in the wrong CPR zone, a displaced (misleading) position; NIC 1 bounds containment under 20 NM. With unknown integrity the fixed reference (`--ref`) is used if given |
| Flight log (ownship track and traffic within 10 NM) | Available | A record of what the GPS reported; integrity affects the record, not safety |
| Traffic callouts (distance and clock position, within 2 NM) | NIC 5 and NACp 5 or better | The ICD's own threshold for a degraded position; an error of 0.5 NM or more is a quarter of the callout radius and can move the clock position by an hour |
| Ownship-ghost hint (a log line when a target sits within 0.2 NM and 300 ft of ownship for 10 s) | NACp 7 or better | The 0.2 NM test is meaningless with an uncertainty of 0.1 NM or more |

The heartbeat's GPS Position Valid bit is not used: it describes the device's ADS-B transmissions, and the
ownship report carries its own validity. Hardware question (unverified): what NIC and NACp the Sentry puts in
its 0x0A. If it sends NACp 0, callouts stay silent (the documented behaviour); to be checked on hardware.

**Checks.** `tests/test_ownship_policy.py` (both bridges, every row above, NIC/NACp 12 to 15, the invalid
report ending a fix, the ghost hint's age limit) and `checks/test_features.py` `TestOwnshipPolicy`
(independently built reports and geometry). Each fails on the pre-pass-3 code.

## 3. Position-jump gate (implemented in pass 3: heartbeat-bounded time, awaiting review)

**Rationale.** No specification defines it. It rejects a decoded position farther from the target's last
accepted one than 900 kt allows in the elapsed time plus 0.1 NM, when that position is under 30 s old. It
guards against CPR zone errors and corrupt messages that pass parity, both of which produce jumps of tens to
hundreds of NM. 900 kt is above any civil ground speed (record jet-stream-assisted airliner ground speeds are
about 700 kt); 0.1 NM covers CPR quantization (about 5 m airborne) and arrival jitter.

**The defect (owner, 2026-12-11: not ratified).** Elapsed time was arrival time. The Sentry's Mode S and UAT
messages carry a time-of-reception field, but in the recording it is never valid (0 of 8,266), so a burst of
buffered datagrams looks like instant movement: 450 kt with a position each second, delivered in 10 s bursts,
was reported in 0 of 60 ticks (53 positions rejected); 600 kt in 5 s bursts, 0 of 60.

**What the ICD gives.** Section 3.1: "The Heartbeat message is sent once per second in response to the UTC
timing reference signal. The Time Stamp field provides the absolute time reference in integer seconds for the
Traffic reports that follow it during the remainder of this second." Section 2.3 (bandwidth management, the output order): one
heartbeat per second, then the ownship report, then traffic. The sanitized recording agrees: 442 heartbeats,
one per second (median interval 1.02 s), in the same datagrams as the traffic.

**Fix.** The heartbeat count is the sender's clock. Two positions with k heartbeats received between them were
sent less than k + 1 seconds apart, whenever they arrived (a UDP stream from one sender over one link arrives in
order; lost heartbeats only make k smaller, so the bound only gets stricter). The gate uses dt = the larger of
the arrival-time difference and (k + 1) s when k >= 1; with no heartbeat in between (none sent, or both
positions in the same second) it is the arrival time, as before. So the gate is never stricter than before,
and looser only when heartbeats prove more time passed. The time-of-reception field stays unused: never valid
in any data seen, so nothing could verify its use.

**Measured** (both bridges identical; `tests/test_traffic_semantics.py`, `checks/test_requirements.py`):

| Case | Before | After |
|---|---|---|
| 450 kt, 1 position/s, 10 s bursts, heartbeats | 0 of 60 ticks | 50 of 60 (the gate disabled: 50; the first 10 s precede the first burst) |
| 450 kt, 2 s period, 10 s bursts | 0 of 60 | 50 of 60 |
| 600 kt, 5 s bursts | 0 of 60 | 55 of 60 |
| 600 kt, 0.5 s period, 2 s bursts | 58 of 60 | 58 of 60 |
| Same bursts, no heartbeats | 0 of 60 | 0 of 60 (unchanged: no evidence of time) |
| 3 NM and 5 NM jump inside a 10 s burst | (track lost) | rejected (limit 2.85 NM over 10 heartbeats); track continues |
| Gate boundary with k = 0, 1, 3, 4, 9 heartbeats | | accepted at 0.9 of 900 kt x dt + 0.1, rejected at 1.1 (UAT); +/-0.02 NM (1090) |
| 1,200 kt, a position every 2 s, steady | 4 of 59 | 57 of 59 |

**What changed for implausible jumps.** In a steady stream the smallest rejected jump grows from
900 kt x dt + 0.1 NM to 900 kt x (dt + 1 s) + 0.1 NM once a heartbeat lies between the positions: about 0.35 NM
instead of 0.23 NM at a 0.5 s spacing. CPR zone errors (an airborne zone is 6 degrees of latitude, about 360 NM)
and the multi-NM jumps the gate exists for are still rejected; a corrupt position between the two limits is now
accepted where it was rejected before. Traffic faster than 900 kt (1,200 kt every 2 s) now stays shown when
heartbeats are present, because the gate can no longer prove from timing alone that it is implausible.

**Remaining limitation.** Bursts without heartbeats (a source other than a Sentry, or a link that drops
heartbeats but keeps traffic) behave as before. Requirement `REQ-SPEED-GATE` (status proposed).

## 4. Target expiry and output staleness (decided, application policy)

**Decision (owner, 2026-12-11, pass 3).** Ratified as application policies, not protocol requirements:
- **Output staleness, 15 s** (`--stale`, documented): a target is reported while its last position is at most
  15 s old; altitude, speed, track and vertical rate each also stop 15 s after their own last update.
- **Internal expiry, 60 s**: a target stays in the table until 60 s pass without any message from it, so a
  target that fades and returns within a minute keeps its call sign, emitter category and local CPR reference.

**Boundaries** (verified, `checks/test_requirements.py`, both bridges): reported at 14.99 s and at exactly
15 s, not at 15.01 s; identity kept at 59.99 s and exactly 60 s of silence, forgotten at 60.01 s; across one
silent minute the output is present for seconds 1 to 15 and absent from 16 to 61, so the EFB sees nothing of
the 60 s expiry. The 60 s also bounds local CPR decoding against the target's own last position
(`now - pos_t < 60`): at 900 kt that is 15 NM, far inside the 170 NM local radius.

**Edge cases.** A target silent for more than 60 s returns without its call sign until the next
identification message (about every 5 s) and needs a fresh even/odd pair within 10 s; a full table evicts
stale and lost targets first, so 60 s does not hold slots against new traffic.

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
| (no entry) | Emitter category coding, NIC from the UAT header, vertical-rate source bit | Checked against dump978 only (address qualifiers: ICAO Doc 9861 Table I-2-4, see O6) |
| (no entry) | FIS-B uplink content (weather, NOTAMs) | Passed through, not decoded; Reed-Solomon only |

## 6. Boundary conventions and documentation gaps (pass 4; ratified after the closure phase, provisional where a standards question is open)

The independent check authors of pass 4 worked from the documentation only and listed every value or rule they
needed that no document stated. Each is decided here by a stated principle, not by reading the code; where the
code disagreed, the code was changed. Items that need DO-260B or DO-282B (not in hand), or are product trade-offs,
are listed as open.

**Status.** The general conventions and the specific values below are ratified. They stay provisional where they
rest on a standards question that is still open: open items O5 (ADS-B versions 3 to 7, awaiting ICAO Doc 9871
Amendment 2). O6 (UAT qualifier 6) was settled by ICAO Doc 9861. An authoritative document that disagrees with a
value here replaces it.

**General conventions.**
1. **Distance** is the great-circle distance on a sphere of radius 3440.065 NM (6371 km, the conventional mean
   Earth radius), by the haversine formula. **Bearing** is the initial great-circle bearing, 0 to 360 degrees
   clockwise from true north. Every NM limit below uses this metric.
2. **"Within X"** includes X; **"beyond X"**, **"more than X"** and **"older than X"** exclude it; **"under X"** and
   **"less than X"** exclude X. Applied to: the jump gate (rejected beyond the limit), the 10 s even/odd pair window
   (within), the ownship fix age (a fix no older than 10 s is used; exactly 10 s is used), the ownship-ghost hint
   and the callout own-transponder rule (within 0.2 NM and 300 ft, both inclusive), callouts (within 2 NM and
   1000 ft), output staleness (section 4).
   Code changed in pass 4: the ownship fix age (was strictly under 10 s), the ghost hint and the callout
   own-transponder rule (were strictly under 0.2 NM and 300 ft), in both bridges.
3. **The latest message is the current state of a field**: a message that marks a field unavailable clears the
   earlier value at once (as for ownship availability, section 2). Code changed in pass 4, both bridges: a 1090ES
   velocity message with speed or track unavailable, and a UAT state vector with altitude (code 0) or track
   unavailable, now clear the earlier value. A UAT geometric altitude alone does not clear the pressure altitude
   (it is not a pressure altitude, and says nothing about one).
4. **Time** passed to the core is monotonic (the `sb_feed` and `sb_tick` contract in `core/sbcore.h`; both bridges
   use a monotonic clock). Behaviour for a time earlier than the previous one is not specified and not checked.

**Specific values.**

| Gap | Decision | Source of the value |
|---|---|---|
| Jump-gate window | The gate applies while the last accepted position is under 30 s old (exactly 30 s: not applied) | Section 3 wording; `requirements.json` REQ-SPEED-GATE `window_s` |
| Local decode against the target's own position | Used while that position is under 60 s old, and accepted within 170 NM of it | Section 4; `core/sbdecode.h` (170 NM) |
| Single-message airborne placement (`--ref` or ownship) | None: a new airborne target is placed only from an even/odd pair. (Before the closure phase: accepted within 60 NM of the reference, which assumed nothing is heard beyond 300 NM) | O2, decided in the closure phase: one message is right only within 180 NM of its reference, and an aircraft at altitude can be heard from farther |
| Global (pair) fix range | Rejected beyond 300 NM of the reference when a reference exists | Code comment; kept in the closure phase (a pair is unambiguous, so this only drops fixes from beyond assumed radio range) |
| Surface placement | A new surface target is placed only from an even/odd pair (within 10 s), with ownship or `--ref` choosing the hemisphere and longitude quadrant, and rejected beyond 300 NM of it; later single messages are decoded against the target's own position while it is under 60 s old, and accepted under 40 NM of it. A single message is never placed against ownship or `--ref` | O1, decided in the closure phase: one surface message is right only within 45 NM of its reference (half a 90 NM zone), and nothing bounds how far a surface target can be heard from the air |
| Ownship-ghost hint duration | 10 consecutive output ticks (one per second) with the target within the limits; then once per target | "for 10 s" in section 2 |
| Address types that can be ownship | GDL90 address types 0 (ADS-B ICAO) and 2 (TIS-B ICAO): the reports that carry an ICAO address | ICD 3.5.1.2 |
| DF17 CA values 1 to 3 (reserved) | The message is decoded: CA describes the transponder, not the ME field | DO-260B ME formats do not depend on CA |
| TC 28 and TC 29 | Not used (emergency comes only from UAT; NACp only from TC 31) | Product scope |
| ADS-B version 3 to 7 in TC 31 | Open item O5 (version 3 to 7 part); treated as an unknown version: the lower NIC | ICAO Doc 9871 (2nd edition, Amendment 1) reserves them; Amendment 2 not in hand |
| GPX longitude | Written as -180 <= lon < 180 (GPX 1.1 `longitudeType`); 180 is written as -180. Code changed in pass 4 | GPX 1.1 schema |
| Ownship line altitude in the flight log | The ownship line carries the ownship's reported altitude whenever one is known, on the ground or not; "blank on the ground" applies to traffic lines | Clarification of `core/sbcore.h` |
| `emit` of `sb_feed` and `sb_tick` | May be NULL: the frames are discarded (the code always allowed it; now stated) | `core/sbcore.h` |
| `sb_summary` return value | The line's length when it fits in `cap`; a value of at least `cap` when it is cut (the exact value is not specified; no caller reads it) | `core/sbcore.h` |
| `gdl90.Report` defaults (the simulator's and tests' report builder) | NIC 0, NACp 0 and emitter category 0: the ICD's "unknown" and "no information" values. A report claims an accuracy only when given one | GDL90 ICD Table 10 and 3.5.1.10 |
| `memchr` in the C core | Never given a length past the end of the data (C99; C11 would also allow a longer length when the character is found first). Checked by the libFuzzer replay with a `memchr` that reads all n bytes | C99 7.21.5.1 |

**Open items (owner decision or specification needed).**

| Id | Question | Evidence | Recommendation |
|---|---|---|---|
| O1 (resolved, closure phase: fixed in both bridges; fix accepted; see Surface placement above) | Surface targets are placed only from single messages, under 40 NM of a reference. One surface CPR zone is 90 NM, so a surface target heard beyond 50 NM is shown about 90 NM minus its distance from the reference, wrong by 35 NM or more. From an aircraft at altitude, surface traffic 55 NM away can be received | `test_p4_surface.TestSurfaceRange` (expected failures): 55 to 200 NM misplaced by 90 to 185 NM; pairs at 59 NM misplaced by 90 to 94 NM | Decode surface even/odd pairs (the pair resolves the zone with any reference within about 2,700 NM), and accept single-message placement only against the target's own recent position. Cost: a surface target appears after a pair instead of after one message |
| O2 (resolved and accepted, closure phase: a new airborne target needs an even/odd pair in both bridges and sbdecode; a target beyond 300 NM is then not shown instead of shown 0 to 60 NM from the reference) | Single-message airborne placement accepts 60 NM from the reference because a target beyond 300 NM is assumed out of radio range (60 + 300 = one zone, 360 NM). A target received from beyond 300 NM is shown about 360 NM from where it is | `test_p4_tracker.TestNoAliasPlacement` (expected failure): 302 to 418 NM shown 12 to 60 NM from the reference | Document the assumption for users, or require a pair before first placement (cost: a target appears after a pair) |
| O3 (resolved and accepted, closure phase: exact comparison in both bridges, the Python bridge now has its own CPR decoding; the misplacement in the band was up to about 280 NM of longitude, not only a narrow band of latitude) | NL near 87 degrees: both bridges use NL 2 within 0.00087 degrees of 87 (pyModeS's tolerance, which the Python reference uses); DO-260B gives NL 1 above 87 | `test_p4_cpr.TestPolar.test_just_above_87` (expected failure) | Exact comparison in both bridges (Python would need its own NL instead of pyModeS's); exposure is a band about 0.05 NM wide at 87 degrees |
| O4 (resolved after the closure phase by ICAO Doc 9871, 2nd edition with Amendment 1: Table C-37 and C.3.4, C.4.4. Fixed in both bridges and sbdecode: the IMF is read from the bit each message carries it in (ME bit 8 airborne position, 21 surface position, 9 velocity, 56 ADS-R operational status; identification messages are for ICAO addresses only; ADS-R status and target state, TC 28 and 29, are not decoded). CF 2 with IMF 1 is GDL90 address type 3 (Mode A code and track file number), CF 6 with IMF 1 type 1 (anonymous or ground vehicle address), CF 5 with IMF 1 (reserved) is not decoded. ME bit 8 is no longer read as NIC supplement-B in TIS-B or ADS-R. Follow-up round: ADS-R's supplement-B is read from ME bit 20 of its version 2 airborne operational status (C.4.4.7; Table C-23 marks that bit "reserved for ADS-R") and applied to ADS-R airborne positions; TIS-B sends none and keeps the lower NIC) | DF18 CF 2 (and CF 6) with IMF = 1: a track-file number is reported as an ICAO address | `test_p4_modes_typecodes.test_df18_fine_tisb_imf` (now a passing check, ADS-R included); `test_adsr_supplement_b_from_operational_status` (follow-up round) | Done; surface ADS-R see O12 |
| O5, split. **Resolved** (ICAO Doc 9871, 2nd edition with Amendment 1, in hand; fixed in both bridges after the closure phase): version 2 surface NIC from Table C-28 (TC 7 with supplement-A is NIC 9 when supplement-C is 0; TC 8 is NIC 7 for A1 C1, 6 for A1 C0 or A0 C1, 0 for A0 C0); supplement-C is ME bit 20 of the version 2 surface operational status (Table C-24); version 1 surface NIC from B.2.3.10.6 (TC 7 with its supplement is NIC 9); airborne versions 1 and 2 as before. Combinations no table lists keep the lower value. **Open, awaiting authoritative documentation** (Doc 9871 Amendment 2 or RTCA DO-260C, not in hand): versions 3 to 7, which this edition reserves (Table C-27); the bridges treat them as an unknown version (the lower NIC). Nothing in the open part was decided from secondary sources | Surface NIC in version 2 ignored supplements A and C (reported NIC lower than true); version 3 to 7 handling | `test_p4_modes_typecodes.test_version_2_surface_supplement_a` (now a passing check, supplement-C and version 1 included) | Versions 3 to 7: needs Doc 9871 Amendment 2 or DO-260C |
| O6, **resolved** (ICAO Doc 9861, Part I, Chapter 2, in hand; fixed in both bridges after the closure phase): Table I-2-4 and 2.1.5.1.3.7 define address qualifier 6 as an ADS-R target with a non-ICAO address. It now maps to GDL90 address type 1 (like DF18 CF 6 with IMF 1), takes no part in Ownship exclusion or the ghost-target hint, and is kept apart from an ICAO target with the same 24-bit number | Qualifier 6 was treated as an ICAO address: hidden when its address equalled the Ownship ICAO, reported as address type 0, and merged with an ICAO target of the same number | `test_p4_ownship.test_uat_qualifier_6` (now a passing check), `test_features.TestFeedFields` (qualifier 6 reported as a non-ICAO address) | None |
| O7 (decided: a documented deviation, docs/Command-Line.md. The type follows the GDL90 address type, so DF18 CF 0 is `adsb_icao` and ADS-R is not told apart. Downstream: tar1090 (the web map the documentation names) reads every `adsb*` type as ADS-B; only its optional ground-vehicle and non-transponder-only filters look for `adsb_icao_nt`, so such a target on the ground is not hidden by the first and not shown by the second) | aircraft.json `type` for DF18 CF 0 is `adsb_icao`; dump1090's README-json gives `adsb_icao_nt` | `test_p4_feeds` (checks the documented value) | Done; track the DF per target if the filters matter |
| O8 (decided with O9: invalid JSON, so the label is unspecified beyond the O9 conditions) | EFB announcement app label: an incomplete `\u` escape at the end of the label drops what follows it (`"X\u12"` gives `X`) | `test_p4_gaps_f` (checks the O9 conditions) | Done; display text only |
| O9 (decided: the bridges need not agree on announcements that are not valid JSON, provided both stay memory safe and neither gives a plausible wrong value. The port is taken only as a whole JSON number or a string of its digits, 1 to 5 digits without a leading zero, followed by `,` or `}`; so `40 00`, `4000x` and a cut-off `4000` are rejected, not read as 40 or 4000. Found while checking this, on valid JSON: `4e3` was port 4 in C and 4000 in Python, `4000.5` was 4000 in both, and Python accepted `" 4000"`, `"+4000"` and `"4_000"`; all are now rejected by both) | EFB announcement parsing differs between the bridges: the Python bridge rejects announcements that are not valid JSON (for example `\uZZZZ`) and truncated settings, the C core accepts some | `test_core_parity.test_helpers`; the libFuzzer replay (memory safety) | Done |
| O10 (resolved and accepted, closure phase: the C core rejects a port of more than 5 digits; `0004000` is now rejected, as the Python bridge rejects it as invalid JSON) | `"port":0004000` in an EFB announcement is read as port 400 (an unquoted number is cut after 6 digits) | Survivor analysis, pass 4 (confirmed on the build) | Reject numbers with leading zeros (not valid JSON) or longer than 5 digits |
| O11 (resolved after the closure phase, in the C core, bridge.py and the GUI's copy, tools/discovery.py) | On valid JSON that nested or repeated the keys, the bridges read different ports. Now all three read only the top-level object's own `GDL90` member, which must be an object, and that object's own `port`; a repeated `GDL90`, `App` or `port` is ambiguous and rejects the announcement; key names are compared after decoding escapes (`"GDL\u0039\u0030"` is `GDL90`); the label is the top-level `App` string only (any other value gives `?`); nothing but white space may follow the object. The receiver's Power Savings setting follows the same rule since the follow-up round (only the top-level `Power` object's own `powerSavings`; before, C read the keys anywhere in the document and could warn that Power Savings was on when bridge.py read no setting) | `test_core_parity.test_helpers` (fixed cases) and `test_announcement_structure_fuzz` (random nested, repeated and escaped keys, and cut-off announcements, the three readers compared) | Done |
| O12 (open, follow-up round: Doc 9871 is not self-consistent here) | ADS-R surface operational status, ME bit 20: C.4.4.7 says bit 20 of the ADS-R capability class conveys NIC supplement-B, for the operational status in general; Table C-24 makes ME bit 20 of every version 2 surface status NIC supplement-C. Surface NIC uses supplements A and C, not B. The bridges read it as supplement-C for ADS-R as for ADS-B (unchanged) | Doc 9871 C.4.4.7, Tables C-23, C-24 and C-28 | Needs Doc 9871 Amendment 2, DO-260B/C, or an ADS-R ground-station recording to decide; until then the Table C-24 reading stands |

## 7. Target table: admission and eviction (pass 4, recorded from the design; provisionally ratified after the closure phase)

No specification covers this; it is product design, recorded here from the design comments in `core/sbcore.c`
and `bridge.py` so that it can be checked. Proposed for owner review; a check against it proves the design holds,
not that it is the right design.

The table holds `SB_MAX_TARGETS` targets (1024; 256 in microcontroller builds; the Python bridge 1024). A target
silent for more than 60 s is removed. When a message arrives from an address not in the table:
1. A free slot, if any, is used (the lowest).
2. Otherwise a victim is chosen by this order (first that applies, ties to the lowest slot):
   a. a target not being reported (lost, stale beyond the output staleness, or never positioned and first heard
      10 s ago or more), the one heard least recently;
   b. when more than 32 targets in the table (the newcomer not counted) are still collecting their first
      position (first heard under 10 s ago, no position yet: "acquiring"), an acquiring target: one not sure now
      (rule 4) before one that is, then the one first heard earliest;
   c. a positioned, reported target: the one farthest from the reference (ownship or `--ref`); without a reference,
      the one heard least recently;
   d. an acquiring target (when 32 or fewer are acquiring), in the order of 2b.
3. When the victim chosen under 2b was first heard under 2 s ago, the newcomer is refused instead (so newcomers
   cannot evict each other faster than any can collect a pair), unless the newcomer's own message places it at
   once (only UAT since the closure phase: a 1090ES newcomer needs an even/odd pair, section 6), or (follow-up
   round) the newcomer's distance is sure and the victim is not sure now (rule 4). After a refusal, newcomers that
   cannot be placed at once are refused without a scan until that victim has had its 2 s, unless their distance
   is sure.
4. (Follow-up round; proposed for owner ratification.) With a reference, when the victim chosen under 2c is a reported target
   (the farthest), the newcomer is admitted only if it is known to be nearer than that victim; otherwise it is
   refused and nothing changes. Its distance comes from the message itself: a UAT position, or one 1090ES
   airborne or surface position decoded against the reference (`newcomer_nm`). A message without a position
   (identification, velocity, status), or one that decodes outside the coordinate range, is refused; the
   aircraft is admitted at its next position message. The one-message decode picks the candidate nearest the
   reference, so the aircraft is at least that far; it is exactly that far within half a CPR zone (180 NM
   airborne, 45 NM surface), else one zone (360 or 90 NM) farther. The distance is **sure** for an airborne message
   under 60 NM: an alias would then lie beyond 300 NM, outside radio range (the global-fix
   limit). A surface estimate is never sure. The estimate only ranks the newcomer and is never reported (O2
   stands). Without a reference rule 4 does not apply and no distance is sure.
   **Sure now** (follow-up round 2; the owner approved rule 4's intent, not the tier fixed at admission): a target
   in the table without a position is sure now when its latest 1090ES position message, decoded against the
   reference in use when it arrived, was sure, and the reference in use now is the same one (ownship, or `--ref`).
   Each position message measures it again, in either direction: a sure one makes it sure (also a target first
   heard by an identification), a far one or a surface one makes it unsure. A message without a position leaves
   it. When the reference changes between ownship and `--ref`, or none is left, the evidence is stale: the target
   is not sure until a position message measures it against the new reference. The tier is read only while the
   target is acquiring, so its evidence is never older than 10 s (ownship moving in that time does not count as a
   change). A UAT newcomer is placed by its own message (its latitude field cannot leave +-90 degrees), so it is
   never acquiring and needs no tier: the clause that made a UAT distance sure had no effect and was removed.
   Why: before rule 4, every newcomer replaced the farthest reported target, whatever its own distance. In a sky
   with more aircraft than slots the far aircraft displaced each other, the table filled with targets that had
   no position yet (2b), and a near newcomer waited for a slot behind them (median 21 s at 1.5 times the
   1024-slot capacity, 56 s at 3 times). Rule 4 ranks admission by the same measure as eviction (distance), so a
   far aircraft cannot displace a nearer one, and an aircraft is kept out only while every reported target is
   nearer. An unsure estimate can be the alias of an aircraft beyond 180 NM that looks nearer than the farthest
   reported target; such aliases still cycle through the table, as before, but under rules 2b and 3 they give way
   to any newcomer with a sure distance, so they cannot hold up near traffic. That is the intended priority, not starvation: an aircraft closing in is admitted once it is nearer
   than the farthest reported target, and any free slot (rule 1) or unreported victim (2a) is taken by whoever
   arrives first.
The newcomer takes the victim's slot. "Lost" applies to 1090ES only (`core/sbcore.h`); a rejected UAT position
is dropped and the target keeps its last one. Removal after 60 s of silence happens at the output tick.
**Saturation evidence** (after the closure phase; a busy sky simulated against the C core for both capacities,
1.5 and 3 times more 1090ES aircraft than slots, a third of them within 50 NM, 10% message loss, churn of 0.05% and
0.5% per second): an aircraft within 20 NM that was being reported was never dropped while it kept transmitting,
in every scenario; the table gives way at the far end (beyond 100 NM at 1.5 times the capacity; beyond 50 NM
with 1024 slots and beyond 20 NM with 256 slots at three times).
What saturation cost before rule 4 was admission: a newcomer near ownship waited behind far aircraft that were
evicted and came straight back, a median of 21 s at 1.5 times the 1024-slot capacity and 56 s at 3 times (11 s and
34 s for 256 slots at 1.5 and 3 times; few samples). With rule 4 (follow-up round; same simulation, 300 s per
scenario, both churn rates): every aircraft appearing within 50 NM was reported within 4 s (median 1 s) in every
scenario, coverage within 50 NM is 100% (98.2% in 20 to 50 NM with 256 slots at 3 times, where the table's far edge
lies), no reported aircraft within 50 NM was dropped except at that edge; at 1.5 times, coverage from 50 to 100 NM
is 97 to 100% (90 to 98% before); at 3 times, aircraft beyond about 50 NM (1024 slots) or 20 NM (256 slots) are
kept out while nearer ones fill the table, as the priority intends. Below capacity nothing changes.
Boundaries: 32 and 33 acquiring targets; first heard 10 s ago (acquiring ends at 10 s); residence 2 s; 60 s silence;
the output staleness; equal keys (lowest slot).
