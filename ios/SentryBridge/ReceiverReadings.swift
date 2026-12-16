import Foundation

/// One row of config/sensors.json, the table desktop (ws_probe.SENSORS) and Android
/// (NativeDiagnostics.sensorValues) read too; tests/data/stats-cases.json checks all three.
struct Sensor: Decodable {
    let name: String, suffixes: [String], low: Double, high: Double, digits: Int, unit: String, label: String
    let scale: Double?
}

/// Readings from the receiver's /stats WebSocket, by Sensor.name. Values are matched on the end of
/// the flattened path, so the nesting may change; the first listed suffix with a plausible raw
/// number wins, then it is multiplied by the optional scale and rounded half up to digits.
struct ReceiverReadings: Equatable {
    /// The bundled config/sensors.json; the host tests set it from the checkout.
    static var table: [Sensor] = Bundle.main.url(forResource: "sensors", withExtension: "json")
        .flatMap { try? Data(contentsOf: $0) }.flatMap { try? JSONDecoder().decode([Sensor].self, from: $0) } ?? []
    var values: [String: Double] = [:]
    var isEmpty: Bool { values.isEmpty }
    var coPpm: Int? { values["coPpm"].map { Int($0) } }
    /// The receiver's own CO alarm level (coAlarmLevel in its settings), when it reported one.
    var coAlarmPpm: Int?
    /// CO level the warning starts at when the receiver reported no alarm level; the warning then never calls
    /// it the receiver's (the same rule and wording as desktop and Android).
    static let coWarningPpm = 50
    var coWarning: String? {
        guard let coPpm else { return nil }
        if let level = coAlarmPpm {
            return coPpm >= level ? "Carbon monoxide \(coPpm) ppm, at or above the receiver's alarm level (\(level) ppm)." : nil
        }
        return coPpm >= Self.coWarningPpm ? "Carbon monoxide \(coPpm) ppm, at or above 50 ppm." : nil
    }
    /// coAlarmLevel from the receiver's settings JSON when it is a number of at least 1 ppm, else nil.
    static func alarmLevel(settings: Data) -> Int? {
        struct Settings: Decodable { let coAlarmLevel: Double? }
        guard let level = (try? JSONDecoder().decode(Settings.self, from: settings))?.coAlarmLevel,
              level >= 1, level < 1_000_000 else { return nil }
        return Int(level)
    }
    func text(_ sensor: Sensor) -> String {
        values[sensor.name].map { String(format: "%.\(sensor.digits)f", $0) + sensor.unit } ?? "-"
    }

    /// Plausible readings in one /stats message; nil when it is not UTF-8 JSON (the message is skipped).
    static func parse(_ data: Data) -> ReceiverReadings? {
        guard let text = String(data: data, encoding: .utf8), let value = StatsJSON.parse(text) else { return nil }
        let flat = flatten(value)
        var out = ReceiverReadings()
        for sensor in table {
            for suffix in sensor.suffixes {
                if let found = flat.first(where: { (key, number) in
                    (key == suffix || key.hasSuffix("." + suffix)) && number.map { sensor.low <= $0 && $0 <= sensor.high } == true
                })?.1 {
                    let scale = pow(10, Double(sensor.digits))
                    // Half up, as desktop and Android round.
                    out.values[sensor.name] = (found * (sensor.scale ?? 1) * scale + 0.5).rounded(.down) / scale
                    break
                }
            }
        }
        return out
    }
    /// Lower-case flattened paths ("sensor.ats.temp_c", "list[0].x") in document order, with the
    /// numbers they hold (nil for any other value). A path seen twice keeps its first place and
    /// its last value, as the desktop's dictionaries do: once for the paths as written, then once
    /// more after lowering them.
    static func flatten(_ value: StatsJSON) -> [(String, Double?)] {
        var raw: [(String, Double?)] = []
        func walk(_ value: StatsJSON, _ prefix: String) {
            switch value {
            case .object(let members): for (key, member) in members { walk(member, prefix.isEmpty ? key : "\(prefix).\(key)") }
            case .array(let items): for (index, item) in items.enumerated() { walk(item, "\(prefix)[\(index)]") }
            case .number(let number): raw.append((prefix, number))
            case .other: raw.append((prefix, nil))
            }
        }
        walk(value, "")
        return merged(merged(raw).map { ($0.0.lowercased(), $0.1) })
    }
    private static func merged(_ pairs: [(String, Double?)]) -> [(String, Double?)] {
        var out: [(String, Double?)] = [], index: [String: Int] = [:]
        for (key, value) in pairs {
            if let at = index[key] { out[at].1 = value } else { index[key] = out.count; out.append((key, value)) }
        }
        return out
    }
}

/// Battery, CO and temperature over a run, one point a minute: the last battery and temperature reading and the
/// highest CO in that minute, nil for a minute without one. The same as desktop (ws_probe.SensorHistory) and Android;
/// tests/data/history-cases.json checks all three.
struct SensorHistory: Equatable {
    static let step = 60.0, names = ["batteryPercent", "coPpm", "temperatureC"]
    let max: Int
    private(set) var first = 0
    private(set) var points: [[String: Double]] = []
    init(max: Int = 600) { self.max = max }  // 10 hours
    /// t: seconds since the run started.
    mutating func add(_ t: Double, _ values: [String: Double]) {
        let minute = Int((t / Self.step).rounded(.down)), last = first + points.count - 1
        if !points.isEmpty && minute < last { return }
        if points.isEmpty || minute - last >= max { first = minute; points = [[:]] }  // a gap this long has nothing worth keeping
        while first + points.count - 1 < minute { points.append([:]) }
        for name in Self.names {
            guard let value = values[name] else { continue }
            points[points.count - 1][name] = name == "coPpm" ? Swift.max(points[points.count - 1][name] ?? value, value) : value
        }
        if points.count > max { points.removeFirst(points.count - max) }
        first = minute - points.count + 1
    }
    func series(_ name: String) -> [Double?] { points.map { $0[name] } }
}

/// A JSON value with object members in document order (Foundation's parser does not keep it). The
/// grammar is the desktop's (Python json): NaN and Infinity are accepted, a repeated member keeps
/// its first place and its last value, and anything else invalid rejects the whole message.
indirect enum StatsJSON {
    case object([(String, StatsJSON)]), array([StatsJSON]), number(Double), other
    static func parse(_ text: String) -> StatsJSON? {
        var parser = Parser(bytes: Array(text.utf8))
        parser.space()
        guard let value = parser.value(depth: 0) else { return nil }
        parser.space()
        return parser.at == parser.bytes.count ? value : nil
    }
    private struct Parser {
        let bytes: [UInt8]
        var at = 0
        mutating func space() { while at < bytes.count, [32, 9, 10, 13].contains(bytes[at]) { at += 1 } }
        mutating func literal(_ word: String) -> Bool {
            let w = Array(word.utf8)
            guard at + w.count <= bytes.count, Array(bytes[at..<at + w.count]) == w else { return false }
            at += w.count; return true
        }
        mutating func value(depth: Int) -> StatsJSON? {
            // Deeper than any receiver message; bounds the recursion on hostile input.
            guard depth < 512, at < bytes.count else { return nil }
            switch bytes[at] {
            case UInt8(ascii: "{"):
                at += 1; space()
                var members: [(String, StatsJSON)] = [], index: [String: Int] = [:]
                if at < bytes.count, bytes[at] == UInt8(ascii: "}") { at += 1; return .object(members) }
                while true {
                    space()
                    guard let key = string() else { return nil }
                    space()
                    guard at < bytes.count, bytes[at] == UInt8(ascii: ":") else { return nil }
                    at += 1; space()
                    guard let member = value(depth: depth + 1) else { return nil }
                    if let existing = index[key] { members[existing].1 = member } else { index[key] = members.count; members.append((key, member)) }
                    space()
                    guard at < bytes.count else { return nil }
                    if bytes[at] == UInt8(ascii: ",") { at += 1; continue }
                    if bytes[at] == UInt8(ascii: "}") { at += 1; return .object(members) }
                    return nil
                }
            case UInt8(ascii: "["):
                at += 1; space()
                var items: [StatsJSON] = []
                if at < bytes.count, bytes[at] == UInt8(ascii: "]") { at += 1; return .array(items) }
                while true {
                    space()
                    guard let item = value(depth: depth + 1) else { return nil }
                    items.append(item); space()
                    guard at < bytes.count else { return nil }
                    if bytes[at] == UInt8(ascii: ",") { at += 1; continue }
                    if bytes[at] == UInt8(ascii: "]") { at += 1; return .array(items) }
                    return nil
                }
            case UInt8(ascii: "\""): return string() == nil ? nil : .other
            default:
                if literal("true") || literal("false") || literal("null") { return .other }
                if literal("NaN") { return .number(.nan) }
                if literal("Infinity") { return .number(.infinity) }
                if literal("-Infinity") { return .number(-.infinity) }
                return number()
            }
        }
        mutating func number() -> StatsJSON? {
            let start = at
            func digits() -> Int { let from = at; while at < bytes.count, (48...57).contains(bytes[at]) { at += 1 }; return at - from }
            if at < bytes.count, bytes[at] == UInt8(ascii: "-") { at += 1 }
            if at < bytes.count, bytes[at] == UInt8(ascii: "0") { at += 1 } else if digits() == 0 { return nil }
            if at + 1 < bytes.count, bytes[at] == UInt8(ascii: "."), (48...57).contains(bytes[at + 1]) { at += 1; _ = digits() }
            if at < bytes.count, bytes[at] == UInt8(ascii: "e") || bytes[at] == UInt8(ascii: "E") {
                let mark = at
                at += 1
                if at < bytes.count, bytes[at] == UInt8(ascii: "+") || bytes[at] == UInt8(ascii: "-") { at += 1 }
                if digits() == 0 { at = mark }  // "1e" is the number 1 followed by an invalid "e"
            }
            // Out-of-range magnitudes become infinite, so no reading accepts them.
            return Double(String(decoding: bytes[start..<at], as: UTF8.self)).map { .number($0) }
        }
        mutating func string() -> String? {
            guard at < bytes.count, bytes[at] == UInt8(ascii: "\"") else { return nil }
            at += 1
            var out: [UInt8] = []
            while at < bytes.count {
                let byte = bytes[at]; at += 1
                switch byte {
                case UInt8(ascii: "\""): return String(decoding: out, as: UTF8.self)
                case 0..<32: return nil  // control characters must be escaped
                case UInt8(ascii: "\\"):
                    guard at < bytes.count else { return nil }
                    let escape = bytes[at]; at += 1
                    switch escape {
                    case UInt8(ascii: "\""), UInt8(ascii: "\\"), UInt8(ascii: "/"): out.append(escape)
                    case UInt8(ascii: "b"): out.append(8)
                    case UInt8(ascii: "f"): out.append(12)
                    case UInt8(ascii: "n"): out.append(10)
                    case UInt8(ascii: "r"): out.append(13)
                    case UInt8(ascii: "t"): out.append(9)
                    case UInt8(ascii: "u"):
                        guard at + 4 <= bytes.count, let unit = UInt32(String(decoding: bytes[at..<at + 4], as: UTF8.self), radix: 16) else { return nil }
                        at += 4
                        var scalar = unit
                        // A surrogate pair is one character; a lone surrogate becomes U+FFFD.
                        if (0xD800..<0xDC00).contains(unit), at + 6 <= bytes.count, bytes[at] == UInt8(ascii: "\\"), bytes[at + 1] == UInt8(ascii: "u"),
                           let low = UInt32(String(decoding: bytes[at + 2..<at + 6], as: UTF8.self), radix: 16), (0xDC00..<0xE000).contains(low) {
                            scalar = 0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00); at += 6
                        }
                        out.append(contentsOf: Array(String(Character(Unicode.Scalar(scalar) ?? "\u{FFFD}")).utf8))
                    default: return nil
                    }
                default: out.append(byte)
                }
            }
            return nil
        }
    }
}

/// While forwarding, listens to the receiver's /stats WebSocket (about two messages a second), the
/// same read-only traffic as the receiver's own statistics page. Reconnects after 10 s without a
/// message (a restarted receiver drops the connection without closing it) and 5 s after a failure.
/// Before each connection it reads the receiver's settings for its CO alarm level (read-only, like the
/// status request), so a level changed in the receiver's settings applies after the next reconnect; a
/// failed read keeps the last level. Every wait checks cancel at least every 50 ms.
struct ReceiverReadingsReader {
    static let silenceS = 10.0, retryS = 5.0, staleS = 5.0
    let receiver: String
    let port: UInt16
    let cancel: OpaquePointer?
    let running: () -> Bool
    let publish: (ReceiverReadings) -> Void
    func run() {
        var alarm: Int?
        while running() {
            var error = [CChar](repeating: 0, count: 256)
            var settings = [CChar](repeating: 0, count: 65536)
            if sbio_request_settings(receiver, port, 3000, &settings, settings.count, cancel, &error, error.count) == 200 {
                alarm = ReceiverReadings.alarmLevel(settings: Data(String(cString: settings).utf8))
            }
            if let ws = sbio_ws_open(receiver, port, "/stats", 5000, cancel, &error, error.count) {
                var data: UnsafePointer<UInt8>?, length = 0
                while running() {
                    let result = sbio_ws_message(ws, Self.silenceS, cancel, &data, &length, &error, error.count)
                    guard result == 1 else { break }  // closed, failed, silent or cancelled: connect again
                    if let data, var values = ReceiverReadings.parse(Data(bytes: data, count: length)),
                       !values.isEmpty, running() { values.coAlarmPpm = alarm; publish(values) }
                }
                sbio_ws_close(ws, 1)
            }
            // An older firmware without /stats, or the receiver is away: retry.
            let retry = sbio_now() + Self.retryS
            while running() && sbio_now() < retry { Thread.sleep(forTimeInterval: 0.05) }
        }
    }
}
