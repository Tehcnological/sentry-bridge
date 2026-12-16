# Sentry Bridge

[![Latest release](https://img.shields.io/github/v/release/Tehcnological/sentry-bridge?label=release)](https://github.com/Tehcnological/sentry-bridge/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/Tehcnological/sentry-bridge/total)](https://github.com/Tehcnological/sentry-bridge/releases)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Android%20%7C%20iOS-informational)](#download)
[![License](https://img.shields.io/github/license/Tehcnological/sentry-bridge)](LICENSE)
[![Last commit](https://img.shields.io/github/last-commit/Tehcnological/sentry-bridge)](https://github.com/Tehcnological/sentry-bridge/commits/master)
[![Open issues](https://img.shields.io/github/issues/Tehcnological/sentry-bridge)](https://github.com/Tehcnological/sentry-bridge/issues)

Sentry Bridge lets you see traffic from a uAvionix/ForeFlight **Sentry** or **Sentry Plus** ADS-B receiver in
EFB apps other than ForeFlight, such as Garmin Pilot, FltPlan Go or AvareX.

Normally the Sentry talks only to ForeFlight, over an encrypted link. It also has a little-known
**Compatibility Mode**, first documented by
[foreflight-sentry-decryption](https://github.com/CA796CE/foreflight-sentry-decryption). It has a
switch in the Sentry's web settings, but it turns itself off every time the Sentry powers up;
Sentry Bridge turns it back on for you. In Compatibility Mode the Sentry sends GPS in the standard
GDL90 format that other apps understand, but traffic in a raw form those apps cannot use. Sentry
Bridge reads that raw traffic, decodes it, and sends it on to your EFB as standard GDL90 traffic
reports. It does not decrypt the ForeFlight link.

```
Sentry (Compatibility Mode)  ──WiFi──▶  Sentry Bridge  ──WiFi──▶  your EFB app
```

## Download

**iPhone and iPad: 0.5.1. Windows and Android: 0.5.0.** This patch updates only the iPhone and iPad app.
All downloads are on the [Releases page](https://github.com/Tehcnological/sentry-bridge/releases).

| Platform | What to download | Guide |
|---|---|---|
| Android 8+ | [`sentry-bridge.apk`](https://github.com/Tehcnological/sentry-bridge/releases/download/v0.5.0/sentry-bridge.apk) | [Android](docs/Android.md) |
| Windows 10/11 | [`sentry-bridge-gui.exe`](https://github.com/Tehcnological/sentry-bridge/releases/download/v0.5.0/sentry-bridge-gui.exe) | [Windows](docs/Windows.md) |
| iPhone, iPad (iOS 26+) | [`sentry-bridge.ipa`](https://github.com/Tehcnological/sentry-bridge/releases/download/v0.5.1/sentry-bridge.ipa), installed by sideloading | [iPhone and iPad](docs/iOS-Sideload.md) |
| macOS, Linux | no download; unmaintained ([open an issue](https://github.com/Tehcnological/sentry-bridge/issues) if you would use it) | |
| Small WiFi boards (ESP32-C3, Pico W, Pico 2 W) | build from source; experimental | [Small-board firmware](docs/Firmware.md) |

On iPhone or iPad, add the Sentry Bridge source to your sideloading app to install it and get updates:

<p align="center">
  <a href="https://tehcnological.github.io/sentry-bridge/add-source.html?app=sidestore"><img alt="Add to SideStore" src="https://img.shields.io/badge/Add_to-SideStore-7C3AED?style=for-the-badge"></a>
  <a href="https://tehcnological.github.io/sentry-bridge/add-source.html?app=altstore"><img alt="Add to AltStore" src="https://img.shields.io/badge/Add_to-AltStore-018084?style=for-the-badge"></a>
  <a href="https://tehcnological.github.io/sentry-bridge/add-source.html?app=feather"><img alt="Add to Feather" src="https://img.shields.io/badge/Add_to-Feather-E8590C?style=for-the-badge"></a>
</p>

## Quick start

1. Connect the device running Sentry Bridge to the Sentry's WiFi (named like `SentryPlus_XXXX`).
2. Open Sentry Bridge and choose where your EFBs run:
   - **This device**: the EFB is on the same tablet or computer (not available on Android).
     Only one EFB app on it receives the traffic; close the others.
   - **Other devices**: EFBs on other devices on the Sentry's WiFi. Add each IP address, or tap
     **Find EFB** to look them up.

   Up to 16 other devices are fed at once, and on Windows, iPhone and iPad this device too.
3. On iPhone or iPad, answer the **Background running** prompt if shown. **Background audio** is
   recommended where offered. Allow **Local Network** access and notifications. Then press **Start**.
4. In your EFB, select a **Stratux** or **GDL90** device as the traffic source (UDP port 4000).
5. Once, in **Settings → Open Sentry web settings**, turn off the Sentry's **Power Savings**.
   Otherwise the Sentry switches itself off after 30 minutes without ForeFlight connected.

The Sentry returns to ForeFlight mode every time it powers up. With **Automatic restoration** on
(the default), Sentry Bridge switches it back to Compatibility Mode by itself.

## What to expect

- Traffic and GPS reach your EFB, and weather data is passed on (weather display in EFBs is not yet
  confirmed). The Sentry's attitude (AHRS), carbon monoxide, temperature, barometric and battery
  data do not reach the EFB, because Compatibility Mode does not include them.
- Sentry Bridge shows the Sentry's **battery, CO level, temperature, humidity, pressure, pressure
  altitude, light and uptime** on its own screen and warns
  when CO reaches the Sentry's alarm level (50 ppm if the Sentry reports none).
- Testing so far covers the Sentry Plus with ForeFlight, Garmin Pilot, AvareX and FltPlan Go on an
  iPad, the iPhone app (0.5.0) with several EFB apps on an iPhone 17, forwarding in the background for
  about 40 minutes, and the Windows app with a Sentry Plus. Details and known limits are in
  [Compatibility](docs/Compatibility.md).

On iPhone and iPad, **GPS cross-reference** can compare this device's position with the Sentry's
and show a warning in Sentry Bridge. It needs location access set to **Always** for background use.
It never sends the device's position to the EFB or corrects the Sentry's position. Available background
options depend on the installed version. iOS can still stop the bridge; check fresh data in the EFB
after switching apps or reconnecting. Read the
[iPhone and iPad limitations](docs/Compatibility.md#iphone-and-ipad), including the hardware checks
that remain open for the new background options.

**Safety:** Sentry Bridge gives advisory information only. It is not certified for navigation or
collision avoidance and does not replace see-and-avoid, required equipment or a weather briefing.

## Roadmap

No dates, and plans can change. To ask for something or to help,
[open an issue](https://github.com/Tehcnological/sentry-bridge/issues).

- **Sentry Bridge Lite on the App Store.** A version for iPhone and iPad that uses Bridge Session
  instead of silent background audio. Not available on the App Store yet.
- **Small WiFi boards.** Firmware for the ESP32-C3, Pico W and Pico 2 W is in the source but not yet
  tested with a Sentry. Once it is, it becomes a release download. A board with a screen and a case,
  the LilyGO T-Dongle, is the next target.
- **Links to Hidden Pages.** Find and link to all hidden pages in the Sentry's web settings.
- **Device names in Find EFB.** Show each device's network name, such as "Pilot's iPad", instead of
  "Device" for EFBs that do not announce themselves. Devices that do not answer still show "Device".

## More

- [Documentation index](docs/Home.md)
- [Privacy](docs/Privacy.md): traffic is processed on your device; nothing is sent to the project.
- [Building from source](docs/Building.md)
- [Contributing](CONTRIBUTING.md): issues, pull requests and the ground rules.

## License

Sentry Bridge is **GPL-3.0-only**, with an additional permission for the small-board firmware; see
[LICENSE](LICENSE) and [NOTICE](NOTICE.txt). Third-party components keep their own licenses; see
[Credits and legal](docs/Credits-and-Legal.md). Copyright Christopher DeFoe. See
[CONTRIBUTING.md](CONTRIBUTING.md) before sending changes.

Not affiliated with or endorsed by uAvionix, ForeFlight or any EFB vendor; product names belong to
their owners. Sentry Bridge uses the Sentry's own Compatibility Mode. It does not decrypt the
ForeFlight link or change the Sentry's firmware.
