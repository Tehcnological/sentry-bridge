import Foundation

struct BridgeSettings: Codable {
    var source = "192.168.4.1"
    var inputPort = "4000"
    /// The first destination, kept for builds before several EFBs (v0.3.x), which cannot read saved settings
    /// without it. upgradeRoute() reads it from those builds' settings; nothing else does.
    var destination: String? = "127.0.0.1"
    /// This device (loopback) and the EFB addresses on other devices; every one uses outputPort. Optional
    /// so older saved settings still decode; upgradeRoute() fills them.
    var thisDevice: Bool? = true { didSet { destination = destinations.first ?? "" } }
    var addresses: [String]? = [] { didSet { destination = destinations.first ?? "" } }
    var outputPort = "4000"
    static let sessionLengths = [60, 120, 180, 240]
    var sessionMinutes = 240
    var keepAwake = false
    /// The Bridge Session switch of builds before the keep-running chooser, stored as "experiment". Kept so
    /// saved settings still decode; a Lite build preselects "Only while the app is open" when it was off.
    var experiment = true
    // Optional keeps older saved settings decodable; missing means the default port.
    var discoveryPort: String? = "63093"
    // Missing in older saved settings means on, matching the other platforms' default.
    var restoreCompatibility: Bool? = true
    /// After each Stop, a GPX and a KML of the flight (FlightLogs). Missing in older saved settings means off.
    var flightLog: Bool? = false
    /// Speak traffic within 2 NM and 1000 ft (sb_callouts). Missing in older saved settings means off.
    var trafficCallouts: Bool? = false
    static let maxAddresses = 16
    /// Settings saved before several EFBs: a loopback destination becomes This device, any other a one-address
    /// list (none when it was still empty). Without a destination, a missing field takes its default. Current
    /// settings only get destination back when it was lost (decoding skips didSet).
    mutating func upgradeRoute() {
        guard addresses == nil || thisDevice == nil else { destination = destinations.first ?? ""; return }
        guard let old = destination else { thisDevice = thisDevice ?? true; addresses = addresses ?? []; return }
        thisDevice = Self.isLoopback(old)
        addresses = thisDevice == true || old.isEmpty ? [] : [Self.canonical(old) ?? old]
    }
    /// The usual dotted form of a numeric IPv4 address (no leading zeros), or nil when it is not one.
    static func canonical(_ address: String) -> String? {
        var ip: UInt32 = 0
        guard sb_parse_ipv4(address, &ip) == 1 else { return nil }
        return "\(ip >> 24).\(ip >> 16 & 255).\(ip >> 8 & 255).\(ip & 255)"
    }
    /// Where this route sends, This device first.
    var destinations: [String] { (thisDevice != false ? ["127.0.0.1"] : []) + (addresses ?? []) }
    /// This device on: loopback on the receiver port, which Stratux-type EFBs listen on. Off: the standard
    /// GDL90 port for the EFBs on other devices. Listed EFBs share the output port, so it stays put while any are.
    mutating func setThisDevice(_ on: Bool) {
        thisDevice = on
        if (addresses ?? []).isEmpty { outputPort = on ? inputPort : "4000" }
    }
    /// Adds an EFB address (typed or found); nil when added, else why not (tools/routes.py and web/app.js wording).
    mutating func addEFB(_ text: String) -> String? {
        let typed = text.trimmingCharacters(in: .whitespacesAndNewlines), list = addresses ?? []
        if typed.isEmpty { return "Enter the EFB device's IPv4 address." }
        let address = Self.canonical(typed) ?? typed
        if list.contains(address) { return "\(address): listed twice." }
        if list.count >= Self.maxAddresses { return "Up to \(Self.maxAddresses) EFB addresses." }
        guard Self.canonical(typed) != nil else { return "\(address): Enter a valid IPv4 address, not a hostname." }
        guard sbio_efb_candidate(address, UInt16(outputPort) ?? 0, source, UInt16(inputPort) ?? 0) != 0 else {
            return "\(address): Use the other EFB device's unicast IPv4 address."
        }
        addresses = list + [address]
        return nil
    }
    /// Why Start cannot use this route, or nil.
    var routeError: String? {
        let list = addresses ?? []
        if thisDevice == false && list.isEmpty { return "Turn on This device or add an EFB address." }
        if list.count > Self.maxAddresses { return "Up to \(Self.maxAddresses) EFB addresses." }
        for (index, address) in list.enumerated() where list[..<index].contains(address) { return "\(address): listed twice." }
        return nil
    }
    /// The input shares its port only for loopback output on that same port; otherwise it stays exclusive.
    var sharesInput: Bool {
        guard let input = UInt16(inputPort), let output = UInt16(outputPort) else { return false }
        return thisDevice != false && input == output
    }
    /// Numeric IPv4 in 127.0.0.0/8, parsed like the C adapter; anything else is not loopback.
    static func isLoopback(_ address: String) -> Bool {
        var ip: UInt32 = 0
        return sb_parse_ipv4(address, &ip) == 1 && ip >> 24 == 127
    }
    /// Receiver web requests (keepalive, Compatibility Mode) go only to a receiver on the network,
    /// never to a loopback source such as the synthetic replay route.
    var contactsReceiver: Bool { !Self.isLoopback(source) }
}
struct BridgeSnapshot {
    var efbs: [DiscoveredEFB] = []
    var discoveryListening = false
    var discoveryError: String?
    /// Result of the latest automatic Compatibility Mode request; nil when none was sent.
    var compatibilityRequest: String?
    /// Result of the latest receiver status request (keepalive or silence recovery).
    var receiverContact: String?
    /// Latest shared-input rebind result after a WiFi address change; nil when none happened.
    var inputRebind: String?
    /// Fresh config/sensors.json readings from the receiver's statistics stream; nil when none or stale.
    var readings: ReceiverReadings?
    /// Battery, CO and temperature since Start, one point a minute.
    var sensorHistory = SensorHistory()
    /// Traffic callouts to speak, made since the last snapshot; empty with Traffic callouts off.
    var callouts: [String] = []
    /// The EFB addresses this run now sends to after a user-confirmed follow switch; nil while unchanged.
    var followedAddresses: [String]?
    /// Pending EFB candidate awaiting explicit user confirmation before switching or persisting.
    var pendingFollow: PendingEFBFollow?
    /// Per EFB address while forwarding: "answering" or "not answering"; missing means "not seen yet".
    var efbStates: [String: String] = [:]
    /// True while every listed address is checked (the follow thread runs); efbStates means nothing otherwise.
    var checksEFBs = false
    /// Listed destinations (127.0.0.1 for This device) whose latest send failed.
    var unreachable: [String] = []
    /// Latest message from following the EFB (switched, or none or several devices answer).
    var followMessage: String?
    var received: UInt64 = 0, forwarded: UInt64 = 0, sendErrors: UInt64 = 0
    var traffic: UInt32 = 0, weather: UInt32 = 0, heartbeat: UInt32 = 0
    var crcBad: UInt32 = 0, parityBad: UInt32 = 0
    var gps = false, mode: Int32 = 0
    var age = -1.0, elapsed = 0.0, maxGap = 0.0
    /// The Sentry's own fix, read for the GPS cross-reference only; the worker never changes it.
    var sentryFix = SentryFix()
    /// Range plot: farthest aircraft heard directly per 10-degree bearing in NM, [1090ES, UAT], north first.
    var range: [[Double]] = [[], []]
    var detail = "Ready to bridge"
    func activity(since previous: BridgeSnapshot) -> String {
        if age < 0 { return "Waiting for data" }
        if age >= 3 { return "Receiver silent" }
        let sent = forwarded > previous.forwarded
        if sendErrors > previous.sendErrors { return sent ? "Forwarding • output errors" : "Output errors" }
        if sent { return "Receiving • forwarding" }
        if forwarded == 0 && sendErrors > 0 { return "Output errors" }
        return "Receiving"
    }
    /// Subtitle for the system's Bridge Session Live Activity. It reports the receiver and GPS
    /// state the app itself shows; "sent" is UDP transport, not confirmed EFB receipt.
    func sessionSubtitle(minutes: Int, locale: Locale = .current) -> String {
        let progress = "\(Int(elapsed / 60))/\(minutes) min"
        if age < 0 { return "Waiting for receiver • \(progress)" }
        if age >= 3 { return "Receiver silent \(Int(age)) s • \(progress)" }
        let count = { (value: UInt64) in value.formatted(.number.locale(locale)) }
        return "\(gps ? "GPS fix" : "No GPS fix") • \(count(UInt64(traffic))) traffic • \(count(forwarded)) sent • \(progress)"
    }
    init() {}
    init(_ s: sbio_status) {
        received = s.received; forwarded = s.forwarded; sendErrors = s.send_errors
        traffic = s.traffic; weather = s.weather; heartbeat = s.heartbeat; crcBad = s.crc_bad; parityBad = s.parity_bad
        gps = s.gps_valid != 0; mode = s.mode; age = s.age; elapsed = s.elapsed; maxGap = s.max_gap
        sentryFix = SentryFix(gps: gps, valid: s.own_valid != 0, lat: s.own_lat, lon: s.own_lon, age: s.own_age)
        let sectors = withUnsafeBytes(of: s.range_nm) { Array($0.bindMemory(to: Double.self)) }
        range = [Array(sectors[0..<36]), Array(sectors[36..<72])]
        var detail = s.detail
        self.detail = withUnsafePointer(to: &detail) {
            $0.withMemoryRebound(to: CChar.self, capacity: 256) { String(cString: $0) }
        }
    }
}
// The worker exclusively owns the sockets and C decoder. Networking polls wait at most 50 ms between Stop checks.
final class BridgeWorker: @unchecked Sendable {
    private static let discoveryQueue = DispatchQueue(label: "io.sentrybridge.discovery", qos: .userInitiated)
    // Receiver web requests run on this worker's own queue, never on the UDP worker or a queue
    // shared with a replacement worker; Stop or the end of a run cancels queued and active ones.
    private let receiverQueue = DispatchQueue(label: "io.sentrybridge.receiver", qos: .userInitiated)
    private let cancel = sbio_cancel_create()
    private let receiverHTTPPort: UInt16, loopbackReceiver: Bool
    // Following a moved EFB; host tests replace the probe and the local address, never the rule.
    // A replaced probe still receives this worker's cancel token.
    private let followCheckS: Double, sweepProbe: (([String], OpaquePointer?) -> [Bool]?)?, localAddress: (String) -> String?
    private let readsLoopbackStats: Bool
    // Host tests can refuse the switch to check that a refused one changes nothing but its message.
    private let refusesSwitch: Bool
    init() {
        receiverHTTPPort = 80; loopbackReceiver = false; readsLoopbackStats = false; refusesSwitch = false
        followCheckS = EFBFollower.checkS; sweepProbe = nil; localAddress = EFBSweep.localAddress(receiver:)
    }
    #if SBIO_TESTING
    /// Host tests only: an unprivileged receiver web port and, optionally, a loopback fake receiver.
    init(receiverHTTPPort: UInt16, loopbackReceiver: Bool = false, readsLoopbackStats: Bool = false) {
        self.receiverHTTPPort = receiverHTTPPort; self.loopbackReceiver = loopbackReceiver
        self.readsLoopbackStats = readsLoopbackStats; refusesSwitch = false
        followCheckS = EFBFollower.checkS; sweepProbe = nil; localAddress = EFBSweep.localAddress(receiver:)
    }
    /// Host tests only: a stubbed probe (no real network) and local address, and a short check interval.
    convenience init(followCheckS: Double, local: String?, probe: @escaping ([String]) -> [Bool]?) {
        self.init(followCheckS: followCheckS, local: local, cancellableProbe: { addresses, _ in probe(addresses) })
    }
    /// Host tests only: a probe given this worker's cancel token, as the real one is.
    init(followCheckS: Double, local: String?, refusesSwitch: Bool = false, cancellableProbe: @escaping ([String], OpaquePointer?) -> [Bool]?) {
        receiverHTTPPort = 80; loopbackReceiver = false; readsLoopbackStats = false
        self.followCheckS = followCheckS; sweepProbe = cancellableProbe; localAddress = { _ in local }
        self.refusesSwitch = refusesSwitch
    }
    #endif
    private var probe: ([String]) -> [Bool]? {
        guard let sweepProbe else { return EFBSweep.probe(cancel) }
        return { [cancel] in sweepProbe($0, cancel) }
    }
    // Queued and active requests retain this worker, so the token outlives every request using it.
    deinit { sbio_cancel_destroy(cancel) }
    private let lock = NSLock()
    private var stopped = false
    func stop() { lock.lock(); stopped = true; lock.unlock(); sbio_cancel_set(cancel) }
    private var shouldStop: Bool { lock.lock(); defer { lock.unlock() }; return stopped }
    private var ended = false
    /// Helpers (statistics reader, EFB follower) run while this worker's run lasts and Stop is not pressed.
    private var helpersRun: Bool { lock.lock(); defer { lock.unlock() }; return !stopped && !ended }
    private var readings: ReceiverReadings?, readingsAt = -Double.infinity
    private var history = SensorHistory(), historyStart = 0.0
    private var lastReceive: Double?
    // Where this run sends, This device first. The follower only records an unconfirmed pendingCandidate;
    // confirmedDestination is populated strictly by explicit user confirmation (confirmFollow), and the UDP
    // loop applies it only after the adapter accepts the new address.
    private var targets: [String] = []
    private var pendingCandidate: PendingEFBFollow?, confirmedDestination: PendingEFBFollow?, dismissedCandidate: PendingEFBFollow?
    /// A user-confirmed switch the adapter accepted, for the follow rule to record on its next check.
    private var acceptedSwitch: PendingEFBFollow?
    private var followedAddresses: [String]?, followMessage: String?, efbStates: [String: String] = [:]
    /// Set by the worker when the adapter refused a switch; the follow thread takes it.
    private var refusedSwitch: String?
    /// Clears an unconfirmed pending candidate (all when current is nil, or the one for current) and drops
    /// its matching candidate prompt so stale candidates cannot remain visible or be confirmed. Caller holds lock.
    private func clearPendingCandidate(for current: String? = nil) {
        guard let cleared = pendingCandidate, current == nil || cleared.from == current else { return }
        pendingCandidate = nil
        if followMessage == EFBFollower.candidateMessage(from: cleared.from, to: cleared.to) {
            followMessage = nil
        }
    }
    /// Explicitly confirms switching from a silent EFB to the surfaced candidate.
    func confirmFollow(from current: String, to target: String) {
        lock.lock(); defer { lock.unlock() }
        let candidate = PendingEFBFollow(from: current, to: target)
        guard !stopped, !ended, pendingCandidate == candidate,
              targets.contains(current), !targets.contains(target), confirmedDestination == nil else { return }
        pendingCandidate = nil
        confirmedDestination = candidate
    }
    /// Explicitly dismisses the surfaced candidate and keeps sending to the configured EFB.
    func dismissFollow(from current: String, to target: String) {
        lock.lock(); defer { lock.unlock() }
        let candidate = PendingEFBFollow(from: current, to: target)
        guard !stopped, !ended, pendingCandidate == candidate else { return }
        pendingCandidate = nil
        dismissedCandidate = candidate
        followMessage = "Dismissed EFB candidate \(target) for \(current); keeping \(current)."
    }
    private var compatibilityResult: String?
    private var contactResult: String?
    private var contactInFlight = false
    // A Sentry stops streaming to a WiFi client that sends it nothing for a while; a read-only status
    // request keeps this client active and restores the stream. One request at a time.
    /// false when an earlier request is still running and nothing was queued.
    @discardableResult
    private func contactReceiver(_ receiver: String, reason: String, openPage: Bool = false) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard !contactInFlight else { return false }
        contactInFlight = true
        receiverQueue.async { [self] in
            var error = [CChar](repeating: 0, count: 256)
            let status = sbio_request_status(receiver, receiverHTTPPort, 3000, cancel, &error, error.count)
            // Silence recovery, unconfirmed: a browser loading the status page also opens its WebSocket at /.
            var page = ""
            if openPage, status > 0 {
                var pageError = [CChar](repeating: 0, count: 256)
                if let ws = sbio_ws_open(receiver, receiverHTTPPort, "/", 3000, cancel, &pageError, pageError.count) {
                    // Stay up to 3 s, as an open page would; the handshake is the attempt, so it is reported as opened.
                    var data: UnsafePointer<UInt8>?, length = 0
                    _ = sbio_ws_message(ws, 3, cancel, &data, &length, &pageError, pageError.count)
                    sbio_ws_close(ws, 1)
                    page = "; status page opened"
                } else { page = "; status page: " + String(cString: pageError) }
            }
            lock.lock(); defer { lock.unlock() }
            contactInFlight = false
            if status != SBIO_HTTP_CANCELLED { contactResult = "\(reason): " + (status > 0 ? "HTTP \(status)" : String(cString: error)) + page }
        }
        return true
    }
    private func requestCompatibility(_ receiver: String) {
        lock.lock(); compatibilityResult = "Compatibility Mode request queued"; lock.unlock()
        receiverQueue.async { [self] in
            var error = [CChar](repeating: 0, count: 256)
            let status = sbio_request_compatibility(receiver, receiverHTTPPort, 5000, cancel, &error, error.count)
            guard status != SBIO_HTTP_CANCELLED else { return }
            let result = status == 200 ? "Compatibility Mode requested (HTTP 200)"
                : status > 0 ? "Compatibility Mode request failed (HTTP \(status))"
                : "Compatibility Mode request failed: \(String(cString: error))"
            lock.lock(); compatibilityResult = result; lock.unlock()
        }
    }
    /// Find EFB: announcements (listen false: the running bridge holds the port and lists them) and a
    /// sweep of the receiver's network for devices that do not announce, reported once as "Device" on
    /// the EFB UDP port. finish comes only after the sweep has ended, on every path; Stop cancels it.
    func findEFBs(_ settings: BridgeSettings, listen: Bool = true, update: @escaping ([DiscoveredEFB]) -> Void,
                 swept: @escaping ([DiscoveredEFB]) -> Void = { _ in }, finish: @escaping (String?) -> Void) {
        Self.discoveryQueue.async { [self] in
            let sweeping = DispatchGroup()
            // Not on the receiver's WiFi: announcements only.
            if !shouldStop, let local = localAddress(settings.source) {
                sweeping.enter()
                DispatchQueue.global(qos: .userInitiated).async { [self] in
                    defer { sweeping.leave() }
                    let port = UInt16(settings.outputPort) ?? 0, input = UInt16(settings.inputPort) ?? 0
                    let found = EFBSweep.sweep(local: local, exclude: [settings.source], probe: probe, cancelled: { shouldStop })
                        .filter { sbio_efb_candidate($0, port, settings.source, input) != 0 }
                    let now = sbio_now()
                    if !shouldStop { swept(found.map { DiscoveredEFB(address: $0, port: port, app: "Device", seen: now) }) }
                }
            }
            var error: String?
            defer { sweeping.wait(); finish(error) }
            guard listen else { return }
            do {
                guard !shouldStop else { return }
                let listener = try EFBListener(port: UInt16(settings.discoveryPort ?? "63093") ?? 0)
                defer { listener.close() }
                let cache = EFBAnnouncements(settings)
                let deadline = sbio_now() + 6
                var lastUpdate = 0.0
                while !shouldStop && sbio_now() < deadline {
                    try listener.step(cache, timeout: 50)
                    let now = sbio_now()
                    if !shouldStop && now - lastUpdate >= 1 { update(cache.snapshot()); lastUpdate = now }
                }
                if !shouldStop { update(cache.snapshot()) }
                listener.close()
            } catch let caught { error = caught.localizedDescription }
        }
    }
    func run(_ settings: BridgeSettings, duration: Double?, demo: Bool = false,
             update: @escaping (BridgeSnapshot) -> Void,
             finish: @escaping (String?, Bool) -> Void) {
        DispatchQueue(label: "io.sentrybridge.udp", qos: .userInitiated).async { [self] in
            let helpers = DispatchGroup()
            let result = process(settings, duration: duration, demo: demo, helpers: helpers, update: update)
            // A finished run sends nothing more to the receiver, however it ended.
            lock.lock(); ended = true; lock.unlock()
            sbio_cancel_set(cancel)
            // However the run ended (Stop, its length completed, a UDP failure), the cancel above also stops
            // the reader's waits and the follower's probes, which watch the same token, so both end within
            // about 50 ms, a sweep in progress included. A new Start comes only after this run.
            helpers.wait()
            let flightError = demo ? nil : FlightLogs.save()
            // Socket close precedes completion; a restart cannot race the previous bind.
            finish(result.0 ?? flightError, result.1)
        }
    }
    private func process(_ settings: BridgeSettings, duration: Double?, demo: Bool, helpers: DispatchGroup,
                         update: (BridgeSnapshot) -> Void) -> (String?, Bool) {
        guard !shouldStop else { return (nil, false) }
        // An exited search must release its socket before a bridge can bind that port.
        let released = DispatchSemaphore(value: 0)
        Self.discoveryQueue.async { released.signal() }
        while released.wait(timeout: .now() + .milliseconds(10)) == .timedOut {
            // Stop must not wait for a different search's six-second listening period.
            if shouldStop { return (nil, false) }
        }
        guard !shouldStop else { return (nil, false) }
        let destinations = settings.destinations
        guard let first = destinations.first else { return ("Turn on This device or add an EFB address.", false) }
        var error = [CChar](repeating: 0, count: 512)
        let opened = demo ? sbio_open_demo(UInt16(settings.inputPort) ?? 0, &error, error.count) : sbio_open_shared(settings.source, UInt16(settings.inputPort) ?? 0,
                                        first, UInt16(settings.outputPort) ?? 0,
                                        settings.sharesInput ? 1 : 0, &error, error.count)
        guard let io = opened else {
            return (String(cString: error), false)
        }
        defer { sbio_close(io) }
        // A log a crash left behind is saved first (one that cannot be is kept and saved after this run)
        var flight: FileHandle?
        if !demo { FlightLogs.save(); if settings.flightLog == true { flight = FlightLogs.open() } }
        defer { try? flight?.close() }
        let pointsCap = 64 * 1024
        var points = [CChar](repeating: 0, count: pointsCap)
        var said = [CChar](repeating: 0, count: 64 * 1024)
        if !demo {
            for address in destinations.dropFirst() where sbio_add_destination(io, address) != 0 {
                return ("\(address): Use the other EFB device's unicast IPv4 address, then Start again.", false)
            }
        }
        let cache = EFBAnnouncements(settings)
        var listener: EFBListener?
        var discoveryError: String?
        let discoveryPort = demo ? 0 : UInt16(settings.discoveryPort ?? "63093") ?? 0
        let sharesInput = discoveryPort != 0 && discoveryPort == UInt16(settings.inputPort)
        if sharesInput {
            sbio_observe(io, { context, bytes, count, source in
                guard let context else { return }
                Unmanaged<EFBAnnouncements>.fromOpaque(context).takeUnretainedValue().receive(bytes, count: count, hostAddress: source)
            }, Unmanaged.passUnretained(cache).toOpaque())
        } else if discoveryPort != 0 {
            do { listener = try EFBListener(port: discoveryPort) }
            catch { discoveryError = error.localizedDescription }
        }
        defer {
            sbio_observe(io, nil, nil); listener?.close()
            withExtendedLifetime(cache) {}
        }
        lock.lock(); targets = demo ? [] : destinations; history = SensorHistory(); historyStart = sbio_now(); lock.unlock()
        // Readings while forwarding, Compatibility Mode included; never in the demo or from a loopback source.
        if !demo && (settings.contactsReceiver || readsLoopbackStats) {
            let reader = ReceiverReadingsReader(receiver: settings.source, port: receiverHTTPPort, cancel: cancel,
                                                running: { [self] in helpersRun }, publish: { [self] values in
                lock.lock(); readings = values; readingsAt = sbio_now(); history.add(readingsAt - historyStart, values.values); lock.unlock()
            })
            helpers.enter()
            DispatchQueue(label: "io.sentrybridge.readings", qos: .utility).async { reader.run(); helpers.leave() }
        }
        // Follow moved EFBs on other devices.
        let checksEFBs = !demo && (settings.contactsReceiver || sweepProbe != nil) && !(settings.addresses ?? []).isEmpty
        if checksEFBs {
            helpers.enter()
            DispatchQueue(label: "io.sentrybridge.follow", qos: .utility).async { [self] in follow(settings); helpers.leave() }
        }
        var lastUpdate = 0.0, lastContact = -Double.infinity, lastRefresh = 0.0, lastPage = -Double.infinity
        var inputRebind: String?
        while !shouldStop {
            guard sbio_step(io, 50) == 0 else { return ("UDP reception failed. Check WiFi and Local Network access.", false) }
            guard !shouldStop else { return (nil, false) }
            lock.lock(); let next = confirmedDestination; confirmedDestination = nil; lock.unlock()
            if let next {
                let accepted = !refusesSwitch && sbio_replace_destination(io, next.from, next.to) == 0
                lock.lock()
                if accepted {
                    acceptedSwitch = next
                    targets = targets.map { $0 == next.from ? next.to : $0 }
                    followedAddresses = targets.filter { !BridgeSettings.isLoopback($0) }
                    efbStates[next.from] = nil; efbStates[next.to] = "answering"
                    followMessage = EFBFollower.followMessage(from: next.from, to: next.to)
                } else {
                    followMessage = "The EFB at \(next.from) stopped answering, but \(next.to) cannot be used; still sending to \(next.from)."
                    refusedSwitch = next.from
                }
                lock.unlock()
            }
            do { try listener?.step(cache) }
            catch { discoveryError = error.localizedDescription; listener?.close(); listener = nil }
            // The core schedules at most 3 requests per encrypted episode, 20 s apart.
            if settings.contactsReceiver || loopbackReceiver, settings.restoreCompatibility ?? true, sbio_wants_enable(io) != 0 { requestCompatibility(settings.source) }
            let now = sbio_now()
            if now - lastUpdate >= 1 {
                var s = sbio_status(); sbio_snapshot(io, &s)
                lock.lock(); if s.age >= 0 { lastReceive = now - s.age }; lock.unlock()
                if let handle = flight {
                    let n = Int(sbio_flight_points(io, Date().timeIntervalSince1970, &points, pointsCap))
                    do {
                        if n > 0, try handle.offset() + UInt64(n) > FlightLogs.limit { try? handle.close(); flight = nil }
                        else if n > 0 { try handle.write(contentsOf: Data(bytes: points, count: n)) }
                    } catch { try? handle.close(); flight = nil }
                }
                // Contact at start, every 30 s while receiving, every 5 s while silent.
                let silent = s.age < 0 || s.age >= 3
                // A new DHCP lease leaves a shared input on the old address; rebind in place.
                if settings.sharesInput, silent, now - lastRefresh >= 5 {
                    let result = sbio_refresh_shared_input(io)
                    if result != 0 { var detail = sbio_status(); sbio_snapshot(io, &detail); inputRebind = BridgeSnapshot(detail).detail }
                    lastRefresh = now
                }
                if settings.contactsReceiver || loopbackReceiver, now - lastContact >= (silent ? 5 : 30) {
                    // Silent since start counts too: age stays -1 until the first datagram.
                    let openPage = (s.age >= 0 ? s.age : s.elapsed) >= 15 && now - lastPage >= 30
                    if contactReceiver(settings.source, reason: silent ? "Receiver silent; status request" : "Keepalive", openPage: openPage) {
                        lastContact = now
                        if openPage { lastPage = now }
                    }
                }
                var value = BridgeSnapshot(s)
                if settings.trafficCallouts == true {
                    let n = Int(sbio_callouts(io, &said, said.count))
                    value.callouts = String(decoding: Data(bytes: said, count: n), as: UTF8.self).split(separator: "\n").map(String.init)
                }
                value.efbs = cache.snapshot(); value.discoveryListening = sharesInput || listener != nil
                value.discoveryError = discoveryError
                lock.lock(); value.compatibilityRequest = compatibilityResult; value.receiverContact = contactResult
                value.readings = now - readingsAt <= ReceiverReadingsReader.staleS ? readings : nil
                value.sensorHistory = history
                value.followedAddresses = followedAddresses; value.pendingFollow = pendingCandidate; value.followMessage = followMessage
                value.efbStates = efbStates.filter { targets.contains($0.key) }
                value.unreachable = targets.enumerated().filter { s.unreachable & (1 << UInt32($0.offset)) != 0 }.map(\.element)
                lock.unlock()
                value.checksEFBs = checksEFBs
                value.inputRebind = inputRebind
                update(value); lastUpdate = now
                if let duration, s.elapsed >= duration { return (nil, true) }
            }
        }
        return (nil, false)
    }
    /// While forwarding, check every Other device address at once every 30 s and keep its state. When exactly one
    /// EFB that answered before missed two checks, while receiver data still arrives and this device is on the
    /// receiver's network, sweep and surface the one unlisted answering device as a pending candidate awaiting
    /// explicit user confirmation (confirmFollow / dismissFollow). Never switches or persists silently.
    private func follow(_ settings: BridgeSettings) {
        var rule = EFBFollower()
        let port = UInt16(settings.outputPort) ?? 0, input = UInt16(settings.inputPort) ?? 0
        while helpersRun {
            let wake = sbio_now() + followCheckS
            while helpersRun && sbio_now() < wake { Thread.sleep(forTimeInterval: 0.05) }
            lock.lock(); let listed = targets, heard = lastReceive, accepted = acceptedSwitch, refusal = refusedSwitch, dismissed = dismissedCandidate
            acceptedSwitch = nil; refusedSwitch = nil; dismissedCandidate = nil; lock.unlock()
            if let accepted { rule.followed(from: accepted.from, to: accepted.to) }
            if let refusal { rule.refused(refusal) }
            if let dismissed { rule.dismissed(from: dismissed.from, to: dismissed.to) }
            let others = listed.filter { !BridgeSettings.isLoopback($0) }
            guard helpersRun, !others.isEmpty, let heard, sbio_now() - heard < 10 else { continue }
            guard let answers = probe(others), answers.count == others.count, helpersRun else { continue }
            let answering = Set(zip(others, answers).filter { $0.1 }.map { $0.0 })
            let decision = rule.checked(others, answering: answering)
            lock.lock()
            efbStates = rule.states
            if let pending = pendingCandidate, answering.contains(pending.from) || !listed.contains(pending.from) {
                clearPendingCandidate()
            }
            lock.unlock()
            guard case .sweep(let current) = decision else {
                lock.lock()
                clearPendingCandidate()
                if case .report(let message) = decision { followMessage = message }
                lock.unlock()
                continue
            }
            lock.lock()
            if let pending = pendingCandidate, pending.from != current { clearPendingCandidate() }
            lock.unlock()
            guard let local = localAddress(settings.source) else {
                lock.lock()
                clearPendingCandidate(for: current)
                lock.unlock()
                continue
            }
            let found = EFBSweep.sweep(local: local, exclude: [settings.source], probe: probe, cancelled: { !helpersRun })
                .filter { sbio_efb_candidate($0, port, settings.source, input) != 0 }
            guard helpersRun else { continue }
            switch rule.swept(found, current: current, listed: Set(listed)) {
            case .keep, .sweep:
                lock.lock()
                efbStates = rule.states
                clearPendingCandidate(for: current)
                lock.unlock()
            case .report(let message):
                lock.lock()
                clearPendingCandidate(for: current)
                followMessage = message
                lock.unlock()
            case .follow(let target):
                lock.lock()
                let candidate = PendingEFBFollow(from: current, to: target)
                guard !stopped, !ended, targets == listed, confirmedDestination == nil,
                      refusedSwitch != current, dismissedCandidate != candidate else {
                    clearPendingCandidate(for: current)
                    lock.unlock()
                    continue
                }
                if pendingCandidate != candidate {
                    pendingCandidate = candidate
                    followMessage = EFBFollower.candidateMessage(from: current, to: target)
                }
                lock.unlock()
            }
        }
    }
}

/// Flight logs: sb_flight_points lines appended each second while flying, then a GPX and a KML file from
/// sb_flight_export after the run. All in Application Support, out of the Files app until shared.
enum FlightLogs {
    static let limit: UInt64 = 32 * 1024 * 1024  // the export reads the whole log into memory
    static var directory: URL { URL.applicationSupportDirectory.appending(path: "Flights", directoryHint: .isDirectory) }
    static var log: URL { directory.appending(path: "flight-log.csv") }
    /// Saved GPX and KML files, newest first.
    static func saved() -> [URL] {
        let files = (try? FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)) ?? []
        return files.filter { ["gpx", "kml"].contains($0.pathExtension) }.sorted { $0.lastPathComponent > $1.lastPathComponent }
    }
    static func open() -> FileHandle? {
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: log.path) { FileManager.default.createFile(atPath: log.path, contents: nil) }
        guard let handle = try? FileHandle(forWritingTo: log) else { return nil }
        _ = try? handle.seekToEnd()
        return handle
    }
    /// The log as a GPX and a KML file, then removed. A log without a GPS fix is dropped; one that cannot be
    /// saved stays for the next try. Returns why it could not be saved, or nil.
    @discardableResult static func save() -> String? {
        guard let data = try? Data(contentsOf: log) else { return nil }  // no log
        var written: [URL] = [], stem = ""
        do {
            for (ext, kml) in [("gpx", false), ("kml", true)] {
                guard let exported = export(data, kml: kml) else { break }  // no GPS fix in the whole log
                let (doc, first) = exported
                if stem.isEmpty {  // one name free for both files, so the pair stays together
                    let format = DateFormatter()
                    format.locale = Locale(identifier: "en_US_POSIX"); format.timeZone = TimeZone(identifier: "UTC")
                    format.dateFormat = "'flight-'yyyyMMdd-HHmm'Z'"
                    let base = format.string(from: Date(timeIntervalSince1970: TimeInterval(first)))
                    var n = 2
                    stem = base
                    while ["gpx", "kml"].contains(where: { FileManager.default.fileExists(atPath: directory.appending(path: "\(stem).\($0)").path) }) {
                        stem = "\(base)-\(n)"; n += 1
                    }
                }
                let url = directory.appending(path: "\(stem).\(ext)")
                try doc.write(to: url, options: .atomic)
                written.append(url)
            }
            try FileManager.default.removeItem(at: log)
            return nil
        } catch {
            for url in written { try? FileManager.default.removeItem(at: url) }
            return "Flight log could not be saved: \(error.localizedDescription)"
        }
    }
    private final class Sink { var data = Data() }
    /// sb_flight_export: the document and the first ownship time, or nil without an ownship point.
    static func export(_ log: Data, kml: Bool) -> (Data, Int64)? {
        let sink = Sink()
        var first: Int64 = 0
        let tracks = log.withUnsafeBytes { raw in
            sb_flight_export(raw.bindMemory(to: CChar.self).baseAddress, raw.count, kml ? 1 : 0, &first, { context, bytes, count in
                guard let context, let bytes else { return }
                Unmanaged<Sink>.fromOpaque(context).takeUnretainedValue().data.append(bytes, count: count)
            }, Unmanaged.passUnretained(sink).toOpaque())
        }
        withExtendedLifetime(sink) {}
        guard tracks > 0 else { return nil }
        return (sink.data, first)
    }
}
