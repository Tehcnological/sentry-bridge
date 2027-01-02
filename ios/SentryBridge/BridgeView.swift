import Charts
import SwiftUI

struct BridgeView: View {
    @ObservedObject var model: BridgeModel
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dynamicTypeSize) private var typeSize
    // Match the main GUI palette while leaving light surfaces native and following System.
    private let accent = Color(red: 18 / 255.0, green: 109 / 255.0, blue: 196 / 255.0)
    // Text/link tint needs stronger contrast on navy rows; filled buttons retain the original blue.
    private var controlTint: Color { colorScheme == .dark ? Color(red: 82 / 255.0, green: 165 / 255.0, blue: 237 / 255.0) : accent }
    private var linkInk: Color { colorScheme == .dark ? controlTint : ink }
    private var background: Color { colorScheme == .dark ? Color(red: 11 / 255.0, green: 23 / 255.0, blue: 39 / 255.0) : Color(uiColor: .systemGroupedBackground) }
    private var surface: Color { colorScheme == .dark ? Color(red: 19 / 255.0, green: 34 / 255.0, blue: 57 / 255.0) : Color(uiColor: .secondarySystemGroupedBackground) }
    private var ink: Color { colorScheme == .dark ? Color(red: 230 / 255.0, green: 237 / 255.0, blue: 247 / 255.0) : .primary }
    private var secondary: Color { colorScheme == .dark ? Color(red: 171 / 255.0, green: 187 / 255.0, blue: 208 / 255.0) : Color(red: 102 / 255.0, green: 102 / 255.0, blue: 102 / 255.0) }
    private var warning: Color { colorScheme == .dark ? Color(red: 237 / 255.0, green: 195 / 255.0, blue: 145 / 255.0) : Color(red: 156 / 255.0, green: 82 / 255.0, blue: 0) }
    @FocusState private var focusedField: String?
    @Namespace private var fieldLabels
    @State private var showDiagnostics = false
    @State private var showSettings = false
    @State private var newAddress = ""
    // Compatibility notice before each Start (never Stop); hidden only after Start with the toggle on.
    @AppStorage(BridgeView.noticeHiddenKey) private var noticeHidden = false
    @State private var showCompatibility = false
    @State private var dontShowAgain = false
    @State private var chooserSelection: KeepRunningOption?
    static let noticeHiddenKey = "bridge.compatibilityNoticeHidden"
    private static let compatibilityURL = URL(string: "https://github.com/Tehcnological/sentry-bridge/blob/master/docs/Compatibility.md#iphone-and-ipad")!
    /// Other UI tests start the bridge directly; the notice test opts in with --compatibility-notice.
    private var noticeSkippedForTests: Bool {
        #if DEBUG
        let arguments = ProcessInfo.processInfo.arguments
        return arguments.contains("--ui-testing") && !arguments.contains("--compatibility-notice")
        #else
        return false
        #endif
    }
    private func startPressed() {
        if model.busy { model.stop(); return }
        if noticeHidden || noticeSkippedForTests { model.start(); return }
        dontShowAgain = false; showCompatibility = true
    }
    var body: some View {
        NavigationStack {
            GeometryReader { geometry in
                let wide = twoColumns(geometry.size)
                Group {
                    if wide {
                        HStack(spacing: 0) {
                            styledForm { statusSections }
                                .frame(width: min(380, max(320, geometry.size.width * 0.36)))
                            styledForm { setupSections }
                        }
                    } else {
                        styledForm { statusSections; setupSections }
                    }
                }
                #if DEBUG
                .overlay(alignment: .topLeading) {
                    // UI tests read the layout decision and the size it was made from.
                    if ProcessInfo.processInfo.arguments.contains("--ui-testing") {
                        Color.clear.frame(width: 1, height: 1).accessibilityElement()
                            .accessibilityIdentifier("bridge.layout")
                            .accessibilityValue((wide ? "two " : "one ") + String(Int(geometry.size.width)) + "x" + String(Int(geometry.size.height)))
                    }
                }
                #endif
                // Switching layouts rebuilds the setup column; return focus to the field being
                // edited (the keyboard then scrolls it into view).
                .onChange(of: wide) { _, _ in
                    let editing = focusedField
                    DispatchQueue.main.async { focusedField = editing }
                }
            }
            .background(background.ignoresSafeArea())
            .navigationTitle("Sentry Bridge")
            .navigationBarTitleDisplayMode(typeSize.isAccessibilitySize ? .inline : .automatic)
            .tint(controlTint)
            .sheet(isPresented: $showCompatibility) { compatibilitySheet }
            .sheet(isPresented: $model.chooserVisible) { chooserSheet }
            .sheet(isPresented: $model.discoveryVisible, onDismiss: { model.exitDiscovery() }) {
                NavigationStack {
                    List {
                      Section {
                        if model.findingEFBs { HStack { ProgressView(); Text("Listening for EFBs") } }
                        if let message = model.discoveryMessage { Text(message) }
                        ForEach(model.discoveredEFBs) { entry in
                            (typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 12)) : AnyLayout(HStackLayout())) {
                                VStack(alignment: .leading) {
                                    Text(entry.app.isEmpty ? "?" : entry.app)
                                    Text("\(entry.address):\(entry.port)").font(.caption)
                                }
                                if !typeSize.isAccessibilitySize { Spacer() }
                                let added = (model.settings.addresses ?? []).contains(entry.address)
                                Button(added ? "Added" : "Add") { model.useEFB(entry) }.foregroundStyle(linkInk).disabled(model.busy || added)
                                    .buttonStyle(.borderless)
                                    .accessibilityLabel("\(added ? "Added" : "Add") \(entry.app.isEmpty ? "EFB" : entry.app) at \(entry.address)")
                                    .accessibilityIdentifier("bridge.useEFB")
                            }
                        }
                        Text("Lists EFBs and other devices on the Sentry's WiFi. If yours is missing, enter the address from the EFB device's WiFi settings.").font(.caption).foregroundStyle(secondary)
                        if model.busy { Text("Stop Bridge to add an address.").font(.caption) }
                      }.listRowBackground(surface)
                    }
                    .foregroundStyle(ink)
                    .scrollContentBackground(colorScheme == .dark ? .hidden : .visible)
                    .background(background.ignoresSafeArea())
                    .navigationTitle("Find EFB")
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Exit") { model.exitDiscovery() }.foregroundStyle(linkInk) } }
                    .tint(controlTint)
                }
            }
        }
    }
    private func metric(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading) { Text(value).font(.title2.monospacedDigit().bold()).lineLimit(1).minimumScaleFactor(0.6); Text(label).font(.caption).foregroundStyle(secondary) }
            .frame(maxWidth: .infinity, alignment: .leading).accessibilityElement(children: .ignore)
            .accessibilityLabel(label).accessibilityValue(value)
    }
    /// Two columns in landscape at regular width; text larger than xLarge keeps one column so the
    /// 320-380 pt status column never truncates its rows.
    private func twoColumns(_ size: CGSize) -> Bool {
        typeSize <= .xLarge && size.width >= 768 && size.width > size.height
    }
    @ViewBuilder private var statusSections: some View {
        Section {
            HStack(alignment: .top, spacing: 16) {
                if !typeSize.isAccessibilitySize {
                    Image(systemName: "antenna.radiowaves.left.and.right")
                        .font(.largeTitle).foregroundStyle(accent).accessibilityHidden(true)
                }
                VStack(alignment: .leading, spacing: 6) {
                    Text(model.state).font(.title3.bold()).accessibilityIdentifier("bridge.status")
                    Text(model.modeLabel).accessibilityIdentifier("bridge.mode")
                        .font(.subheadline).foregroundStyle(secondary)
                }
            }.padding(.vertical, 8)
            Button { startPressed() } label: {
                Label(model.busy ? "Stop Bridge" : "Start Bridge", systemImage: model.busy ? "stop.fill" : "play.fill")
                    .font(.headline).foregroundStyle(.white).frame(maxWidth: .infinity).padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent).tint(model.busy ? .red : accent)
            .disabled(model.state == "Stopping").accessibilityIdentifier("bridge.startStop")
            if let message = model.message { Label(message, systemImage: "exclamationmark.triangle").font(.callout) }
            #if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--ui-test-location") {
                Text(model.keepAliveTestStatus).font(.caption2).accessibilityIdentifier("debug.keepAlive")
                Button("Grant test Always location") { model.setTestLocationAllowed(true) }.accessibilityIdentifier("debug.allowLocation")
                Button("Revoke test location") { model.setTestLocationAllowed(false) }.accessibilityIdentifier("debug.denyLocation")
            }
            if !model.intentOutcomes.isEmpty {
                Text(model.intentOutcomes.joined(separator: " | ")).font(.caption2).accessibilityIdentifier("debug.intentOutcomes")
            }
            #endif
        }.listRowBackground(surface)
        Section("Live status") {
            statusRow("Receiver", !model.busy ? "Bridge stopped" : model.snapshot.age < 0 ? "No data yet" : String(format: "%.1f s since data", model.snapshot.age))
            statusRow("GPS", model.busy && model.snapshot.gps ? "Receiver fix reported" : "No fresh receiver fix")
                .accessibilityElement(children: .combine).accessibilityIdentifier("bridge.gps")
                .accessibilityLabel("GPS").accessibilityValue(model.busy && model.snapshot.gps ? "Receiver fix reported" : "No fresh receiver fix")
            (typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 12)) : AnyLayout(HStackLayout())) {
                metric("Input", "\(model.snapshot.received)")
                metric("Sent", "\(model.snapshot.forwarded)")
                metric("Traffic", "\(model.snapshot.traffic)")
            }
            // Read from the receiver's statistics stream while forwarding, Compatibility Mode included.
            if model.busy && !model.demo && model.settings.contactsReceiver {
                let readings = model.snapshot.readings ?? ReceiverReadings()
                let table = ReceiverReadings.table
                // Three per row, in config/sensors.json order.
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(stride(from: 0, to: table.count, by: 3)), id: \.self) { start in
                        (typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 12)) : AnyLayout(HStackLayout())) {
                            ForEach(table[start..<min(start + 3, table.count)], id: \.name) { metric($0.label, readings.text($0)) }
                        }
                    }
                }.accessibilityIdentifier("bridge.readings")
                if let alert = readings.coWarning {
                    Label(alert, systemImage: "exclamationmark.triangle.fill").foregroundStyle(warning)
                        .accessibilityIdentifier("bridge.coWarning")
                }
            }
            // GPS cross-reference: the phone's position compared with the Sentry's, shown here only.
            if model.busy && model.gpsRunning {
                statusRow("GPS cross-reference", model.gpsStatus ?? "Starting")
                    .accessibilityElement(children: .combine).accessibilityIdentifier("bridge.gpsCheck")
            }
            if model.busy, let alert = model.gpsWarning {
                Label(alert, systemImage: "location.slash").foregroundStyle(warning)
                    .accessibilityIdentifier("bridge.gpsWarning")
            }
            if model.needsAlwaysLocation && !showSettings { alwaysLocationNote(context: "status") }
            if model.snapshot.mode == 2 { Label(model.settings.restoreCompatibility ?? true ? "Encrypted receiver stream. Compatibility Mode is requested automatically." : "Encrypted receiver stream. Turn on Restore Compatibility Mode in Settings.", systemImage: "lock.trianglebadge.exclamationmark") }
            if let request = model.snapshot.compatibilityRequest { Text(request).font(.caption).accessibilityIdentifier("bridge.compatibilityRequest") }
            // Rebind results stay visible here; core log messages can replace the status detail.
            if let rebind = model.snapshot.inputRebind { Text(rebind).font(.caption).accessibilityIdentifier("bridge.inputRebind") }
            if let follow = model.snapshot.followMessage { Text(follow).font(.caption).accessibilityIdentifier("bridge.followEFB") }
            if model.busy, let candidate = model.snapshot.pendingFollow {
                VStack(alignment: .leading, spacing: 8) {
                    Text("EFB at \(candidate.from) stopped answering. Switch to \(candidate.to)?")
                        .font(.callout)
                    HStack(spacing: 12) {
                        Button("Switch to \(candidate.to)") { model.confirmPendingFollow() }
                            .buttonStyle(.borderedProminent).tint(accent)
                            .accessibilityIdentifier("bridge.confirmFollow")
                        Button("Keep \(candidate.from)") { model.dismissPendingFollow() }
                            .buttonStyle(.bordered).foregroundStyle(linkInk)
                            .accessibilityIdentifier("bridge.dismissFollow")
                    }
                }
                .accessibilityIdentifier("bridge.pendingFollow")
            }
            if model.snapshot.sendErrors > 0 { Text("Output errors: \(model.snapshot.sendErrors). Check permission, WiFi and routing.").foregroundStyle(warning) }
            if model.busy, !model.snapshot.unreachable.isEmpty {
                let names = model.snapshot.unreachable.map { BridgeSettings.isLoopback($0) ? "This device" : $0 }
                Text("Not reaching \(ListFormatter.localizedString(byJoining: names)). Check that \(names.count == 1 ? "it is" : "each is") on and on the Sentry's WiFi.")
                    .foregroundStyle(warning).accessibilityIdentifier("bridge.unreachable")
            }
        }.listRowBackground(surface)
    }
    /// A listed EFB's state while forwarding: not reachable when sends to it fail, else answering, not answering
    /// or not seen yet while the addresses are checked; nothing when they are not.
    private func efbState(_ address: String) -> String? {
        if model.snapshot.unreachable.contains(address) { return "not reachable" }
        return model.snapshot.checksEFBs ? model.snapshot.efbStates[address] ?? "not seen yet" : nil
    }
    /// Shown while GPS cross-reference is chosen and location is not set to Always. Undecided access is asked for
    /// here; While Using and off can only be changed in Settings.
    @ViewBuilder private func alwaysLocationNote(context: String) -> some View {
        let need = model.locationNeed ?? .off
        Label(need.note, systemImage: "location.slash").foregroundStyle(warning)
            .accessibilityIdentifier("bridge.alwaysLocation." + context)
        if need == .ask {
            Button("Allow Location") { model.requestLocation() }
                .foregroundStyle(linkInk).accessibilityIdentifier("bridge.allowLocation." + context)
        } else {
            Button("Open Settings") {
                if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
            }.foregroundStyle(linkInk).accessibilityIdentifier("bridge.openLocationSettings." + context)
        }
    }
    @ViewBuilder private var setupSections: some View {
        Section("EFB setup") {
            Toggle("This device", isOn: Binding(get: { model.settings.thisDevice != false }, set: { model.settings.setThisDevice($0) }))
                .disabled(model.busy).accessibilityIdentifier("bridge.thisDevice")
            ForEach(model.settings.addresses ?? [], id: \.self) { address in
                (typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8)) : AnyLayout(HStackLayout())) {
                    VStack(alignment: .leading) {
                        Text(address)
                        // States only while forwarding; never in notifications or warnings.
                        if model.busy, let state = efbState(address) { Text(state).font(.caption).foregroundStyle(secondary) }
                    }.accessibilityElement(children: .combine).accessibilityIdentifier("bridge.efb")
                    if !typeSize.isAccessibilitySize { Spacer() }
                    Button("Remove") { model.removeEFB(address) }.foregroundStyle(linkInk).disabled(model.busy)
                        .buttonStyle(.borderless)
                        .accessibilityLabel("Remove \(address)").accessibilityIdentifier("bridge.removeEFB")
                }
            }
            if (model.settings.addresses ?? []).count < BridgeSettings.maxAddresses {
                (typeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8)) : AnyLayout(HStackLayout())) {
                    TextField("EFB IPv4 address", text: $newAddress)
                        .keyboardType(.numbersAndPunctuation).textInputAutocapitalization(.never)
                        .autocorrectionDisabled().disabled(model.busy)
                        .accessibilityLabel("EFB IPv4 address")
                        .focused($focusedField, equals: "EFB IPv4 address")
                        .submitLabel(.done)
                        .onSubmit(addTyped)
                        .onChange(of: newAddress) { _, _ in model.addressError = nil }
                    Button("Add", action: addTyped).foregroundStyle(linkInk).disabled(model.busy)
                        .buttonStyle(.borderless).accessibilityIdentifier("bridge.addEFB")
                }
                // The separator starts at a row's first Text, which here is Add: start it with the field.
                .alignmentGuide(.listRowSeparatorLeading) { _ in 0 }
            } else {
                Text("Up to \(BridgeSettings.maxAddresses) EFB addresses.").font(.caption).foregroundStyle(secondary)
            }
            if let error = model.addressError {
                Text(error).font(.caption).foregroundStyle(warning).accessibilityIdentifier("bridge.addressError")
            }
            Button("Find EFB") { model.findEFBs() }.foregroundStyle(linkInk)
                .accessibilityIdentifier("bridge.findEFB")
            DisclosureGroup("Setup instructions") {
            Text("1. Join the Sentry's WiFi.\n2. Turn off Power Savings in the Sentry's web settings.\n3. In the EFB, choose a Stratux or GDL90 device on UDP port 4000.").font(.callout)
            Text("This device: close other EFBs here; only one receives the data. Other devices: add each EFB's address, or use Find EFB.").font(.callout)
            }
        }.listRowBackground(surface)
        Section {
          DisclosureGroup("Settings", isExpanded: $showSettings) {
            Text("Routing").font(.headline)
            field("Sentry IPv4", $model.settings.source)
            field("Input UDP port", $model.settings.inputPort)
            field("Output UDP port", $model.settings.outputPort)
            field("EFB discovery UDP port", Binding(get: { model.settings.discoveryPort ?? "63093" }, set: { model.settings.discoveryPort = $0 }))
            Text("Changes apply at the next Start. Every EFB, This device included, receives on the output port.")
                .font(.caption).foregroundStyle(secondary)
            #if DEBUG
            // UI tests only: points the route at a local test feed.
            if ProcessInfo.processInfo.arguments.contains(where: { $0.hasPrefix("--ui-") }) {
            Button("Use synthetic replay route") { model.syntheticSettings() }.foregroundStyle(linkInk).disabled(model.busy)
            }
            #endif
            Toggle("Restore Compatibility Mode", isOn: Binding(get: { model.settings.restoreCompatibility ?? true }, set: { model.settings.restoreCompatibility = $0 }))
                .disabled(model.busy).accessibilityIdentifier("bridge.restoreCompatibility")
            Text("Switches the Sentry back to Compatibility Mode when it starts up in ForeFlight-only mode.").font(.caption).foregroundStyle(secondary)
            Toggle("Save flight logs", isOn: Binding(get: { model.settings.flightLog ?? false }, set: { model.settings.flightLog = $0 }))
                .disabled(model.busy).accessibilityIdentifier("bridge.flightLog")
            Text("After each Stop, a GPX and a KML of this aircraft's track and traffic within 10 NM, under Flight logs in Diagnostics.")
                .font(.caption).foregroundStyle(secondary)
            #if !LITE
            Toggle("Traffic callouts", isOn: Binding(get: { model.settings.trafficCallouts ?? false }, set: { model.settings.trafficCallouts = $0 }))
                .disabled(model.busy).accessibilityIdentifier("bridge.trafficCallouts")
            Text("Spoken when traffic comes within 2 NM and 1000 ft.").font(.caption).foregroundStyle(secondary)
            #endif
            Text("Background running").font(.headline)
            ForEach(KeepRunningChoice.options(for: model.flavor)) { option in
                let current = option.method == model.choice.method && option.gpsCheck == model.choice.gpsCheck
                Button { model.choose(option) } label: {
                    HStack(spacing: 12) {
                        Image(systemName: current ? "checkmark.circle.fill" : "circle").foregroundStyle(controlTint).accessibilityHidden(true)
                        Text(option.title).foregroundStyle(ink)
                    }
                }
                .disabled(model.busy)
                .accessibilityAddTraits(current ? .isSelected : [])
                .accessibilityIdentifier("bridge.keepRunning." + option.id)
            }
            if model.choice.method == .bridgeSession {
                Picker("Session length", selection: $model.settings.sessionMinutes) {
                    ForEach(BridgeSettings.sessionLengths, id: \.self) { Text("\($0) minutes").tag($0) }
                }.pickerStyle(.menu).disabled(model.busy).accessibilityIdentifier("bridge.sessionLength")
            }
            Text(keepRunningCaption).font(.caption).foregroundStyle(secondary)
            if let note = model.keepRunningNote { Text(note).font(.caption).foregroundStyle(warning) }
            if model.needsAlwaysLocation { alwaysLocationNote(context: "settings") }
            Toggle("Keep screen awake while visible", isOn: $model.settings.keepAwake).disabled(model.busy)
            NavigationLink("Licenses") { LicensesView() }.foregroundStyle(linkInk).accessibilityIdentifier("bridge.licenses")
            Link("Compatibility and limitations", destination: Self.compatibilityURL).foregroundStyle(linkInk)
                .accessibilityIdentifier("bridge.compatibilityLink")
          }
        }.listRowBackground(surface)
        Section {
            DisclosureGroup("Diagnostics", isExpanded: $showDiagnostics) {
                if showDiagnostics {
                    Button("Demo with sample data") { model.startDemo() }.foregroundStyle(linkInk).disabled(model.busy)
                        .accessibilityIdentifier("bridge.demo")
                    Text("Plays recorded traffic in this app. Nothing is sent to the EFB.")
                        .font(.caption).foregroundStyle(secondary)
                    statusRow("Heartbeat frames", "\(model.snapshot.heartbeat)")
                    statusRow("CRC failures", "\(model.snapshot.crcBad)")
                    statusRow("1090 parity failures", "\(model.snapshot.parityBad)")
                    statusRow("Longest reception gap", String(format: "%.1f s", model.snapshot.maxGap))
                    Text(model.snapshot.detail).font(.caption).textSelection(.enabled)
                    statusRow("Weather frames", "\(model.snapshot.weather)")
                    statusRow("1090ES farthest", farthest(model.snapshot.range[0]))
                    statusRow("UAT farthest", farthest(model.snapshot.range[1]))
                    if model.snapshot.range.joined().contains(where: { $0 > 0 }) {
                        RangePlot(range: model.snapshot.range, ring: secondary, adsb: linkInk, uat: warning)
                            .frame(maxWidth: 360).aspectRatio(1, contentMode: .fit).frame(maxWidth: .infinity)
                            .accessibilityElement().accessibilityLabel("Range plot")
                            .accessibilityValue("1090ES \(farthest(model.snapshot.range[0])), UAT \(farthest(model.snapshot.range[1]))")
                        Text("Farthest aircraft heard directly in each 10° bearing since Start. 1090ES blue, UAT amber.")
                            .font(.caption).foregroundStyle(secondary)
                    }
                    let history = model.snapshot.sensorHistory
                    let charted = ReceiverReadings.table.filter { SensorHistory.names.contains($0.name) && history.series($0.name).contains { $0 != nil } }
                    if !charted.isEmpty {
                        ForEach(charted, id: \.name) { HistoryChart(sensor: $0, history: history, ink: linkInk, secondary: secondary).equatable() }
                        Text("One point a minute: minutes after Start. CO is the highest reading in each minute.")
                            .font(.caption).foregroundStyle(secondary)
                    }
                    if model.localNetworkDenied { Text("Local Network access is denied.").font(.caption).foregroundStyle(warning) }
                    ShareLink(item: model.diagnosticReport) { Label("Share session diagnostics", systemImage: "square.and.arrow.up") }.foregroundStyle(linkInk)
                    Text("Events and counts from this session. No positions.").font(.caption).foregroundStyle(secondary)
                    if !model.flightLogs.isEmpty {
                        Text("Flight logs").font(.headline)
                        ForEach(model.flightLogs, id: \.self) { url in
                            HStack {
                                ShareLink(item: url) { Label(url.lastPathComponent, systemImage: "square.and.arrow.up") }.foregroundStyle(linkInk)
                                Spacer()
                                Button { model.deleteFlightLog(url) } label: { Image(systemName: "trash") }
                                    .buttonStyle(.borderless).foregroundStyle(warning).disabled(model.busy)
                                    .accessibilityLabel("Delete \(url.lastPathComponent)")
                            }
                        }
                        Text("Your position and nearby traffic. Altitudes are pressure altitude.").font(.caption).foregroundStyle(secondary)
                    }
                }
            }
            if showDiagnostics { Text("App \(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "unknown") • core \(String(cString: sbVersion()))").font(.caption) }
        }.listRowBackground(surface)
    }
    private var compatibilitySheet: some View {
        NavigationStack {
            Form {
                Text("Check what Sentry Bridge provides on this platform before relying on it in flight.")
                Text("Supplemental awareness only. Not for primary navigation or collision avoidance.").font(.callout)
                Link("Read compatibility and limitations", destination: Self.compatibilityURL).foregroundStyle(linkInk)
                    .accessibilityIdentifier("compatibility.link")
                Text("This link is also at the bottom of Settings.").font(.callout).foregroundStyle(secondary)
                Toggle("Don't show again", isOn: $dontShowAgain).accessibilityIdentifier("compatibility.dontShowAgain")
            }
            .foregroundStyle(ink)
            .scrollContentBackground(colorScheme == .dark ? .hidden : .visible)
            .background(background.ignoresSafeArea())
            .navigationTitle("Compatibility and limitations")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { showCompatibility = false }.accessibilityIdentifier("compatibility.cancel")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Start") {
                        // Saved only when Start is pressed with the toggle on; Cancel never saves.
                        if dontShowAgain { noticeHidden = true }
                        showCompatibility = false
                        model.start()
                    }.accessibilityIdentifier("compatibility.start")
                }
            }
        }
        .tint(controlTint)
        .accessibilityIdentifier("compatibility.sheet")
    }
    /// The current option's description from the chooser.
    private var keepRunningCaption: String {
        KeepRunningChoice.options(for: model.flavor).first { $0.method == model.choice.method && $0.gpsCheck == model.choice.gpsCheck }?.detail ?? ""
    }
    /// First run, an update that adds this setting, or an unreadable saved answer.
    private var chooserSheet: some View {
        let selected = chooserSelection ?? KeepRunningChoice.preselected(model.keepRunning, flavor: model.flavor, legacySession: model.settings.experiment)
        return NavigationStack {
            Form {
                Section {
                    Text("The bridge has to keep running while you use your EFB or the screen is locked. Choose how.")
                    ForEach(KeepRunningChoice.options(for: model.flavor)) { option in
                        Button { chooserSelection = option } label: {
                            HStack(alignment: .top, spacing: 12) {
                                Image(systemName: option == selected ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(controlTint).accessibilityHidden(true)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(option.title + (option.recommended ? " (recommended)" : "")).font(.headline).foregroundStyle(ink)
                                    Text(option.detail).font(.callout).foregroundStyle(secondary)
                                }
                            }
                        }
                        .accessibilityElement(children: .combine)
                        .accessibilityAddTraits(option == selected ? .isSelected : [])
                        .accessibilityIdentifier("chooser.option." + option.id)
                    }
                }.listRowBackground(surface)
                Section("Notifications") {
                    Text(KeepRunningChoice.notificationsDetail).font(.callout)
                }.listRowBackground(surface)
            }
            .foregroundStyle(ink)
            .scrollContentBackground(colorScheme == .dark ? .hidden : .visible)
            .background(background.ignoresSafeArea())
            .navigationTitle("Background running")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if model.keepRunning != nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { model.chooserVisible = false }.accessibilityIdentifier("chooser.cancel")
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Continue") { model.choose(selected) }.accessibilityIdentifier("chooser.continue")
                }
            }
        }
        .tint(controlTint)
        // Without a saved answer the sheet stays until one is chosen.
        .interactiveDismissDisabled(model.keepRunning == nil)
        .accessibilityIdentifier("chooser.sheet")
    }
    private func styledForm<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        Form { content() }
            .scrollDismissesKeyboard(.interactively)
            .foregroundStyle(ink)
            .scrollContentBackground(colorScheme == .dark ? .hidden : .visible)
    }
    /// The EFB field's Add and Return: the field clears once the address is listed.
    private func addTyped() {
        if model.addEFB(newAddress) { newAddress = "" }
    }
    private func farthest(_ band: [Double]) -> String {
        let nm = band.max() ?? 0
        return nm > 0 ? "\(Int(nm.rounded())) NM" : "-"
    }
    @ViewBuilder private func statusRow(_ label: String, _ value: String) -> some View {
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading) { Text(label).foregroundStyle(secondary); Text(value) }
                .accessibilityElement(children: .combine)
        } else { LabeledContent(label, value: value) }
    }
    private func field(_ label: String, _ value: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 4) {
          // Pair the visible caption with its field so VoiceOver presents one labelled control.
          Text(label).font(.caption).foregroundStyle(secondary)
            .accessibilityLabeledPair(role: .label, id: label, in: fieldLabels)
          TextField(label, text: Binding(get: { value.wrappedValue }, set: { updated in
            guard updated != value.wrappedValue else { return }
            value.wrappedValue = updated
        })).keyboardType(.numbersAndPunctuation).textInputAutocapitalization(.never)
            .autocorrectionDisabled().disabled(model.busy)
            .accessibilityLabel(label)
            .accessibilityLabeledPair(role: .content, id: label, in: fieldLabels)
            .focused($focusedField, equals: label)
            .submitLabel(.done)
            .onSubmit { focusedField = nil }
        }
    }
}

/// One receiver sensor since Start, as the web GUI draws it (web/app.js renderHistory): a gap breaks the line.
/// Equatable, so a snapshot tick that brings no new reading does not redraw up to 600 marks.
private struct HistoryChart: View, Equatable {
    let sensor: Sensor, history: SensorHistory
    let ink: Color, secondary: Color
    static func == (a: Self, b: Self) -> Bool {
        a.sensor.name == b.sensor.name && a.history == b.history && a.ink == b.ink && a.secondary == b.secondary
    }
    var body: some View {
        let values = history.series(sensor.name), known = values.compactMap { $0 }
        let segments = Self.segments(values)
        let lone = Set(values.indices.filter { values[$0] != nil && (values[safe: $0 - 1] ?? nil) == nil && (values[safe: $0 + 1] ?? nil) == nil })
        let text = { (v: Double) in String(format: "%.\(sensor.digits)f", v) + sensor.unit }
        let last = history.first + values.count - 1
        VStack(alignment: .leading, spacing: 4) {
            HStack { Text(sensor.label).foregroundStyle(secondary); Spacer(); Text(text(known.last ?? 0)).bold() }.font(.footnote)
            Chart {
                ForEach(values.indices.filter { values[$0] != nil }, id: \.self) { i in
                    LineMark(x: .value("Minute", history.first + i), y: .value(sensor.label, values[i]!), series: .value("Segment", segments[i]))
                        .foregroundStyle(ink)
                    if lone.contains(i) {
                        PointMark(x: .value("Minute", history.first + i), y: .value(sensor.label, values[i]!)).foregroundStyle(ink).symbolSize(20)
                    }
                }
            }
            .chartXScale(domain: history.first...Swift.max(last, history.first + 1))
            .chartYScale(domain: .automatic(includesZero: false))
            .frame(height: 90)
            .accessibilityElement().accessibilityLabel(sensor.label)
            .accessibilityValue("from \(text(known.first ?? 0)) to \(text(known.last ?? 0)), lowest \(text(known.min() ?? 0)), highest \(text(known.max() ?? 0)), minutes \(history.first) to \(last) after Start")
        }
    }
}

private extension HistoryChart {
    /// Each run of minutes with readings is its own series, so a gap breaks the line.
    static func segments(_ values: [Double?]) -> [Int] {
        var gaps = 0
        return values.map { value in
            if value == nil { gaps += 1 }
            return gaps
        }
    }
}

private extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}

/// Range plot, north up: one outline per band, each 10-degree sector drawn as an arc at its farthest range.
/// Same scale and shape as the web GUI's (web/app.js renderRange).
private struct RangePlot: View {
    let range: [[Double]]
    let ring: Color, adsb: Color, uat: Color
    var body: some View {
        Canvas { context, size in
            let maxNM = range.joined().max() ?? 0
            guard maxNM > 0 else { return }
            let step = [5.0, 10, 25, 50, 100].first { maxNM / $0 <= 4 } ?? 100 * (maxNM / 400).rounded(.up)
            let outer = step * (maxNM / step).rounded(.up)
            let center = CGPoint(x: size.width / 2, y: size.height / 2), radius = min(size.width, size.height) / 2 - 14
            func point(_ deg: Double, _ nm: Double) -> CGPoint {
                let a = deg * .pi / 180, r = radius * nm / outer
                return CGPoint(x: center.x + r * sin(a), y: center.y - r * cos(a))
            }
            var nm = step
            while nm <= outer {
                let r = radius * nm / outer
                context.stroke(Path(ellipseIn: CGRect(x: center.x - r, y: center.y - r, width: 2 * r, height: 2 * r)), with: .color(ring.opacity(0.4)))
                context.draw(Text("\(Int(nm)) NM").font(.caption2).foregroundStyle(ring), at: CGPoint(x: center.x + 2, y: center.y - r - 2), anchor: .bottomLeading)
                nm += step
            }
            for (label, deg) in [("N", 0.0), ("E", 90), ("S", 180), ("W", 270)] {
                context.draw(Text(label).font(.caption2).foregroundStyle(ring), at: point(deg, outer * (radius + 8) / radius))
            }
            for (band, color) in [(range[0], adsb), (range[1], uat)] where band.contains(where: { $0 > 0 }) {
                var path = Path()
                for (i, nm) in band.enumerated() {
                    for deg in [Double(i) * 10, Double(i) * 10 + 5, Double(i) * 10 + 10] {
                        if path.isEmpty { path.move(to: point(deg, nm)) } else { path.addLine(to: point(deg, nm)) }
                    }
                }
                path.closeSubpath()
                context.fill(path, with: .color(color.opacity(0.22)))
                context.stroke(path, with: .color(color), lineWidth: 1.5)
            }
        }
    }
}
