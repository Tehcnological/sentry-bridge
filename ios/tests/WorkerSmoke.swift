import Foundation

@main struct WorkerSmoke {
    static func main() {
        guard CommandLine.arguments.count >= 4 else { exit(2) }
        // The app bundles config/sensors.json; this host binary reads it from the checkout.
        let sensors = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../config/sensors.json")
        ReceiverReadings.table = try! JSONDecoder().decode([Sensor].self, from: Data(contentsOf: sensors))
        let mode = CommandLine.arguments.count > 3 ? CommandLine.arguments[3] : "replay"
        var settings = BridgeSettings()
        settings.source = "127.0.0.1"; settings.thisDevice = true
        settings.inputPort = CommandLine.arguments[1]; settings.outputPort = CommandLine.arguments[2]
        if mode == "invalid" { settings.source = "invalid" }
        // Exercise the exact settings and status logic used by the SwiftUI model.
        guard BridgeSettings().experiment else { print("FAIL: the earlier Bridge Session switch must default on"); exit(1) }
        // Settings saved by earlier builds keep their saved choice.
        let saved = try! JSONEncoder().encode({ var old = BridgeSettings(); old.experiment = false; return old }())
        guard (try? JSONDecoder().decode(BridgeSettings.self, from: saved))?.experiment == false else { print("FAIL: saved Bridge Session choice lost"); exit(1) }
        var route = BridgeSettings()
        guard route.sharesInput else { print("FAIL: default route must share UDP 4000 on this device"); exit(1) }
        route.setThisDevice(false)
        guard route.destinations.isEmpty, route.outputPort == "4000", !route.sharesInput,
              route.routeError == "Turn on This device or add an EFB address." else { fail("This device off with no address") }
        route.inputPort = "14000"; route.setThisDevice(true)
        guard route.destinations == ["127.0.0.1"], route.outputPort == "14000", route.sharesInput, route.routeError == nil else { exit(1) }
        // Listed EFBs on other devices share the output port, so the switch leaves it alone while any are listed.
        var listed = BridgeSettings(); listed.inputPort = "14000"; listed.setThisDevice(false)
        _ = listed.addEFB("192.168.4.20"); listed.setThisDevice(true)
        guard listed.outputPort == "4000", listed.destinations == ["127.0.0.1", "192.168.4.20"] else { fail("This device on moved the port of listed EFBs: \(listed.outputPort)") }
        listed.outputPort = "4001"; listed.setThisDevice(false)
        guard listed.outputPort == "4001" else { fail("This device off reset the port of listed EFBs: \(listed.outputPort)") }
        route.outputPort = "14001"
        guard !route.sharesInput else { print("FAIL: a different local port must stay exclusive"); exit(1) }
        route.outputPort = "014000"
        guard route.sharesInput else { print("FAIL: equal ports written differently must share"); exit(1) }
        route.source = "127.0.0.1"
        guard !route.contactsReceiver else { print("FAIL: no receiver HTTP to a loopback source"); exit(1) }
        route.source = "192.168.4.1"
        guard route.contactsReceiver else { exit(1) }
        // Several EFBs (tools/routes.py wording): Add trims and refuses duplicates, unusable addresses and a 17th;
        // This device comes first; Start refuses a list saved with a duplicate.
        var list = BridgeSettings()
        guard list.addEFB(" 192.168.4.20 ") == nil, list.addEFB("192.168.4.20") == "192.168.4.20: listed twice.",
              list.addEFB("") == "Enter the EFB device's IPv4 address.",
              list.addEFB("efb.local") == "efb.local: Enter a valid IPv4 address, not a hostname.",
              list.addEFB("192.168.4.1") == "192.168.4.1: Use the other EFB device's unicast IPv4 address.",
              list.addEFB("224.0.0.1") == "224.0.0.1: Use the other EFB device's unicast IPv4 address.",
              list.destinations == ["127.0.0.1", "192.168.4.20"], list.routeError == nil else { fail("EFB list Add rules: \(list.addresses ?? [])") }
        for host in 21...35 { guard list.addEFB("192.168.4.\(host)") == nil else { fail("Add 192.168.4.\(host)") } }
        guard list.addresses?.count == 16, list.addEFB("192.168.4.99") == "Up to 16 EFB addresses." else { fail("16 EFB addresses") }
        list.addresses = ["192.168.4.20", "192.168.4.20"]
        guard list.routeError == "192.168.4.20: listed twice." else { fail("a duplicate must stop Start") }
        var status = BridgeSnapshot(); status.age = 0; status.sendErrors = 2
        guard status.activity(since: BridgeSnapshot()) == "Output errors" else { exit(1) }
        let failed = status; status.forwarded = 1
        guard status.activity(since: failed) == "Receiving • forwarding" else { exit(1) }
        status.sendErrors += 1
        guard status.activity(since: failed) == "Forwarding • output errors" else { exit(1) }
        // Bridge Session Live Activity text: honest receiver/GPS state, never a claimed EFB receipt.
        var session = BridgeSnapshot(); session.elapsed = 125
        guard session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")) == "Waiting for receiver • 2/60 min" else { print("FAIL: waiting subtitle \(session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")))"); exit(1) }
        session.age = 0.4; session.traffic = 1234; session.forwarded = 4310
        guard session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")) == "No GPS fix • 1,234 traffic • 4,310 sent • 2/60 min" else { print("FAIL: no-fix subtitle \(session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")))"); exit(1) }
        session.gps = true
        guard session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")) == "GPS fix • 1,234 traffic • 4,310 sent • 2/60 min" else { print("FAIL: fix subtitle \(session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")))"); exit(1) }
        session.age = 8.6
        guard session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")) == "Receiver silent 8 s • 2/60 min" else { print("FAIL: silent subtitle \(session.sessionSubtitle(minutes: 60, locale: Locale(identifier: "en_US")))"); exit(1) }
        if mode == "keep-running" { keepRunningChecks(); return }
        if mode == "gps-isolation" { gpsIsolation(settings, phoneLat: Double(CommandLine.arguments[4])!, phoneLon: Double(CommandLine.arguments[5])!) }
        if mode == "rules" { routeChecks(); ruleChecks(fixtures: CommandLine.arguments[4]); return }
        if mode == "follow" { followChecks(settings); followChecks(settings, refused: true); followStaleCandidateChecks(settings); return }
        if mode == "sweep" { sweepChecks(settings); discoveryListChecks(); return }
        if mode == "follow-end" { followEndChecks(settings); return }
        if mode == "readings" { readingsChecks(settings, httpPort: UInt16(CommandLine.arguments[4])!); return }
        if mode == "lifecycle" { lifecycleChecks(settings); return }
        if mode == "http-stop" { httpStopChecks(settings, httpPort: UInt16(CommandLine.arguments[4])!); return }
        let worker = BridgeWorker()
        if mode == "discovery-receive" {
            settings.discoveryPort = settings.inputPort
            var found = false
            worker.findEFBs(settings, update: { entries in
                if entries.count == 1, entries[0].app == "Synthetic EFB", entries[0].port == 4001 { found = true }
            }, finish: { error in
                guard error == nil, found else { print("FAIL: UDP discovery receive"); exit(1) }
                print("PASS: real UDP discovery receive and deduplication"); exit(0)
            })
            dispatchMain()
        }
        if mode == "discovery" || mode == "discovery-restart" {
            settings.discoveryPort = settings.inputPort
            discoveryChecks(settings)
            let started = sbio_now()
            let completed: (String?) -> Void = { error in
                guard error == nil, sbio_now() - started < 1.5 else { exit(1) }
                // Exit cancellation releases the discovery socket before completion.
                do { let listener = try EFBListener(port: UInt16(settings.discoveryPort!)!); listener.close() }
                catch { print("FAIL: discovery socket not released"); exit(1) }
                print("PASS: \(mode) cache, filters, cap, expiry, exclusive bind and cancellation")
                exit(0)
            }
            if mode == "discovery-restart" {
                worker.findEFBs(settings, update: { _ in }, finish: { error in if error != nil { exit(1) } })
                let route = settings
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.1) {
                    worker.stop()
                    let replacement = BridgeWorker()
                    replacement.findEFBs(route, update: { _ in }, finish: completed)
                    DispatchQueue.global().asyncAfter(deadline: .now() + 0.3) { replacement.stop() }
                }
            } else {
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.3) { worker.stop() }
                worker.findEFBs(settings, update: { _ in }, finish: completed)
            }
            dispatchMain()
        }
        if mode == "prestop" { worker.stop() }
        if mode == "cancel" { DispatchQueue.global().asyncAfter(deadline: .now() + 0.5) { worker.stop() } }
        var received: UInt64 = 0, forwarded: UInt64 = 0
        let started = sbio_now()
        let duration = mode == "bench" ? 30.0 : 3.0
        worker.run(settings, duration: duration, update: { status in
            received = status.received; forwarded = status.forwarded
        }, finish: { error, completed in
            let passed: Bool
            switch mode {
            case "cancel", "prestop": passed = error == nil && !completed && sbio_now() - started < 1.0
            case "invalid": passed = error != nil && !completed
            default: passed = error == nil && completed && received > 0 && forwarded > 0
            }
            guard passed else { print("FAIL: Swift worker \(mode): \(error ?? "incorrect completion")"); exit(1) }
            // The completed worker must have released its port before this callback.
            if mode != "invalid" {
                var buffer = [CChar](repeating: 0, count: 512)
                guard let io = sbio_open("127.0.0.1", UInt16(settings.inputPort)!, "127.0.0.1", UInt16(settings.outputPort)!, &buffer, buffer.count) else {
                    print("FAIL: worker did not close sockets before completion"); exit(1)
                }
                sbio_close(io)
            }
            print("PASS: Swift worker \(mode), input \(received), sent \(forwarded), ports released")
            exit(0)
        })
        dispatchMain()
    }
    static func fail(_ message: String) -> Never { print("FAIL: \(message)"); exit(1) }
    /// Settings as an app reads them back: default settings saved, then the JSON changed (nil removes a key).
    static func saved(_ change: (inout [String: Any]) -> Void) -> BridgeSettings {
        var json = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(BridgeSettings())) as! [String: Any]
        change(&json)
        return try! JSONDecoder().decode(BridgeSettings.self, from: JSONSerialization.data(withJSONObject: json))
    }
    /// The keep-running chooser's triggers and settings migration, the refused-session fallback, the
    /// watchdog's scheduling and removal, and the GPS cross-reference rule.
    static func keepRunningChecks() {
        // Chooser triggers: nothing saved, unreadable, an older version, or a method this build lacks.
        let audio = KeepRunningChoice(method: .backgroundAudio), session = KeepRunningChoice(method: .bridgeSession, gpsCheck: true)
        guard KeepRunningChoice.load(nil, flavor: .sideload) == nil else { fail("first launch must show the chooser") }
        guard KeepRunningChoice.load(Data("not json".utf8), flavor: .sideload) == nil,
              KeepRunningChoice.load(Data(#"{"version":1,"method":"teleport","gpsCheck":false}"#.utf8), flavor: .lite) == nil else { fail("an unreadable choice must show the chooser") }
        guard KeepRunningChoice.load(Data(#"{"version":0,"method":"backgroundAudio","gpsCheck":false}"#.utf8), flavor: .sideload) == nil else { fail("an older settings version must show the chooser") }
        guard KeepRunningChoice.load(audio.encoded(), flavor: .lite) == nil, KeepRunningChoice.load(session.encoded(), flavor: .sideload) == nil else { fail("a method this flavor lacks must show the chooser") }
        guard KeepRunningChoice.load(audio.encoded(), flavor: .sideload) == audio, KeepRunningChoice.load(session.encoded(), flavor: .lite) == session else { fail("a saved choice must load") }
        // Migration: settings saved by v0.3.0 (before the chooser) still decode, keep their route and leave the choice unset.
        let v030 = Data(#"{"source":"192.168.4.1","inputPort":"4000","destination":"192.168.4.20","outputPort":"4000","sessionMinutes":120,"keepAwake":true,"experiment":false,"discoveryPort":"63093","restoreCompatibility":true}"#.utf8)
        guard var old = try? JSONDecoder().decode(BridgeSettings.self, from: v030), old.destination == "192.168.4.20", old.sessionMinutes == 120, !old.experiment else { fail("v0.3.0 settings must decode") }
        old.upgradeRoute()
        guard old.thisDevice == false, old.addresses == ["192.168.4.20"], old.destination == "192.168.4.20" else { fail("a v0.3.0 Other device route must become a one-address list") }
        for (destination, thisDevice) in [("127.0.0.1", true), ("", false)] {
            var upgraded = saved { $0["destination"] = destination; $0["thisDevice"] = nil; $0["addresses"] = nil }
            upgraded.upgradeRoute()
            guard upgraded.thisDevice == thisDevice, upgraded.addresses == [] else { fail("upgrade of destination '\(destination)'") }
        }
        var current = BridgeSettings(); current.thisDevice = false; current.addresses = ["192.168.4.30"]; current.upgradeRoute()
        guard current.thisDevice == false, current.addresses == ["192.168.4.30"] else { fail("a current route must not be rewritten") }
        guard KeepRunningChoice.preselected(nil, flavor: .sideload, legacySession: old.experiment).id == "backgroundAudio",
              KeepRunningChoice.preselected(nil, flavor: .lite, legacySession: old.experiment).id == "appOpen",
              KeepRunningChoice.preselected(nil, flavor: .lite).id == "bridgeSession",
              KeepRunningChoice.preselected(session, flavor: .lite).id == "bridgeSession+gps" else { fail("chooser preselection") }
        guard KeepRunningChoice.options(for: .sideload).map(\.id) == ["backgroundAudio", "backgroundAudio+gps"],
              KeepRunningChoice.options(for: .lite).map(\.id) == ["bridgeSession", "bridgeSession+gps", "appOpen"],
              KeepRunningChoice.options(for: .sideload).filter(\.recommended).map(\.id) == ["backgroundAudio"],
              KeepRunningChoice.options(for: .lite).filter(\.recommended).map(\.id) == ["bridgeSession"] else { fail("chooser options") }
        // A refused Bridge Session never stops the bridge.
        let foreground = KeepRunningPolicy.sessionRefused("BGTaskSchedulerErrorDomain error 1", gpsCheck: false)
        guard !foreground.background, foreground.message.contains("only while the app is open"), foreground.message.contains("Low Power Mode"),
              foreground.message.contains("error 1"), foreground.notice == .sessionRefused(gpsCheck: false) else { fail("refused session without GPS cross-reference: \(foreground)") }
        let located = KeepRunningPolicy.sessionRefused("error 1", gpsCheck: true)
        guard located.background, located.message.contains("GPS cross-reference keeps"), located.notice.body.contains("GPS cross-reference") else { fail("refused session with GPS cross-reference") }
        // Watchdog: one notification 30 s ahead, replaced every 5 s of updates, removed on Stop.
        final class Recorder: NoticePosting {
            var events: [String] = []
            func post(_ notice: DegradedNotice, after seconds: Double?) { events.append("post \(notice.id) \(seconds.map { String(Int($0)) } ?? "now")") }
            func remove(_ id: String) { events.append("remove \(id)") }
        }
        let recorder = Recorder(), watchdog = Watchdog(poster: recorder)
        for second in 0...12 { watchdog.tick(now: 100 + Double(second)) }
        guard recorder.events == Array(repeating: "post bridge.watchdog 30", count: 3), watchdog.armed else { fail("watchdog schedule \(recorder.events)") }
        watchdog.stop()
        guard recorder.events.last == "remove bridge.watchdog", !watchdog.armed else { fail("watchdog must be removed on Stop") }
        watchdog.tick(now: 113)
        guard recorder.events.last == "post bridge.watchdog 30" else { fail("watchdog must re-arm on the next run") }
        guard DegradedNotice.watchdog.title == "Sentry Bridge stopped forwarding", DegradedNotice.watchdog.body.contains("Open it") else { fail("watchdog text") }
        // Receiver silence: once per silence of 60 s while the web server answers, removed when data flows or on Stop.
        let quiet = Recorder(), silence = SilenceNotice(poster: quiet)
        silence.update(age: 59, elapsed: 200, answering: true)
        silence.update(age: 70, elapsed: 210, answering: false)
        guard quiet.events.isEmpty else { fail("silence must wait 60 s and an answering receiver: \(quiet.events)") }
        guard silence.update(age: 61, elapsed: 202, answering: true) == DegradedNotice.receiverSilent,
              silence.update(age: 90, elapsed: 231, answering: true) == nil else { fail("silence notice once: \(quiet.events)") }
        silence.update(age: 0.5, elapsed: 232, answering: true)
        guard quiet.events == ["post bridge.receiver now", "remove bridge.receiver"] else { fail("silence notice removed on data: \(quiet.events)") }
        silence.update(age: 1, elapsed: 233, answering: true)
        guard quiet.events.count == 2 else { fail("no second remove while data flows: \(quiet.events)") }
        guard silence.update(age: -1, elapsed: 59, answering: true) == nil,
              silence.update(age: -1, elapsed: 60, answering: true) == DegradedNotice.receiverNeverSent else { fail("silence since start counts elapsed") }
        silence.stop()
        guard quiet.events.last == "remove bridge.receiver" else { fail("silence notice removed on Stop: \(quiet.events)") }
        // GPS cross-reference rule.
        let sentry = SentryFix(gps: true, valid: true, lat: 40, lon: -100, age: 0.5)
        var check = GPSCheck()
        check.update(sentry: sentry, phone: nil, now: 0)
        guard check.finding == .noPhone, check.warning == nil else { fail("no phone fix must not warn") }
        let near = PhoneFix(lat: 40.0005, lon: -100, accuracy: 10, at: 0)
        check.update(sentry: sentry, phone: near, now: 0)
        guard case .agree = check.finding, check.warning == nil, check.status == "Positions agree" else { fail("agreeing positions: \(check.finding)") }
        let far = PhoneFix(lat: 40.02, lon: -100, accuracy: 10, at: 0)  // 2.2 km
        for t in stride(from: 0.0, to: 29.5, by: 1) { var p = far; p.at = t; check.update(sentry: sentry, phone: p, now: t) }
        guard case .disagree = check.finding, check.warning == nil else { fail("disagreement must hold 30 s before warning") }
        var p = far; p.at = 30; check.update(sentry: sentry, phone: p, now: 30)
        guard let warning = check.warning, warning.contains("1.2 NM") else { fail("disagreement warning: \(String(describing: check.warning))") }
        p = near; p.at = 31; check.update(sentry: sentry, phone: p, now: 31)
        guard check.warning != nil else { fail("warning must hold 10 s after agreement returns") }
        p.at = 41; check.update(sentry: sentry, phone: p, now: 41)
        guard check.warning == nil else { fail("warning must clear after 10 s of agreement") }
        // A poor phone fix is not compared; its accuracy widens the limit when it is.
        check = GPSCheck(); p = far; p.accuracy = 150
        check.update(sentry: sentry, phone: p, now: 0)
        guard check.finding == .noPhone else { fail("a phone fix worse than 100 m must not be compared") }
        p = PhoneFix(lat: 40.0095, lon: -100, accuracy: 90, at: 0)  // about 1,056 m: over 926 m + 90 m
        check.update(sentry: sentry, phone: p, now: 0)
        guard case .disagree = check.finding else { fail("1,056 m with 90 m accuracy is over the limit") }
        p.lat = 40.0090; check.update(sentry: sentry, phone: p, now: 0)  // about 1,001 m: within 926 m + 90 m
        guard case .agree = check.finding else { fail("phone accuracy must widen the limit") }
        // The Sentry without a fix (or a stale ownship report) while the phone has one.
        check = GPSCheck()
        var lost = sentry; lost.gps = false
        for t in stride(from: 0.0, through: 30, by: 1) { var q = near; q.at = t; check.update(sentry: lost, phone: q, now: t) }
        guard check.finding == .sentryNoFix, check.warning?.contains("no GPS fix") == true else { fail("Sentry without a fix must warn") }
        var stale = sentry; stale.age = 4; check = GPSCheck()
        check.update(sentry: stale, phone: near, now: 0)
        guard check.finding == .sentryNoFix else { fail("a stale ownship report counts as no fix") }
        var oldPhone = near; oldPhone.at = -11; check = GPSCheck()
        check.update(sentry: sentry, phone: oldPhone, now: 0)
        guard check.finding == .noPhone else { fail("a phone fix older than 10 s must not be compared") }
        print("PASS: keep-running chooser triggers, v0.3.0 settings migration, refused-session fallback, watchdog, GPS cross-reference rule")
    }
    /// The GPS cross-reference reads the worker's snapshots and a phone position far from the Sentry's; the Python side
    /// checks that nothing of the phone's position reaches the output.
    static func gpsIsolation(_ settings: BridgeSettings, phoneLat: Double, phoneLon: Double) -> Never {
        var check = GPSCheck(); check.holdS = 1
        let worker = BridgeWorker()
        worker.run(settings, duration: 5, update: { value in
            check.update(sentry: value.sentryFix, phone: PhoneFix(lat: phoneLat, lon: phoneLon, accuracy: 5, at: sbio_now()), now: sbio_now())
        }, finish: { error, completed in
            guard error == nil, completed else { fail("gps-isolation worker: \(error ?? "incomplete")") }
            guard case .disagree = check.finding, check.warning?.contains("NM from this phone") == true else { fail("gps-isolation: the check saw \(check.finding)") }
            print("PASS: gps-isolation: GPS cross-reference warned \(check.status); output checked by the host script")
            exit(0)
        })
        dispatchMain()
    }
    static func discoveryChecks(_ settings: BridgeSettings) {
        let cache = EFBAnnouncements(settings)
        func announcement(_ name: String, port: Int = 4001) -> Data {
            Data("{\"App\":\"\(name)\",\"GDL90\":{\"port\":\(port)}}".utf8)
        }
        cache.receive(announcement("ignored"), address: "127.0.0.1", now: 100)
        cache.receive(announcement("ignored"), address: settings.source, now: 100)
        cache.receive(announcement("ignored"), address: "255.255.255.255", now: 100)
        cache.receive(announcement("ignored"), address: "224.0.0.1", now: 100)
        cache.receive(announcement("ignored", port: 0), address: "192.0.2.1", now: 100)
        cache.receive(Data("invalid".utf8), address: "192.0.2.1", now: 100)
        guard cache.snapshot(now: 100).isEmpty else { exit(1) }
        for i in 1...40 { cache.receive(announcement("EFB"), address: "192.0.2.\(i)", now: 100) }
        guard cache.snapshot(now: 100).count == 32 else { exit(1) }
        cache.receive(announcement("Updated"), address: "192.0.2.1", now: 115)
        guard cache.snapshot(now: 115).count == 32,
              cache.snapshot(now: 130).count == 1,
              cache.snapshot(now: 130).first?.app == "Updated",
              cache.snapshot(now: 145).isEmpty else { exit(1) }
        guard EFBAnnouncements(settings).snapshot().isEmpty else { exit(1) }
        // The observer must ignore receiver JSON and binary traffic before copying/parsing,
        // while still accepting leading JSON whitespace from an eligible EFB.
        let observer = EFBAnnouncements(settings)
        let packet = Data(" \n{\"App\":\"Observer EFB\",\"GDL90\":{\"port\":4001}}".utf8)
        packet.withUnsafeBytes { observer.receive($0.baseAddress?.assumingMemoryBound(to: UInt8.self), count: $0.count, hostAddress: 0x7f000001) }
        let binary = Data([0x7e, 0, 0x7e])
        binary.withUnsafeBytes { observer.receive($0.baseAddress?.assumingMemoryBound(to: UInt8.self), count: $0.count, hostAddress: 0xc0000201) }
        guard observer.snapshot().isEmpty else { exit(1) }
        packet.withUnsafeBytes { observer.receive($0.baseAddress?.assumingMemoryBound(to: UInt8.self), count: $0.count, hostAddress: 0xc0000201) }
        guard observer.snapshot().first?.app == "Observer EFB" else { exit(1) }
        do {
            let port = UInt16(settings.discoveryPort!)!
            let listener = try EFBListener(port: port)
            var second: EFBListener?
            do { second = try EFBListener(port: port) } catch {}
            guard second == nil else { exit(1) }
            listener.close()
        } catch { print("FAIL: discovery bind: \(error)"); exit(1) }
    }
    /// Stop/restart against a slow receiver web server (the harness holds the first status request
    /// for 3 s and sends encrypted frames): the queued Compatibility Mode POST must never be sent,
    /// the stopped worker must be released promptly, and a replacement with Restore off must get
    /// its own status answer without waiting for the old request.
    static func httpStopChecks(_ original: BridgeSettings, httpPort: UInt16) {
        var settings = original
        settings.restoreCompatibility = true
        var first: BridgeWorker? = BridgeWorker(receiverHTTPPort: httpPort, loopbackReceiver: true)
        weak var released = first
        let queued = DispatchSemaphore(value: 0), finished = DispatchSemaphore(value: 0)
        var signalled = false
        first!.run(settings, duration: nil, update: { status in
            // Queued behind the held GET, not yet sent: the scenario under test.
            if !signalled && status.compatibilityRequest == "Compatibility Mode request queued" { signalled = true; queued.signal() }
        }, finish: { error, _ in
            guard error == nil else { print("FAIL: http-stop first worker: \(error!)"); exit(1) }
            finished.signal()
        })
        guard queued.wait(timeout: .now() + 5) == .success else { print("FAIL: http-stop: no queued Compatibility Mode request"); exit(1) }
        let stopped = sbio_now()
        first!.stop(); first = nil
        guard finished.wait(timeout: .now() + 1) == .success else { print("FAIL: http-stop: Stop timeout"); exit(1) }
        while released != nil && sbio_now() - stopped < 0.3 { Thread.sleep(forTimeInterval: 0.001) }
        guard released == nil else { print("FAIL: http-stop: worker retained by a receiver request after Stop"); exit(1) }
        let releasedAfter = sbio_now() - stopped
        settings.restoreCompatibility = false
        let replacement = BridgeWorker(receiverHTTPPort: httpPort, loopbackReceiver: true)
        let answered = DispatchSemaphore(value: 0)
        var answeredOnce = false
        let started = sbio_now()
        replacement.run(settings, duration: nil, update: { status in
            if !answeredOnce, status.receiverContact?.contains("HTTP 200") == true { answeredOnce = true; answered.signal() }
        }, finish: { _, _ in finished.signal() })
        // Snapshots publish once per second; the old request is held for 3 s.
        guard answered.wait(timeout: .now() + 2) == .success else { print("FAIL: http-stop: replacement status request blocked"); exit(1) }
        let answeredAfter = sbio_now() - started
        replacement.stop()
        guard finished.wait(timeout: .now() + 1) == .success else { exit(1) }
        print(String(format: "PASS: http-stop: worker released %.0f ms after Stop; replacement answered within %.0f ms", releasedAfter * 1000, answeredAfter * 1000))
    }
    static func check(_ condition: Bool, _ message: @autoclosure () -> String) {
        if !condition { print("FAIL: \(message())"); exit(1) }
    }
    /// Typed and saved EFB addresses. Every failing check is printed before the mode fails.
    static func routeChecks() {
        var failures: [String] = []
        func expect(_ condition: Bool, _ message: String) { if !condition { failures.append(message) } }
        // One device, one entry: Add stores the usual dotted form, so a device typed with leading zeros or pasted
        // with a newline is the same entry, probed and followed like any other.
        var typed = BridgeSettings()
        expect(typed.addEFB("192.168.4.20\n") == nil, "a pasted trailing newline must be trimmed: \(typed.addresses ?? [])")
        expect(typed.addEFB("192.168.004.021") == nil && typed.addresses?.last == "192.168.4.21", "leading zeros must be stored as 192.168.4.21: \(typed.addresses ?? [])")
        expect(typed.addEFB("192.168.4.021") == "192.168.4.21: listed twice.", "the same device written with a leading zero must be refused as listed twice")
        var zeros = saved { $0["destination"] = "192.168.004.020"; $0["thisDevice"] = nil; $0["addresses"] = nil }
        zeros.upgradeRoute()
        expect(zeros.addresses == ["192.168.4.20"], "a v0.3.x destination with leading zeros must upgrade to 192.168.4.20: \(zeros.addresses ?? [])")
        // Only settings saved before several EFBs are rebuilt from their destination; a missing new field alone
        // takes its default and keeps the other.
        var noSwitch = saved { $0["destination"] = nil; $0["thisDevice"] = nil; $0["addresses"] = ["192.168.4.30"] }
        noSwitch.upgradeRoute()
        expect(noSwitch.thisDevice == true && noSwitch.addresses == ["192.168.4.30"], "addresses without thisDevice must be kept: \(String(describing: noSwitch.thisDevice)) \(noSwitch.addresses ?? [])")
        var noList = saved { $0["destination"] = nil; $0["thisDevice"] = false; $0["addresses"] = nil }
        noList.upgradeRoute()
        expect(noList.thisDevice == false && noList.addresses == [], "thisDevice off without addresses must stay off: \(String(describing: noList.thisDevice)) \(noList.addresses ?? [])")
        // Saved settings still carry destination (the first destination), which builds before several EFBs need to
        // read the saved settings at all; reading them back here changes nothing.
        func savedDestination(_ settings: BridgeSettings) -> Any? {
            (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(settings)) as? [String: Any])?["destination"] as Any?
        }
        var other = BridgeSettings(); other.setThisDevice(false); _ = other.addEFB("192.168.4.40"); _ = other.addEFB("192.168.4.41")
        var none = BridgeSettings(); none.setThisDevice(false)
        expect(savedDestination(BridgeSettings()) as? String == "127.0.0.1", "This device saves destination 127.0.0.1: \(String(describing: savedDestination(BridgeSettings())))")
        expect(savedDestination(other) as? String == "192.168.4.40", "other devices save the first address as destination: \(String(describing: savedDestination(other)))")
        expect(savedDestination(none) as? String == "", "no destination saves an empty one: \(String(describing: savedDestination(none)))")
        if var back = try? JSONDecoder().decode(BridgeSettings.self, from: JSONEncoder().encode(other)) {
            back.upgradeRoute()
            expect(back.thisDevice == false && back.addresses == ["192.168.4.40", "192.168.4.41"], "a saved route read back must not change: \(back.addresses ?? [])")
        } else { expect(false, "saved settings must decode") }
        // Settings that have both new fields but lost destination (early several-EFB test builds) get it back.
        var noDestination = saved { $0["destination"] = nil; $0["thisDevice"] = false; $0["addresses"] = ["192.168.4.50"] }
        noDestination.upgradeRoute()
        expect(savedDestination(noDestination) as? String == "192.168.4.50" && noDestination.addresses == ["192.168.4.50"],
               "settings without destination must save the first address as destination: \(String(describing: savedDestination(noDestination)))")
        guard failures.isEmpty else { failures.forEach { print("FAIL: \($0)") }; exit(1) }
        print("PASS: typed addresses stored in dotted form, saved routes upgraded and kept, destination saved for older builds")
    }
    /// Readings (tests/data/stats-cases.json, shared with desktop and Android), the /24 rule, the sweep with a
    /// stubbed probe and its cancellation, and the follow rule. Nothing here touches the network.
    static func ruleChecks(fixtures: String) {
        guard let data = FileManager.default.contents(atPath: fixtures),
              let cases = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { check(false, "stats-cases.json unreadable"); return }
        for (index, item) in cases.enumerated() {
            let message = try! JSONSerialization.data(withJSONObject: item["message"]!)
            let expected = item["expected"] as! [String: Any]
            let got = ReceiverReadings.parse(message)
            let want = ReceiverReadings(values: expected.mapValues { ($0 as! NSNumber).doubleValue })
            check(got == want, "stats case \(index): \(String(describing: got)) != \(want)")
        }
        // Sensor history: the cases desktop and Android run too.
        let historyPath = URL(fileURLWithPath: fixtures).deletingLastPathComponent().appendingPathComponent("history-cases.json")
        guard let historyData = FileManager.default.contents(atPath: historyPath.path),
              let historyCases = try? JSONSerialization.jsonObject(with: historyData) as? [[String: Any]] else { check(false, "history-cases.json unreadable"); return }
        for item in historyCases {
            var history = SensorHistory(max: item["max"] as? Int ?? 600)
            for reading in item["readings"] as! [[Any]] {
                history.add((reading[0] as! NSNumber).doubleValue, (reading[1] as! [String: Any]).mapValues { ($0 as! NSNumber).doubleValue })
            }
            let expected = item["expected"] as! [String: Any]
            let same = history.first == expected["first"] as! Int && SensorHistory.names.allSatisfy { name in
                history.series(name) == (expected[name] as! [Any]).map { ($0 as? NSNumber)?.doubleValue }
            }
            check(same, "history case \(item["name"]!): first \(history.first), \(SensorHistory.names.map { history.series($0) })")
        }
        // Document order decides between two plausible values, as desktop and Android read them.
        check(ReceiverReadings.parse(Data(#"{"b":{"batteryCapacity_%":40},"a":{"batteryCapacity_%":60}}"#.utf8))?.values["batteryPercent"] == 40, "first value in document order")
        check(ReceiverReadings.parse(Data(#"{"x":{"CO_SENSOR_PPM":7},"x":{"CO_SENSOR_PPM":9}}"#.utf8))?.coPpm == 9, "repeated member keeps its last value")
        check(ReceiverReadings.parse(Data(#"{"sensor":{"ats":{"temp_c":NaN},"baro":{"temp_c":20.04}},"batteryCapacity_%":49.5}"#.utf8))
              == ReceiverReadings(values: ["batteryPercent": 50, "temperatureC": 20.0]), "NaN skipped, half up")
        for invalid in [#"{"batteryCapacity_%":50,}"#, #"{"batteryCapacity_%":050}"#, "{\"a\":\"\u{1}\"}", #"[1] x"#, ""] {
            check(ReceiverReadings.parse(Data(invalid.utf8)) == nil, "invalid JSON rejected: \(invalid)")
        }
        check(ReceiverReadings.parse(Data([0xff, 0x7b])) == nil, "non-UTF-8 rejected")
        check(ReceiverReadings(values: ["coPpm": 49]).coWarning == nil, "no CO warning below 50 ppm")
        check(ReceiverReadings(values: ["coPpm": 50]).coWarning == "Carbon monoxide 50 ppm, at or above 50 ppm.", "CO warning wording")
        // The receiver's own alarm level replaces the 50 ppm fallback, in both directions.
        check(ReceiverReadings(values: ["coPpm": 34], coAlarmPpm: 35).coWarning == nil, "no CO warning below the receiver's level")
        check(ReceiverReadings(values: ["coPpm": 35], coAlarmPpm: 35).coWarning
              == "Carbon monoxide 35 ppm, at or above the receiver's alarm level (35 ppm).", "CO warning at the receiver's level")
        check(ReceiverReadings(values: ["coPpm": 60], coAlarmPpm: 100).coWarning == nil, "a higher receiver level replaces 50 ppm")
        let level = { (json: String) in ReceiverReadings.alarmLevel(settings: Data(json.utf8)) }
        check(level(#"{"coAlarmLevel":35,"led":{"brightness":37}}"#) == 35 && level(#"{"coAlarmLevel":35.9}"#) == 35,
              "alarm level from the settings")
        for none in [#"{"coAlarmLevel":0}"#, #"{"led":{}}"#, #"{"coAlarmLevel":"35"}"#, #"{"coAlarmLevel":true}"#, "not json"] {
            check(level(none) == nil, "no alarm level from \(none)")
        }
        let text = { (name: String, value: Double) in ReceiverReadings(values: [name: value]).text(ReceiverReadings.table.first { $0.name == name }!) }
        check(text("temperatureC", 28.2) == "28.2°C" && text("coPpm", 3) == "3 ppm" && text("batteryVolts", 3.84) == "3.84 V", "reading text")
        check(ReceiverReadings().text(ReceiverReadings.table[0]) == "-", "absent reading text")
        // The /24 rule.
        check(EFBSweep.onNetwork("192.168.4.20", "192.168.4.1"), "same /24")
        check(!EFBSweep.onNetwork("192.168.5.20", "192.168.4.1") && !EFBSweep.onNetwork("10.0.0.2", "192.168.4.1"), "another network")
        check(!EFBSweep.onNetwork("invalid", "192.168.4.1"), "invalid local")
        check(EFBSweep.localAddress(receiver: "127.0.0.1") == nil, "loopback is not the receiver's network")
        // The sweep: other hosts of the /24, in address order, without this device and the receiver.
        let hosts = EFBSweep.hosts(local: "192.0.2.5", exclude: ["192.0.2.1"])
        check(hosts.count == 252 && hosts.first == "192.0.2.2" && hosts.last == "192.0.2.254" && !hosts.contains("192.0.2.5"), "sweep hosts")
        var probed: [String] = []
        let found = EFBSweep.sweep(local: "192.0.2.5", exclude: ["192.0.2.1"], probe: { addresses in
            probed = addresses; return addresses.map { ["192.0.2.30", "192.0.2.7"].contains($0) }
        }, cancelled: { false })
        check(found == ["192.0.2.7", "192.0.2.30"] && probed == hosts, "sweep result \(found)")
        var cancelled = false
        check(EFBSweep.sweep(local: "192.0.2.5", exclude: [], probe: { addresses in cancelled = true; return addresses.map { _ in true } },
                             cancelled: { cancelled }).isEmpty, "cancelled during the probes gives none")
        check(EFBSweep.sweep(local: "192.0.2.5", exclude: [], probe: { _ in check(false, "probed after cancel"); return nil },
                             cancelled: { true }).isEmpty, "cancelled before the probes gives none")
        check(EFBSweep.sweep(local: "192.0.2.5", exclude: [], probe: { _ in nil }, cancelled: { false }).isEmpty, "a cancelled probe gives none")
        // The follow rule.
        check(EFBSweep.followChoice(["192.0.2.9", "192.0.2.10"], current: "192.0.2.10") == "192.0.2.10", "recovered EFB kept")
        check(EFBSweep.followChoice(["192.0.2.9"], current: "192.0.2.10") == "192.0.2.9", "one other device")
        check(EFBSweep.followChoice(["192.0.2.8", "192.0.2.9"], current: "192.0.2.10") == nil && EFBSweep.followChoice([], current: "192.0.2.10") == nil, "several or none")
        let listedPair: Set<String> = ["192.0.2.19", "192.0.2.20"]
        check(EFBSweep.followChoice(["192.0.2.6", "192.0.2.20"], current: "192.0.2.19", listed: listedPair) == "192.0.2.6", "a listed device is never the replacement")
        check(EFBSweep.followChoice(["192.0.2.20"], current: "192.0.2.19", listed: listedPair) == nil, "only listed devices answer: none")
        let one = ["192.0.2.10"], listed: Set<String> = ["192.0.2.10"]
        var never = EFBFollower()
        for _ in 0..<5 { check(never.checked(one, answering: []) == .keep, "an EFB that never answered is never followed") }
        check(never.states == ["192.0.2.10": "not seen yet"], "never answered: not seen yet")
        var rule = EFBFollower()
        check(rule.checked(one, answering: listed) == .keep && rule.states["192.0.2.10"] == "answering", "answering")
        check(rule.checked(one, answering: []) == .keep && rule.states["192.0.2.10"] == "not answering", "one miss is not enough")
        check(rule.checked(one, answering: []) == .sweep("192.0.2.10"), "two misses in a row sweep")
        check(rule.swept(["192.0.2.10"], current: "192.0.2.10", listed: listed) == .keep && rule.states["192.0.2.10"] == "answering", "recovered: keep")
        check(rule.checked(one, answering: []) == .keep && rule.checked(one, answering: []) == .sweep("192.0.2.10"), "misses count again after recovery")
        let none = "The EFB at 192.0.2.10 stopped answering. Devices on the receiver's WiFi: none. Choose one with Find EFB."
        check(rule.swept([], current: "192.0.2.10", listed: listed) == .report(none), "none: reported")
        check(rule.checked(one, answering: []) == .sweep("192.0.2.10") && rule.swept(["192.0.2.8", "192.0.2.9"], current: "192.0.2.10", listed: listed) == .keep, "reported once per address")
        check(rule.checked(one, answering: []) == .sweep("192.0.2.10") && rule.swept(["192.0.2.9"], current: "192.0.2.10", listed: listed) == .follow("192.0.2.9"), "one other device: follow")
        var answered = EFBFollower()
        _ = answered.checked(one, answering: listed); _ = answered.checked(one, answering: []); _ = answered.checked(one, answering: listed)
        check(answered.checked(one, answering: []) == .keep, "an answer between misses resets the count")
        // Two EFBs: one silent is swept for while the other answers; a sweep finding only the listed one moves
        // nothing; two silent at once are reported once and nothing moves.
        let two = ["192.0.2.10", "192.0.2.11"]
        var pair = EFBFollower()
        _ = pair.checked(two, answering: Set(two)); _ = pair.checked(two, answering: ["192.0.2.11"])
        check(pair.checked(two, answering: ["192.0.2.11"]) == .sweep("192.0.2.10")
              && pair.states == ["192.0.2.10": "not answering", "192.0.2.11": "answering"], "one silent of two: \(pair.states)")
        check(pair.swept(["192.0.2.11"], current: "192.0.2.10", listed: Set(two)) != .follow("192.0.2.11"), "a listed EFB is never the replacement")
        var both = EFBFollower()
        _ = both.checked(two, answering: Set(two)); _ = both.checked(two, answering: [])
        let several = "The EFBs at 192.0.2.10, 192.0.2.11 stopped answering. Nothing was changed. Choose one with Find EFB."
        check(both.checked(two, answering: []) == .report(several), "two silent: reported")
        check(both.checked(two, answering: []) == .keep, "two silent: reported once")
        // A third goes silent too: the report names the new set; the same set again stays quiet.
        let three = two + ["192.0.2.12"]
        var growing = EFBFollower()
        _ = growing.checked(three, answering: Set(three)); _ = growing.checked(three, answering: ["192.0.2.12"])
        check(growing.checked(three, answering: ["192.0.2.12"]) == .report(several), "two of three silent: reported")
        _ = growing.checked(three, answering: [])
        let all = "The EFBs at 192.0.2.10, 192.0.2.11, 192.0.2.12 stopped answering. Nothing was changed. Choose one with Find EFB."
        check(growing.checked(three, answering: []) == .report(all), "a third silent EFB: reported again with all three")
        check(growing.checked(three, answering: []) == .keep, "the same three: not reported again")
        // A refused switch: no new sweep for that EFB until it answers again, then it can be followed as before.
        var refusedRule = EFBFollower()
        _ = refusedRule.checked(one, answering: listed); _ = refusedRule.checked(one, answering: [])
        check(refusedRule.checked(one, answering: []) == .sweep("192.0.2.10"), "refused: first sweep")
        refusedRule.refused("192.0.2.10")
        for _ in 0..<3 { check(refusedRule.checked(one, answering: []) == .keep, "refused: no sweep every check") }
        _ = refusedRule.checked(one, answering: listed); _ = refusedRule.checked(one, answering: [])
        check(refusedRule.checked(one, answering: []) == .sweep("192.0.2.10"), "refused, then answered: followed again")
        check(EFBFollower.candidateMessage(from: "192.0.2.10", to: "192.0.2.9") == "The EFB at 192.0.2.10 stopped answering. Candidate device 192.0.2.9 found on the receiver's WiFi; confirm to switch or keep 192.0.2.10.", "candidate message")
        check(EFBFollower.followMessage(from: "192.0.2.10", to: "192.0.2.9") == "Confirmed switch from 192.0.2.10 to 192.0.2.9; now sending to 192.0.2.9.", "follow message")
        var dismissedRule = EFBFollower()
        _ = dismissedRule.checked(one, answering: listed); _ = dismissedRule.checked(one, answering: [])
        check(dismissedRule.checked(one, answering: []) == .sweep("192.0.2.10"), "dismissed: first sweep")
        dismissedRule.dismissed(from: "192.0.2.10", to: "192.0.2.9")
        check(dismissedRule.swept(["192.0.2.9"], current: "192.0.2.10", listed: listed) == .keep, "dismissed candidate suppressed")
        print("PASS: readings for \(cases.count) shared stats cases, /24 rule, sweep and cancellation, follow rule")
    }
    /// The follower in a running worker with a stubbed probe and local address: no probe reaches the network,
    /// and nothing is forwarded (the input is not GDL90, so the destination receives no datagram). The EFB at
    /// .10 answers once, then moves to .20: the run switches, reports the new address and keeps sending there.
    /// A stopped run's follower has ended before finish and never probes again.
    /// refused: the adapter refuses the new address. The run then keeps the old route, checks and settings, and
    /// only its message says so.
    static func followChecks(_ original: BridgeSettings, refused: Bool = false) {
        var settings = original
        settings.thisDevice = false; settings.addresses = ["192.0.2.10"]; settings.outputPort = "4000"; settings.discoveryPort = "0"
        let lock = NSLock()
        var devices: Set<String> = ["192.0.2.10"], checks = 0, probes = 0, checked: [String] = [], kinds: [String] = []
        let worker = BridgeWorker(followCheckS: 0.2, local: "192.0.2.5", refusesSwitch: refused) { addresses, _ in
            lock.lock(); defer { lock.unlock() }
            probes += 1; kinds.append(addresses.count == 1 ? "check" : "sweep")
            if addresses.count == 1 { checked.append(addresses[0]) }
            let answers = addresses.map { devices.contains($0) }
            if addresses.count == 1 { checks += 1; if checks == 1 { devices = ["192.0.2.20"] } }  // answered once, then moved
            return answers
        }
        let sender = socket(AF_INET, SOCK_DGRAM, 0)
        var target = sockaddr_in(); target.sin_family = sa_family_t(AF_INET); target.sin_port = UInt16(settings.inputPort)!.bigEndian
        target.sin_addr.s_addr = inet_addr("127.0.0.1")
        let feed = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "feed"))
        feed.schedule(deadline: .now(), repeating: 0.1)
        feed.setEventHandler {
            var copy = target; let bytes: [UInt8] = [1, 2, 3]
            withUnsafePointer(to: &copy) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { _ = sendto(sender, bytes, bytes.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        }
        feed.resume()
        let switched = DispatchSemaphore(value: 0), finished = DispatchSemaphore(value: 0)
        var reported = false, confirmed = false
        let refusal = "The EFB at 192.0.2.10 stopped answering, but 192.0.2.20 cannot be used; still sending to 192.0.2.10."
        let candidateMsg = EFBFollower.candidateMessage(from: "192.0.2.10", to: "192.0.2.20")
        worker.run(settings, duration: nil, update: { status in
            check(status.forwarded == 0 && status.sendErrors == 0, "follow test forwarded a datagram")
            if !confirmed {
                check(status.followedAddresses == nil, "candidate switched without explicit confirmation")
                if status.pendingFollow == PendingEFBFollow(from: "192.0.2.10", to: "192.0.2.20") {
                    confirmed = true
                    worker.confirmFollow(from: "192.0.2.10", to: "192.0.2.20")
                }
                return
            }
            if refused {
                check(status.followedAddresses == nil, "a refused switch was reported as followed")
                if !reported, status.followMessage == refusal { reported = true; switched.signal() }
            } else {
                if !reported, status.followedAddresses == ["192.0.2.20"], status.efbStates == ["192.0.2.20": "answering"],
                   status.followMessage == EFBFollower.followMessage(from: "192.0.2.10", to: "192.0.2.20") { reported = true; switched.signal() }
                check(status.followMessage == nil || status.followMessage == candidateMsg
                      || status.followMessage == EFBFollower.followMessage(from: "192.0.2.10", to: "192.0.2.20"), "unexpected follow message \(status.followMessage ?? "")")
            }
        }, finish: { error, _ in check(error == nil, "follow run: \(error ?? "")"); finished.signal() })
        check(switched.wait(timeout: .now() + 5) == .success, refused ? "no message for a refused switch" : "the run did not follow the EFB to its new address")
        // Switched: it checks the new address, which answers. Refused: it keeps checking the old one.
        Thread.sleep(forTimeInterval: 0.5)
        lock.lock(); let checkCount = checks, lastChecked = checked.last; lock.unlock()
        check(checkCount >= 4, "the follower stopped checking after the switch")
        check(lastChecked == (refused ? "192.0.2.10" : "192.0.2.20"), "checked \(lastChecked ?? "nothing") after the switch")
        if refused {
            // A refused switch is not repeated: 192.0.2.10 stays silent, so later checks go on without sweeping the
            // whole network every 30 s. One more sweep can start before the refusal reaches the follower.
            Thread.sleep(forTimeInterval: 0.3)
            lock.lock(); let order = Array(kinds.drop { $0 != "sweep" }); lock.unlock()
            check(order.filter { $0 == "sweep" }.count <= 2 && order.suffix(2) == ["check", "check"],
                  "after a refused switch the follower kept sweeping: \(order)")
        }
        worker.stop()
        check(finished.wait(timeout: .now() + 1) == .success, "Stop timeout with a follower")
        lock.lock(); let after = probes; lock.unlock()
        Thread.sleep(forTimeInterval: 0.5)
        lock.lock(); let later = probes; lock.unlock()
        check(after == later, "a stopped run's follower probed again")
        feed.cancel(); close(sender)
        print(refused ? "PASS: refused switch kept 192.0.2.10 for sending and checks; only the message changed"
              : "PASS: follower switched 192.0.2.10 -> 192.0.2.20 after two misses, kept checking, ended before finish")
    }
    /// A pending EFB candidate must be cleared whenever a later sweep finds none or several devices,
    /// even when report suppression causes EFBFollower.swept to return .keep, and confirmFollow must reject it.
    static func followStaleCandidateChecks(_ original: BridgeSettings) {
        var settings = original
        settings.thisDevice = false; settings.addresses = ["192.0.2.10"]; settings.outputPort = "4000"; settings.discoveryPort = "0"
        let lock = NSLock()
        var phase = 0, devices: Set<String> = ["192.0.2.10"]
        let worker = BridgeWorker(followCheckS: 0.1, local: "192.0.2.5") { addresses, _ in
            lock.lock(); defer { lock.unlock() }
            let answers = addresses.map { devices.contains($0) }
            if addresses.count == 1 {
                if phase == 0 { phase = 1; devices = [] }  // answered once, then went silent
            } else if phase == 1 {
                // First sweep finds none (recording 192.0.2.10 as reported); next sweep surfaces one candidate.
                phase = 2; devices = ["192.0.2.20"]
            }
            return answers
        }
        let sender = socket(AF_INET, SOCK_DGRAM, 0)
        var target = sockaddr_in(); target.sin_family = sa_family_t(AF_INET); target.sin_port = UInt16(settings.inputPort)!.bigEndian
        target.sin_addr.s_addr = inet_addr("127.0.0.1")
        let feed = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "feed-stale"))
        feed.schedule(deadline: .now(), repeating: 0.1)
        feed.setEventHandler {
            var copy = target; let bytes: [UInt8] = [1, 2, 3]
            withUnsafePointer(to: &copy) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { _ = sendto(sender, bytes, bytes.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        }
        feed.resume()
        let done = DispatchSemaphore(value: 0), finished = DispatchSemaphore(value: 0)
        var stage = 0
        let firstCandidate = PendingEFBFollow(from: "192.0.2.10", to: "192.0.2.20")
        let secondCandidate = PendingEFBFollow(from: "192.0.2.10", to: "192.0.2.21")
        let firstMsg = EFBFollower.candidateMessage(from: "192.0.2.10", to: "192.0.2.20")
        let secondMsg = EFBFollower.candidateMessage(from: "192.0.2.10", to: "192.0.2.21")
        worker.run(settings, duration: nil, update: { status in
            check(status.forwarded == 0 && status.sendErrors == 0, "stale follow test forwarded a datagram")
            check(status.followedAddresses == nil, "stale candidate switched routing unexpectedly")
            switch stage {
            case 0:
                if status.pendingFollow == firstCandidate {
                    stage = 1
                    lock.lock(); phase = 3; devices = []; lock.unlock()  // candidate vanishes -> .keep
                }
            case 1:
                if status.pendingFollow == nil {
                    check(status.followMessage != firstMsg, "stale candidate message remained after vanishing")
                    worker.confirmFollow(from: "192.0.2.10", to: "192.0.2.20")  // must be rejected
                    stage = 2
                    lock.lock(); phase = 4; devices = ["192.0.2.21"]; lock.unlock()  // new unique candidate
                }
            case 2:
                if status.pendingFollow == secondCandidate {
                    stage = 3
                    lock.lock(); phase = 5; devices = ["192.0.2.21", "192.0.2.22"]; lock.unlock()  // ambiguous -> .keep
                }
            case 3:
                if status.pendingFollow == nil {
                    check(status.followMessage != secondMsg, "stale candidate message remained after ambiguity")
                    worker.confirmFollow(from: "192.0.2.10", to: "192.0.2.21")  // must be rejected
                    stage = 4
                    lock.lock(); phase = 6; devices = []; lock.unlock()
                }
            case 4:
                check(status.pendingFollow == nil && status.followedAddresses == nil, "rejected confirm switched on next tick")
                stage = 5
                done.signal()
            default:
                break
            }
        }, finish: { error, _ in check(error == nil, "stale follow run: \(error ?? "")"); finished.signal() })
        check(done.wait(timeout: .now() + 10) == .success, "stale pending follow candidate was not cleared (stage \(stage))")
        worker.stop()
        check(finished.wait(timeout: .now() + 1) == .success, "Stop timeout in stale follow test")
        feed.cancel(); close(sender)
        print("PASS: stale pending follow candidate cleared on empty and ambiguous sweeps and rejected by confirmFollow")
    }
    /// A run that ends without Stop (its length completed) still cancels a follower probe in progress: the real
    /// C probe, given the worker's token, aimed at 127.0.0.2 (loopback, silent until its 3 s timeout).
    static func followEndChecks(_ original: BridgeSettings) {
        var settings = original
        settings.thisDevice = false; settings.addresses = ["192.0.2.10"]; settings.outputPort = "4000"; settings.discoveryPort = "0"
        let lock = NSLock()
        var started: Double?, returned: Double?
        let worker = BridgeWorker(followCheckS: 0.1, local: "192.0.2.5") { addresses, cancel in
            lock.lock(); if started == nil { started = sbio_now() }; lock.unlock()
            let answers = EFBSweep.probe(cancel)(addresses.map { _ in "127.0.0.2" })
            lock.lock(); returned = sbio_now(); lock.unlock()
            return answers
        }
        let sender = socket(AF_INET, SOCK_DGRAM, 0)
        var target = sockaddr_in(); target.sin_family = sa_family_t(AF_INET); target.sin_port = UInt16(settings.inputPort)!.bigEndian
        target.sin_addr.s_addr = inet_addr("127.0.0.1")
        let feed = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "feed"))
        feed.schedule(deadline: .now(), repeating: 0.1)
        feed.setEventHandler {
            var copy = target; let bytes: [UInt8] = [1, 2, 3]
            withUnsafePointer(to: &copy) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { _ = sendto(sender, bytes, bytes.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        }
        feed.resume()
        let finished = DispatchSemaphore(value: 0)
        var completedAt = 0.0, completed = false
        worker.run(settings, duration: 2, update: { status in
            check(status.forwarded == 0 && status.sendErrors == 0, "follow-end test forwarded a datagram")
        }, finish: { error, done in
            check(error == nil, "follow-end run: \(error ?? "")"); completed = done; completedAt = sbio_now(); finished.signal()
        })
        check(finished.wait(timeout: .now() + 6) == .success, "follow-end run did not finish")
        feed.cancel(); close(sender)
        lock.lock(); let probeStarted = started, probeReturned = returned; lock.unlock()
        guard let probeStarted, let probeReturned else { check(false, "the follower never probed"); return }
        // The probe began before the run's length ended and would have lasted 3 s; it returned at the run's end.
        check(completed && probeReturned - probeStarted < 2.5 && completedAt - probeReturned < 0.2,
              String(format: "follow-end: probe %.2f s, finish %.2f s after it", probeReturned - probeStarted, completedAt - probeReturned))
        print(String(format: "PASS: run end without Stop cancelled the follower probe after %.2f s of its 3 s; finish %.0f ms later",
                     probeReturned - probeStarted, (completedAt - probeReturned) * 1000))
    }
    /// The Find EFB list: results shown, then the follower switches the destination; the list is cleared and the earlier
    /// search's late results stay out. A new search on the new destination lists again.
    static func discoveryListChecks() {
        var list = DiscoveryList()
        let efb = DiscoveredEFB(address: "192.0.2.10", port: 4000, app: "EFB", seen: 100)
        let device = DiscoveredEFB(address: "192.0.2.20", port: 4000, app: "Device", seen: 100)
        list.start()
        list.announce([efb]); list.sweep([device, DiscoveredEFB(address: "192.0.2.10", port: 4000, app: "Device", seen: 100)])
        check(list.entries(now: 101).map(\.app) == ["EFB", "Device"], "announced first, swept without announced addresses")
        list.routeChanged()  // the follower switched an address
        check(list.entries(now: 101).isEmpty && !list.isCurrent, "route change clears the list")
        list.announce([efb]); list.sweep([device])
        check(list.entries(now: 102).isEmpty, "the earlier search's results stay out after the route change")
        list.start(); list.sweep([device])
        check(list.entries(now: 102) == [device] && list.isCurrent, "a new search lists again")
        check(list.entries(now: 131).isEmpty, "entries expire after 30 s")
        print("PASS: Find EFB list cleared on a route change; the earlier search's results stay out")
    }
    /// Find EFB's sweep with a stubbed probe (no network): devices are listed as "Device" on the EFB UDP port without
    /// the receiver or unusable addresses; the job finishes only after the sweep has ended, after an error (the
    /// listener cannot open) and after Exit; Exit drops the swept list.
    static func sweepChecks(_ original: BridgeSettings) {
        var settings = original
        settings.source = "192.0.2.1"; settings.outputPort = "4000"
        let lock = NSLock()
        var sweepEnded = 0.0
        func worker(delay: Double) -> BridgeWorker {
            BridgeWorker(followCheckS: 30, local: "192.0.2.5") { addresses in
                Thread.sleep(forTimeInterval: delay)
                lock.lock(); sweepEnded = sbio_now(); lock.unlock()
                return addresses.map { ["192.0.2.1", "192.0.2.9", "192.0.2.255"].contains($0) || $0 == "192.0.2.40" }
            }
        }
        // Error path: discovery port 0 cannot listen; the sweep still finishes first and reports its devices.
        settings.discoveryPort = "0"
        let done = DispatchSemaphore(value: 0)
        var swept: [DiscoveredEFB] = [], finishedAt = 0.0, failure: String?
        worker(delay: 0.3).findEFBs(settings, update: { _ in }, swept: { swept = $0 }, finish: { error in
            failure = error; finishedAt = sbio_now(); done.signal()
        })
        check(done.wait(timeout: .now() + 3) == .success, "sweep job did not finish")
        lock.lock(); let ended = sweepEnded; lock.unlock()
        check(failure != nil && ended > 0 && finishedAt >= ended, "finish before the sweep ended on the error path")
        check(swept.map(\.address) == ["192.0.2.9", "192.0.2.40"] && swept.allSatisfy { $0.app == "Device" && $0.port == 4000 }, "swept devices \(swept)")
        // Exit while sweeping: no list, and finish only after the sweep returned.
        settings.discoveryPort = settings.inputPort
        lock.lock(); sweepEnded = 0; lock.unlock()
        let search = worker(delay: 0.4)
        var exitedList = false
        search.findEFBs(settings, update: { _ in }, swept: { _ in exitedList = true }, finish: { _ in finishedAt = sbio_now(); done.signal() })
        Thread.sleep(forTimeInterval: 0.1); search.stop()
        check(done.wait(timeout: .now() + 2) == .success, "Exit did not end the sweep job")
        lock.lock(); let exited = sweepEnded; lock.unlock()
        check(exited > 0 && finishedAt >= exited && !exitedList, "Exit: finish before the sweep ended, or a list after Exit")
        // Not on the receiver's network: no sweep at all.
        let away = BridgeWorker(followCheckS: 30, local: nil) { _ in check(false, "swept off the receiver's network"); return nil }
        away.findEFBs(settings, listen: false, update: { _ in }, finish: { _ in done.signal() })
        check(done.wait(timeout: .now() + 2) == .success, "sweep-only job did not finish")
        print("PASS: Find EFB sweep lists devices, finishes after the sweep on error and Exit, skips other networks")
    }
    /// The statistics reader in a running worker against the harness's loopback WebSocket server: readings reach the
    /// snapshot with the alarm level from the server's gzip settings, and Stop ends the reader before finish.
    static func readingsChecks(_ original: BridgeSettings, httpPort: UInt16) {
        var settings = original
        settings.discoveryPort = "0"
        let worker = BridgeWorker(receiverHTTPPort: httpPort, readsLoopbackStats: true)
        let read = DispatchSemaphore(value: 0), finished = DispatchSemaphore(value: 0)
        var signalled = false
        worker.run(settings, duration: nil, update: { status in
            if !signalled, status.readings?.values["batteryPercent"] == 65, status.readings?.coPpm == 3,
               status.readings?.coAlarmPpm == 35,
               status.readings?.values["temperatureC"] == 28.2 { signalled = true; read.signal() }
        }, finish: { error, _ in check(error == nil, "readings run: \(error ?? "")"); finished.signal() })
        check(read.wait(timeout: .now() + 10) == .success, "no readings from the statistics stream")
        let stopped = sbio_now()
        worker.stop()
        check(finished.wait(timeout: .now() + 1) == .success, "Stop timeout with a statistics reader")
        print(String(format: "PASS: readings from the statistics stream; Stop ended the reader in %.0f ms", (sbio_now() - stopped) * 1000))
    }
    static func lifecycleChecks(_ original: BridgeSettings) {
        var settings = original
        settings.discoveryPort = settings.inputPort
        var maximumStop = 0.0
        for _ in 0..<30 {
            for search in [false, true] {
                autoreleasepool {
                    var worker: BridgeWorker? = BridgeWorker()
                    weak var released = worker
                    let opened = DispatchSemaphore(value: 0), finished = DispatchSemaphore(value: 0)
                    if search {
                        worker!.findEFBs(settings, update: { _ in opened.signal() }, finish: { error in
                            guard error == nil else { print("FAIL: lifecycle discovery: \(error!)"); exit(1) }
                            finished.signal()
                        })
                    } else {
                        worker!.run(settings, duration: nil, update: { _ in opened.signal() }, finish: { error, completed in
                            guard error == nil && !completed else { print("FAIL: lifecycle bridge"); exit(1) }
                            finished.signal()
                        })
                    }
                    guard opened.wait(timeout: .now() + 3) == .success else { print("FAIL: lifecycle socket open"); exit(1) }
                    let stopped = sbio_now()
                    worker!.stop(); worker = nil
                    guard finished.wait(timeout: .now() + 1) == .success else { print("FAIL: lifecycle Stop timeout"); exit(1) }
                    maximumStop = max(maximumStop, sbio_now() - stopped)
                    let releaseDeadline = sbio_now() + 1
                    while released != nil && sbio_now() < releaseDeadline { Thread.sleep(forTimeInterval: 0.001) }
                    guard released == nil else { print("FAIL: retained worker after completion"); exit(1) }
                    released = nil
                }
            }
        }
        // Cancellation must complete even while another live search owns the queue/port.
        let search = BridgeWorker(), bridge = BridgeWorker()
        let opened = DispatchSemaphore(value: 0), cancelled = DispatchSemaphore(value: 0), searchFinished = DispatchSemaphore(value: 0)
        search.findEFBs(settings, update: { _ in opened.signal() }, finish: { _ in searchFinished.signal() })
        guard opened.wait(timeout: .now() + 3) == .success else { exit(1) }
        bridge.run(settings, duration: nil, update: { _ in }, finish: { error, completed in
            guard error == nil && !completed else { exit(1) }; cancelled.signal()
        })
        Thread.sleep(forTimeInterval: 0.05)
        let stopped = sbio_now(); bridge.stop()
        guard cancelled.wait(timeout: .now() + 0.2) == .success else { print("FAIL: Stop blocked behind discovery queue"); exit(1) }
        maximumStop = max(maximumStop, sbio_now() - stopped)
        search.stop()
        guard searchFinished.wait(timeout: .now() + 1) == .success else { exit(1) }
        print(String(format: "PASS: 60 lifecycle cycles, workers released; max Stop %.1f ms; queued Stop cancellable", maximumStop * 1000))
    }
}
