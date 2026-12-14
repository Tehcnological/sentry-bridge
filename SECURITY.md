# Security policy

## Reporting a problem

Please report security problems privately, not in a public issue: open the repository's
**Security** tab and choose **Report a vulnerability**. Include what you found, the version and
platform, and steps to reproduce it if you can.

You should get a reply within a week. Fixes go into the next release, and the report is credited
unless you ask otherwise.

## Supported versions

Only the latest release gets fixes. Please check that a problem still happens there first.

## Scope

Sentry Bridge runs on the Sentry's own WiFi network, which is open by default and whose web
interface has no password. Anyone who joins that network can change the Sentry's settings or send
it data, whatever Sentry Bridge does; setting a WiFi password on the Sentry is the protection
against that.

Sentry Bridge trusts that network. It receives the Sentry's GDL90 (UDP port 4000 by default) and EFB
announcements (UDP port 63093) from it. It uses only data whose source address is the
Sentry's (192.168.4.1 by default), but a UDP source address is easy to forge, so a device on the same network
can make the bridge show false traffic, or with `--relay` a false ownship position. That device could equally
send false GDL90 straight to the EFB. Any device on the network can also announce itself as an EFB, so check
that an EFB found this way is yours before sending traffic to it. The SBS feed listens only on this computer
unless `--sbs-bind` says otherwise.

Reports about Sentry Bridge itself are welcome, for example a way to make it send
data somewhere it should not, crash it from the network, or reach its control page from another
device.

Sentry Bridge gives advisory information only and is not certified for navigation or collision
avoidance.
