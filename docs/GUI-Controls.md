# Controls

The Windows and Android apps share the same three screens: **Bridge**, **Settings** and
**Diagnostics**. The iPhone and iPad app has its own design with the main controls.

## Bridge

| Control | What it does |
|---|---|
| Start / Stop | Starts or stops forwarding traffic to the EFB |
| This device | Sends to an EFB on this computer as well. Not offered on Android or Linux, where an EFB cannot share the Sentry's connection |
| Other devices | Up to 16 EFB addresses on the Sentry's WiFi, all fed at once. **Add** puts an address on the list, **Remove** takes it off. While forwarding, each shows answering, not answering or not seen yet |
| Find EFB | Lists EFBs that announce themselves on the WiFi, and the other devices that answer on it ("Device"); **Add** puts one on the list, a listed one shows **Added** |
| Check setup | Checks the addresses and port before you start |
| Status | Receiver state, GPS, traffic count, weather frames and time since the last packet |
| Battery, CO, Temperature and other readings | The Sentry's own readings, while forwarding (listed in `config/sensors.json`). CO turns red at the Sentry's alarm level |

## Settings

| Control | What it does |
|---|---|
| Compatibility Mode | Switches the Sentry's Compatibility Mode on or off |
| Automatic restoration | Switches Compatibility Mode back on after the Sentry restarts. Keep it on |
| Open Sentry web settings | Opens the Sentry's own settings page, for example to turn off Power Savings |
| Read receiver | Reads the Sentry's status and settings |
| Mode verification | Whether to back up the Sentry's settings and confirm the change from received data, and for how long |
| Bridge settings | Receiver address and ports, EFB UDP port, Ownship ICAO, relay of the Sentry's GPS frames, a fallback position, how long aircraft stay listed, and report intervals. Stop the bridge to change them |
| Save flight logs | After each Stop, saves a GPX and a KML file of this aircraft's track and the traffic within 10 NM, from the Sentry's GPS, to Diagnostics > Files. Altitudes are pressure altitude. Off by default |
| Traffic callouts | While forwarding, speaks traffic that comes within 2 NM and 1000 ft of this aircraft, once per approach: for example "Traffic, 2 o'clock, 1.5 miles, 500 feet above". Uses the Sentry's GPS position, altitude and track, and stays silent while the Sentry reports that position's integrity or accuracy as unknown or degraded (NIC or NACp below 5); ground traffic and aircraft without an altitude are not called out. On the desktop the open page speaks, so keep it visible; on Android the device's text-to-speech engine speaks, also with the screen off. Off by default |
| Check for updates | Once a day, while stopped, asks GitHub whether a new version exists and shows a link. Never downloads anything. On by default on Windows, off on Android |
| Appearance | Light or dark theme and motion; on Android, the Material style |
| Privacy, Licenses | The privacy policy and license texts, available offline |
| Exit Sentry Bridge | Stops the bridge and closes the app (Windows) |

## Diagnostics

| Tool | What it does |
|---|---|
| Receiver tools | Read the Sentry's status, back up its settings, check which mode it is in, list and download its stored logs |
| Range | How far the Sentry hears aircraft: the farthest aircraft heard directly in each 10° bearing since Start, for 1090ES and UAT. TIS-B and ADS-R are left out, since a ground station rebroadcasts them. Needs the Sentry's GPS fix or a reference position |
| Sensor history | Battery, CO and temperature since Start, one point a minute (CO is the highest reading in each minute). Kept in memory until the next Start, for up to 10 hours |
| Packet capture | Record the Sentry's data to a file, or analyze a recording (also pcap and pcapng files) |
| Weather comparison | Compare weather frames from the Sentry with what reached the EFB |
| WebSocket diagnostics | Record one of the Sentry's live data feeds, for example `/stats` |
| Simulator | A simulated Sentry with traffic, for trying the app without hardware. Its output stays on this device |
| Files | Download or delete saved flight logs, recordings, reports, backups and logs |
| Bridge log, Last result | What the bridge has been doing, and the result of the last tool |

Recordings and backups can contain positions and aircraft identifiers; see [Privacy](Privacy.md).

## iPhone and iPad

The iPhone and iPad app uses these controls. The available background choices depend on your version.

| Control | What it does |
|---|---|
| Start / Stop | Starts or stops forwarding to the listed EFBs. Stop also ends background audio and location updates |
| This device | Sends to an EFB on this iPhone or iPad as well |
| EFB addresses | Up to 16 EFB addresses on the Sentry's WiFi, all fed at once. **Add** (or Return) puts an address on the list, **Remove** takes it off. While forwarding, each shows answering, not answering or not seen yet while the receiver is on the WiFi, and not reachable when sending to it fails |
| Find EFB | Lists devices on the Sentry's WiFi; **Add** puts one on the list. A result called Device is not necessarily an EFB; confirm its address |
| Restore Compatibility Mode | Requests the Sentry mode the bridge needs. Leave it on |
| Save flight logs | As on the other platforms; the files are listed under Flight logs in Diagnostics, to share or delete |
| Traffic callouts | As on the other platforms, in versions with background audio. Speech mixes with your EFB's audio and continues in the background |
| Background running | Chooses what keeps forwarding when you switch apps. Stop before changing it |
| Background audio | Plays silence to help keep the bridge running alongside your EFB; phone calls interrupt it |
| GPS cross-reference | Adds a comparison with this device's GPS and on-screen warnings. Needs Always location for background use. It never changes the position or traffic sent to the EFB |
| Bridge Session / Session length | Where offered, asks iOS for background time, up to four hours. iOS may refuse it or end it early |
| Keep screen awake while visible | Keeps the display awake while Sentry Bridge is on screen; it does not keep the app running after you leave it |
| Battery, CO, Temperature and other readings | The Sentry's readings on the bridge screen. CO warns at the Sentry's alarm level, read from its settings at each connection (50 ppm if it reports none) |
| Diagnostics | Shows recent bridge events for troubleshooting, the range plot and the sensor history (as in Diagnostics above) |
| Demo with sample data | Shows simulated data inside Sentry Bridge only; sends nothing to an EFB |

For setup, lost-data warnings and the limits of the new background options, read
[iPhone and iPad compatibility](Compatibility.md#iphone-and-ipad).

## For developers

- **Run from source:** on Windows, double-click `Run-Gui.cmd`. On macOS or Linux (unmaintained and
  untested; [open an issue](https://github.com/Tehcnological/sentry-bridge/issues) if you would use it), run `python tools/gui_server.py --open`. The app is a local web server at `http://127.0.0.1:8766/`. It
  uses the C decoder when the compiled library is present, otherwise the Python one.
- **Access:** the server listens only on this computer. Every request needs a per-launch session
  token, handed to the browser through a one-time launch code. This does not protect against other
  programs running as the same user.
- **Data:** saved files live in `%LOCALAPPDATA%\SentryBridge` (packaged Windows app),
  `.local-tools/gui-data/` (from source) or app storage (Android). Captures are limited to 32 MiB and the
  file list to 100 files.
- **Layout preview:** `python tools/preview_ui.py --port 8765` serves the screens with sample data,
  without a receiver.
