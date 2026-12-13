# Command-line tools

Most people should use the app. These tools are for running the bridge without a window, scripting,
and investigating the Sentry. The Python tools need the packages in `requirements.txt`.

## sentry-bridge / bridge.py

The bridge without a window, for developers. `sentry-bridge` is the native build (from `cli/`; it is
not a release download); `bridge.py` is the Python version. Both take the same options and produce the same output.

```
sentry-bridge [--listen-port N] [--sentry-ip IP] [--dest HOST:PORT ...] [--relay]
              [--ownship-icao HEX] [--ref LAT,LON] [--stale S] [--interval S]
              [--stats-every S] [--announce-port N] [--auto-enable] [--http-port N]
              [--sbs PORT] [--sbs-bind IP] [--json FILE]
```

| Option | Default | Meaning |
|---|---|---|
| `--dest HOST:PORT` | required without `--sbs` or `--json` | Where to send GDL90 (an EFB's address and port). Repeat for several EFBs. Broadcast addresses are refused |
| `--auto-enable` | off | Switch Compatibility Mode back on when the Sentry powers up in ForeFlight mode |
| `--relay` | off | Also pass on the Sentry's own GPS and heartbeat frames, for an EFB on another port |
| `--ownship-icao HEX` | none | Your aircraft's ICAO address, so it is not shown as traffic |
| `--listen-port N` | 4000 | UDP port the Sentry sends to |
| `--sentry-ip IP` | 192.168.4.1 | Accept data only from this address (`''` accepts any) |
| `--http-port N` | 80 | The Sentry's web port |
| `--ref LAT,LON` | none | A position to use while the Sentry has no GPS fix, or one whose integrity it reports as unknown (NIC 0): decimal degrees, no spaces, latitude -90 to 90, longitude -180 to 180. For a negative latitude with `bridge.py`, write `--ref=-33.9,151.2` |
| `--stale S` | 15 | Drop an aircraft S seconds after its last position; altitude, speed, track and vertical rate each also drop S seconds after their own last update |
| `--interval S` | 1 | Seconds between traffic reports |
| `--stats-every S` | 10 | Seconds between status lines |
| `--announce-port N` | 63093 | Listen for EFB announcements, for information only (0 = off) |
| `--sbs PORT` | off | Serve traffic as SBS (BaseStation) text on this TCP port; 30003 is the usual one. See [Traffic feeds](#traffic-feeds-sbs-and-aircraftjson) |
| `--sbs-bind IP` | 127.0.0.1 | Address `--sbs` listens on |
| `--json FILE` | off | Rewrite FILE as a dump1090-style `aircraft.json` every interval |

`bridge.py` also has `--log-raw FILE` to record every received datagram.

Examples:

```bash
# EFB on another device on the Sentry's WiFi
sentry-bridge --dest 192.168.4.20:4000 --auto-enable

# EFB on the same computer, sharing port 4000
sentry-bridge --relay --dest 127.0.0.1:4000 --auto-enable

# EFB on the same computer, listening on port 4001 instead
sentry-bridge --relay --dest 127.0.0.1:4001 --auto-enable
```

On Linux, sharing port 4000 works only if the EFB allows it; otherwise the bridge says so and the EFB
needs another port. If your own aircraft shows up as traffic, the bridge logs its ICAO address (when the Sentry reports its
GPS accuracy as under 0.1 NM, NACp 7 or better); restart with `--ownship-icao`.

Every 10 seconds the bridge prints a status line such as:

```
mode=PUBLIC dgrams=926 ... targets=16 positioned=13 (uat 2) sent=2200 ...
```

`mode` is `PUBLIC` (Compatibility Mode), `ENCRYPTED` (ForeFlight mode: nothing to bridge) or `?`.

### Traffic feeds: SBS and aircraft.json

Two optional outputs let map and logging tools show the same traffic the EFB gets. Both carry only
aircraft the bridge is reporting, with the same `--stale` rules, and neither needs `--dest`.

- `--sbs PORT` serves SBS-1 (BaseStation) text over TCP, the format dump1090 offers on port 30003 and
  Virtual Radar Server and many loggers read. Each interval every reported aircraft gets
  an `MSG,1` line (callsign, when known), an `MSG,3` line (airborne position and altitude) or `MSG,2`
  (on the ground), and an `MSG,4` line (speed, track and vertical rate, when known). Up to 8 clients; a client
  that falls behind is disconnected.
- `--json FILE` rewrites FILE every interval in the shape of dump1090's `aircraft.json` (`now`,
  `messages` and an `aircraft` list with `hex`, `type`, `flight`, `alt_baro`, `gs`, `track`, `baro_rate`,
  `lat`, `lon`, `seen_pos`, `seen`). An aircraft that reports airspeed and heading instead of ground speed
  and track gets `ias` or `tas` and `mag_heading` or `true_heading`; SBS lines leave those fields empty.
  It is written to `FILE.tmp` and renamed, so a reader never sees half a
  file. Point a web map such as tar1090 at the folder that holds it.
  `type` follows the GDL90 address type: `adsb_icao`, `adsb_other`, `tisb_icao` or `tisb_other`. Unlike
  dump1090, an ADS-B transmitter that is not a transponder (DF18 with an ICAO address) is `adsb_icao`, not
  `adsb_icao_nt`, and ADS-R is not told apart. tar1090 shows both as ADS-B; only its optional ground-vehicle and
  non-transponder filters use `adsb_icao_nt`.

`--sbs` listens on 127.0.0.1, so only programs on the same computer can connect. The bridge usually runs on
the Sentry's WiFi, which other devices can join, and the feed has no password. To serve another computer,
give its network address with `--sbs-bind`, for example `--sbs-bind 0.0.0.0` for every address, only on a
network you trust.

Virtual Radar Server on the same computer:

```bash
sentry-bridge --sbs 30003 --auto-enable
```

In Virtual Radar Server, open **Tools → Options → Receivers**, add a receiver with format **BaseStation**,
connection type **Network**, address `127.0.0.1` and port `30003`, and set the receiver's location for the map.
The bridge can still send GDL90 to an EFB at the same time with `--dest`.

```
MSG,3,1,1,A12345,1,2026/12/08,14:03:22.120,2026/12/08,14:03:22.120,,4500,,,40.10001,-100.03699,,,,0,,0
```

## sentry_ctl.py (sentry-ctl.exe)

Reads and changes the Sentry's settings. Run it on a computer connected to the Sentry's WiFi.

| Command | What it does |
|---|---|
| `status` | Firmware versions, WiFi name, connected clients |
| `backup` | Save the Sentry's status and settings to `backups/` |
| `check` | Listen for 8 seconds and report the mode: `ENCRYPTED` or `PUBLIC` |
| `enable` | Back up, switch Compatibility Mode on, and confirm |
| `disable` | Switch it off (back to ForeFlight mode); a power cycle does the same |
| `logs [--get all]` | List, and optionally download, the Sentry's stored logs |

## capture.py

Records and analyzes the Sentry's data, for example to report a new firmware version.

```bash
python3 capture.py record -o capture.jsonl --seconds 600
python3 capture.py analyze capture.jsonl --report report.txt   # also reads pcap and pcapng
```

The report lists every message type, its rate, the decoded traffic, and which bytes change in
messages that are not understood yet. It leaves out your own position, address and callsign unless you
add `--show-ownship`. Do not share raw recordings publicly: they contain your position.

## ws_probe.py

Records one of the Sentry's live data feeds and lists every field it carries. Read-only.

```bash
python3 ws_probe.py --seconds 120                 # the status feed behind the Sentry's web page
python3 ws_probe.py --path /stats --seconds 30    # battery, CO, temperature and other statistics
```

## tools/check_weather.py

Checks that weather frames reached the EFB unchanged, by comparing a recording of the Sentry's data
with a recording of the bridge's output:

```bash
python3 tools/check_weather.py receiver.jsonl efb.jsonl --report dist/weather-check.json
```

Exit code 0 means the frames match, 1 a mismatch, 2 no weather to compare or an error. It checks the data, not how
an EFB displays it.

## sim.py

A simulated Sentry in Compatibility Mode, for testing without hardware:

```bash
python3 bridge.py --sentry-ip 127.0.0.1 --dest 127.0.0.1:4100 &
python3 sim.py --dest 127.0.0.1:4000          # --uat adds UAT traffic, --fisb a weather frame
```

## sbdecode

A general-purpose decoder built from the same C core as the bridge. It reads 1090ES and UAT ADS-B
messages from any receiver, one per line on standard input, and prints one JSON object per decoded
message. It is built with the native bridge ([Building](Building.md)) and is not in the release downloads.

| Input line | Source |
|---|---|
| `*8D4840D6202CC371C32CE0576098;` | 1090ES in AVR format: dump1090 port 30002, rtl_adsb |
| `@0123456789AB8D4840D6...;` | AVR with dump1090's 12 MHz receive timestamp, which sbdecode uses as the message time |
| `8D4840D6202CC371C32CE0576098` | 1090ES as bare hex |
| `-0B28...;rs=1;` | UAT downlink in dump978 format, a corrected payload or a raw FEC block |

Short Mode S messages, UAT uplinks and other lines are skipped, as are 1090ES messages whose parity
does not check. Positions use the bridge's tracker: a 1090ES target gets `lat` and `lon` once an even
and an odd position message arrive within 10 seconds. `--ref LAT,LON` gives the receiver's position, in the
same format as the bridge's `--ref`: positions more than 300 NM from it are rejected, and a surface target (on
the ground) is placed only with it, since a surface pair leaves the hemisphere and the 90-degree longitude
quadrant open and the reference picks them. A single message never places a new aircraft: one message is right
only within 180 NM (45 NM on the surface) of a reference, and a receiver cannot know a new target is that close.

Lines without a timestamp are timed as they arrive, which suits a live stream. To replay a saved capture
with its real timing, save it with timestamps (`@` lines, as dump1090 writes them with its `--mlat` option); without timestamps a replay reads too fast for later positions to pass the
tracker's speed check.

```bash
nc localhost 30002 | build/sbdecode --ref=52.2,3.9
# {"type":"1090es","icao":"40621D","df":17,"tc":11,"addr_type":0,"alt_ft":38000,"cpr":"odd","surface":false,"lat":52.265780,"lon":3.938913}
```

`--sbs-out` prints SBS (BaseStation) lines instead, the same lines as the bridge's `--sbs` feed: after each
message, the lines of the aircraft it belongs to, once that aircraft has a position.

```bash
nc localhost 30002 | build/sbdecode --sbs-out
# MSG,3,1,1,40621D,1,2026/12/08,14:03:22.120,2026/12/08,14:03:22.120,,38000,,,52.26578,3.93891,,,,0,,0
```

## License texts

`sentry-bridge --license` and `sentry-ctl --license` print the license texts. The app shows them in
**Settings → Licenses**.
