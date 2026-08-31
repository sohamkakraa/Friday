import AppKit
import Combine
import FridayAutomation
import FridayCore
import FridayPersistence
import FridayRealtime
import FridayVoice
import SwiftUI

let fridayApplication = NSApplication.shared
let fridayDelegate = FridayAppDelegate()
fridayApplication.delegate = fridayDelegate
fridayApplication.setActivationPolicy(.accessory)
fridayApplication.run()
withExtendedLifetime(fridayDelegate) {}

@MainActor
final class FridayAppDelegate: NSObject, NSApplicationDelegate {
    private var coordinator: AppCoordinator?

    func applicationDidFinishLaunching(_ notification: Notification) {
        coordinator = AppCoordinator()
        coordinator?.start()
    }

    func applicationWillTerminate(_ notification: Notification) {
        coordinator?.shutdown()
    }
}

@MainActor
final class AppCoordinator {
    private let stateStore = AppStateStore()
    private let permissions = MacPermissionCenter()
    private let capsuleModel = CapsuleViewModel()
    private var runtime: NativeRuntime?
    private var runtimeStartTask: Task<Void, Never>?
    private lazy var capsule = CapsulePanelController(
        model: capsuleModel,
        onStop: { [weak self] in self?.requestStop() },
        onApprove: { [weak self] approved in self?.resolveApproval(approved) }
    )
    private lazy var settings = SettingsWindowController(
        model: capsuleModel,
        onRefreshPermissions: { [weak self] in self?.refreshPermissions() },
        onRequestPermission: { [weak self] kind in self?.requestPermission(kind) },
        onSaveAPIKey: { [weak self] key in self?.saveAPIKey(key) },
        onRefreshReviewData: { [weak self] in self?.refreshReviewData() },
        onDeleteHistory: { [weak self] days in self?.deleteHistory(olderThanDays: days) }
    )
    private var stateObservation: Task<Void, Never>?
    private var permissionRefresh: Task<Void, Never>?

    func start() {
        installApplicationMenu()
        observeState()
        capsule.show()
        refreshPermissions()
    }

    func shutdown() {
        stateObservation?.cancel()
        permissionRefresh?.cancel()
        runtimeStartTask?.cancel()
        Task {
            await runtime?.shutdown()
            await stateStore.send(.stopping)
        }
    }

    private func observeState() {
        stateObservation = Task { [weak self] in
            guard let self else { return }
            let updates = await stateStore.updates()
            for await snapshot in updates {
                guard !Task.isCancelled else { return }
                await MainActor.run {
                    self.capsuleModel.snapshot = snapshot
                    self.capsule.render(snapshot)
                    self.settings.render(snapshot)
                }
            }
        }
    }

    private func refreshPermissions() {
        permissionRefresh?.cancel()
        permissionRefresh = Task { [weak self] in
            guard let self else { return }
            let values = await permissions.snapshot()
            for value in values {
                await stateStore.send(.permissionUpdated(value))
            }
            let current = await stateStore.current()
            if current.onboardingComplete {
                await stateStore.send(.onboardingCompleted)
                await MainActor.run { self.startRuntimeIfNeeded() }
            } else {
                await MainActor.run { self.settings.show(tab: .permissions) }
            }
        }
    }

    private func requestPermission(_ kind: PermissionKind) {
        Task { [weak self] in
            guard let self else { return }
            let result = await permissions.request(kind)
            await stateStore.send(.permissionUpdated(result))
            await MainActor.run { self.refreshPermissions() }
        }
    }

    private func requestStop() {
        Task { [weak self] in
            guard let self else { return }
            if let runtime {
                await runtime.stop()
            } else {
                await stateStore.send(.stopping)
                await stateStore.send(.stopped)
            }
        }
    }

    private func resolveApproval(_ approved: Bool) {
        Task { [weak self] in
            guard
                let self,
                let prompt = await stateStore.current().approval
            else { return }
            if let runtime {
                await runtime.resolveApproval(prompt.authorizationID, approved: approved)
            } else if approved {
                await stateStore.send(.approvalResolved(prompt.authorizationID))
            } else {
                await stateStore.send(.blocked("Action denied. Nothing changed."))
            }
        }
    }

    private func startRuntimeIfNeeded() {
        guard runtime == nil, runtimeStartTask == nil else { return }
        let environmentKey = ProcessInfo.processInfo.environment["OPENAI_API_KEY"] ?? ""
        let keychainKey = (try? KeychainSecretStore().string(for: "openai-api-key")) ?? ""
        let key = environmentKey.isEmpty ? keychainKey : environmentKey
        guard !key.isEmpty else {
            Task {
                await stateStore.send(
                    .blocked("Add an OpenAI API key in Friday → Settings before starting voice.")
                )
            }
            settings.show(tab: .general)
            return
        }
        do {
            let value = try NativeRuntime(state: stateStore, apiKey: key)
            runtime = value
            runtimeStartTask = Task { [weak self] in
                await value.start()
                await MainActor.run { self?.runtimeStartTask = nil }
            }
        } catch {
            Task { await stateStore.send(.blocked(error.localizedDescription)) }
        }
    }

    private func saveAPIKey(_ key: String) {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        do {
            try KeychainSecretStore().set(trimmed, for: "openai-api-key")
            startRuntimeIfNeeded()
        } catch {
            Task { await stateStore.send(.blocked(error.localizedDescription)) }
        }
    }

    private func refreshReviewData() {
        Task { [weak self] in
            guard let self, let runtime else { return }
            let data = await runtime.reviewData()
            await MainActor.run {
                self.capsuleModel.history = data.history
                self.capsuleModel.procedures = data.procedures
            }
        }
    }

    private func deleteHistory(olderThanDays days: Int?) {
        Task { [weak self] in
            guard let self, let runtime else { return }
            let cutoff = days.map { Calendar.current.date(byAdding: .day, value: -$0, to: Date())! }
            await runtime.deleteHistory(olderThan: cutoff)
            await MainActor.run { self.refreshReviewData() }
        }
    }

    private func installApplicationMenu() {
        let menu = NSMenu()
        let applicationItem = NSMenuItem()
        menu.addItem(applicationItem)

        let applicationMenu = NSMenu(title: "Friday")
        applicationMenu.addItem(
            withTitle: "About Friday",
            action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
            keyEquivalent: ""
        )
        applicationMenu.addItem(.separator())
        applicationMenu.addItem(item(title: "Settings…", key: ",", action: #selector(openSettings)))
        applicationMenu.addItem(item(title: "Activity…", key: "1", action: #selector(openActivity)))
        applicationMenu.addItem(item(title: "Memory…", key: "2", action: #selector(openMemory)))
        applicationMenu.addItem(item(title: "Privacy…", key: "3", action: #selector(openPrivacy)))
        applicationMenu.addItem(item(title: "Diagnostics…", key: "4", action: #selector(openDiagnostics)))
        applicationMenu.addItem(.separator())
        applicationMenu.addItem(
            withTitle: "Quit Friday",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )
        applicationItem.submenu = applicationMenu
        NSApplication.shared.mainMenu = menu
    }

    private func item(title: String, key: String, action: Selector) -> NSMenuItem {
        let value = NSMenuItem(title: title, action: action, keyEquivalent: key)
        value.target = self
        return value
    }

    @objc private func openSettings() { settings.show(tab: .general) }
    @objc private func openActivity() { settings.show(tab: .activity) }
    @objc private func openMemory() { settings.show(tab: .memory) }
    @objc private func openPrivacy() { settings.show(tab: .privacy) }
    @objc private func openDiagnostics() { settings.show(tab: .diagnostics) }
}

@MainActor
final class CapsuleViewModel: ObservableObject {
    @Published var snapshot = AppSnapshot()
    @Published var history: [HistoryEnvelope] = []
    @Published var procedures: [ProcedureRecord] = []
}

private struct CapsuleView: View {
    @ObservedObject var model: CapsuleViewModel
    let onStop: () -> Void
    let onApprove: (Bool) -> Void

    var body: some View {
        HStack(spacing: 11) {
            WaveformGlyph(level: model.snapshot.audioLevel, phase: model.snapshot.phase)
            VStack(alignment: .leading, spacing: 1) {
                Text(model.snapshot.statusLine)
                    .font(.system(size: 13, weight: .semibold))
                    .lineLimit(1)
                if let progress = model.snapshot.activeTask, progress.totalSteps > 0 {
                    Text("\(progress.completedSteps) of \(progress.totalSteps)")
                        .font(.system(size: 10, weight: .medium, design: .rounded))
                        .foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 4)

            if let seconds = model.snapshot.takeoverSecondsRemaining {
                Text("\(seconds)")
                    .font(.system(size: 13, weight: .bold, design: .rounded))
                    .monospacedDigit()
            }

            if model.snapshot.approval != nil {
                Button("Deny") { onApprove(false) }
                    .buttonStyle(.borderless)
                Button("Approve") { onApprove(true) }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
            }

            if isActive(model.snapshot.phase) {
                Button("Stop", action: onStop)
                    .buttonStyle(.bordered)
                    .tint(.red)
                    .controlSize(.small)
                    .keyboardShortcut(.escape, modifiers: [])
            }
        }
        .padding(.horizontal, 13)
        .frame(width: capsuleWidth, height: 52)
        .background(.ultraThinMaterial, in: Capsule())
        .overlay(Capsule().strokeBorder(.white.opacity(0.16), lineWidth: 1))
        .foregroundStyle(.primary)
    }

    private var capsuleWidth: CGFloat {
        if model.snapshot.approval != nil { return 470 }
        if model.snapshot.takeoverSecondsRemaining != nil { return 350 }
        return 300
    }

    private func isActive(_ phase: AppPhase) -> Bool {
        switch phase {
        case .listening, .understanding, .workingBackground, .takeoverCountdown,
             .controllingForeground, .needsUser, .speaking, .stopping:
            true
        default:
            false
        }
    }
}

private struct WaveformGlyph: View {
    let level: Double
    let phase: AppPhase

    var body: some View {
        HStack(alignment: .center, spacing: 2) {
            ForEach(0..<5, id: \.self) { index in
                Capsule()
                    .fill(tint)
                    .frame(width: 3, height: height(index))
            }
        }
        .frame(width: 25, height: 26)
        .accessibilityLabel("Friday \(phase.rawValue)")
    }

    private var tint: Color {
        switch phase {
        case .blocked, .needsUser: .orange
        case .listening: .green
        case .controllingForeground, .takeoverCountdown: .blue
        case .stopping: .red
        default: .primary
        }
    }

    private func height(_ index: Int) -> CGFloat {
        let base = phase == .ready || phase == .onboarding ? 5.0 : 9.0
        let multiplier = [0.45, 0.75, 1.0, 0.7, 0.5][index]
        return base + CGFloat(max(level, 0.18) * multiplier * 15)
    }
}

@MainActor
final class CapsulePanelController {
    private let panel: NSPanel
    private let hostingView: NSHostingView<CapsuleView>

    init(
        model: CapsuleViewModel,
        onStop: @escaping () -> Void,
        onApprove: @escaping (Bool) -> Void
    ) {
        hostingView = NSHostingView(
            rootView: CapsuleView(model: model, onStop: onStop, onApprove: onApprove)
        )
        panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 300, height: 52),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.contentView = hostingView
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = false
        panel.ignoresMouseEvents = false
    }

    func show() {
        anchor(width: 300)
        panel.orderFrontRegardless()
    }

    func render(_ snapshot: AppSnapshot) {
        let width: CGFloat = snapshot.approval != nil ? 470 :
            snapshot.takeoverSecondsRemaining != nil ? 350 : 300
        panel.ignoresMouseEvents = snapshot.phase == .controllingForeground
        anchor(width: width)
    }

    func setControlLeaseActive(_ active: Bool) {
        panel.ignoresMouseEvents = active
    }

    private func anchor(width: CGFloat) {
        guard let screen = NSScreen.main else { return }
        let visible = screen.visibleFrame
        let x = visible.midX - width / 2
        let y = visible.maxY - 62
        panel.setFrame(NSRect(x: x, y: y, width: width, height: 52), display: true, animate: false)
    }
}

enum SettingsTab: String, CaseIterable, Identifiable {
    case general = "General"
    case permissions = "Permissions"
    case activity = "Activity"
    case memory = "Memory"
    case privacy = "Privacy"
    case diagnostics = "Diagnostics"
    var id: String { rawValue }
}

@MainActor
final class SettingsWindowController {
    private let model: CapsuleViewModel
    private let onRefreshPermissions: () -> Void
    private let onRequestPermission: (PermissionKind) -> Void
    private let onSaveAPIKey: (String) -> Void
    private let onRefreshReviewData: () -> Void
    private let onDeleteHistory: (Int?) -> Void
    private var window: NSWindow?
    private var selectedTab = SettingsTab.general

    init(
        model: CapsuleViewModel,
        onRefreshPermissions: @escaping () -> Void,
        onRequestPermission: @escaping (PermissionKind) -> Void,
        onSaveAPIKey: @escaping (String) -> Void,
        onRefreshReviewData: @escaping () -> Void,
        onDeleteHistory: @escaping (Int?) -> Void
    ) {
        self.model = model
        self.onRefreshPermissions = onRefreshPermissions
        self.onRequestPermission = onRequestPermission
        self.onSaveAPIKey = onSaveAPIKey
        self.onRefreshReviewData = onRefreshReviewData
        self.onDeleteHistory = onDeleteHistory
    }

    func show(tab: SettingsTab) {
        selectedTab = tab
        if window == nil {
            let content = SettingsRootView(
                model: model,
                initialTab: tab,
                onRefreshPermissions: onRefreshPermissions,
                onRequestPermission: onRequestPermission,
                onSaveAPIKey: onSaveAPIKey,
                onRefreshReviewData: onRefreshReviewData,
                onDeleteHistory: onDeleteHistory
            )
            let controller = NSHostingController(rootView: content)
            let value = NSWindow(contentViewController: controller)
            value.title = "Friday Settings"
            value.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            value.setContentSize(NSSize(width: 760, height: 520))
            value.minSize = NSSize(width: 660, height: 440)
            value.isReleasedWhenClosed = false
            window = value
        }
        window?.center()
        window?.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate(ignoringOtherApps: true)
        onRefreshReviewData()
    }

    func render(_ snapshot: AppSnapshot) {
        _ = snapshot
    }
}

private struct SettingsRootView: View {
    @ObservedObject var model: CapsuleViewModel
    @State private var selected: SettingsTab
    let onRefreshPermissions: () -> Void
    let onRequestPermission: (PermissionKind) -> Void
    let onSaveAPIKey: (String) -> Void
    let onRefreshReviewData: () -> Void
    let onDeleteHistory: (Int?) -> Void
    @State private var apiKey = ""

    init(
        model: CapsuleViewModel,
        initialTab: SettingsTab,
        onRefreshPermissions: @escaping () -> Void,
        onRequestPermission: @escaping (PermissionKind) -> Void,
        onSaveAPIKey: @escaping (String) -> Void,
        onRefreshReviewData: @escaping () -> Void,
        onDeleteHistory: @escaping (Int?) -> Void
    ) {
        self.model = model
        _selected = State(initialValue: initialTab)
        self.onRefreshPermissions = onRefreshPermissions
        self.onRequestPermission = onRequestPermission
        self.onSaveAPIKey = onSaveAPIKey
        self.onRefreshReviewData = onRefreshReviewData
        self.onDeleteHistory = onDeleteHistory
    }

    var body: some View {
        NavigationSplitView {
            List(SettingsTab.allCases, selection: $selected) { tab in
                Text(tab.rawValue).tag(tab)
            }
            .navigationSplitViewColumnWidth(min: 150, ideal: 170)
        } detail: {
            detail
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .padding(28)
        }
    }

    @ViewBuilder
    private var detail: some View {
        switch selected {
        case .general:
            PreferencePage(title: "General", subtitle: "Wake word, voice behavior, foreground takeover, and launch preferences.") {
                Toggle("Listen locally for “Friday”", isOn: .constant(true))
                Toggle("Right Option push-to-talk", isOn: .constant(true))
                Toggle("Two-second foreground countdown", isOn: .constant(true))
                SecureField("OpenAI API key", text: $apiKey)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 420)
                Button("Save API Key") {
                    onSaveAPIKey(apiKey)
                    apiKey = ""
                }
                .disabled(apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        case .permissions:
            PreferencePage(title: "Permissions", subtitle: "Friday remains in setup until every required capability passes a functional probe.") {
                ForEach(model.snapshot.permissions) { permission in
                    PermissionRow(permission: permission) {
                        onRequestPermission(permission.kind)
                    }
                }
                Button("Check again", action: onRefreshPermissions)
            }
        case .activity:
            PreferencePage(title: "Activity", subtitle: "Verified tasks, outcomes, corrections, and recovery—not raw tool calls.") {
                if model.history.isEmpty {
                    Text("No encrypted native activity yet.").foregroundStyle(.secondary)
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) {
                            ForEach(model.history, id: \.id) { item in
                                VStack(alignment: .leading, spacing: 3) {
                                    HStack {
                                        Text(item.kind.rawValue).fontWeight(.semibold)
                                        Spacer()
                                        Text(item.createdAt, style: .relative)
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Text(String(decoding: item.payload, as: UTF8.self))
                                        .font(.caption)
                                        .lineLimit(4)
                                        .textSelection(.enabled)
                                }
                                Divider()
                            }
                        }
                    }
                }
                Button("Refresh", action: onRefreshReviewData)
            }
        case .memory:
            PreferencePage(title: "Memory", subtitle: "Encrypted local history and learned procedures.") {
                if model.procedures.isEmpty {
                    Text("No learned procedures yet.").foregroundStyle(.secondary)
                } else {
                    ForEach(model.procedures, id: \.procedureID) { procedure in
                        LabeledContent {
                            Text("\(procedure.status.rawValue) · \(procedure.successes) verified")
                        } label: {
                            VStack(alignment: .leading) {
                                Text(procedure.name)
                                Text(procedure.appBundleID).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        case .privacy:
            PreferencePage(title: "Privacy", subtitle: "Review retention, screenshots, transcripts, exports, and deletion.") {
                Toggle("Store encrypted transcripts", isOn: .constant(true))
                Toggle("Store encrypted screenshots", isOn: .constant(true))
                Text("Raw microphone audio and credentials are never retained.")
                    .foregroundStyle(.secondary)
                HStack {
                    Button("Delete older than 30 days") { onDeleteHistory(30) }
                    Button("Delete all history", role: .destructive) { onDeleteHistory(nil) }
                }
            }
        case .diagnostics:
            PreferencePage(title: "Diagnostics", subtitle: "Provider, permission, control-route, and verification health.") {
                LabeledContent("Runtime", value: "Native Swift")
                LabeledContent("State", value: model.snapshot.phase.rawValue)
                LabeledContent("Onboarding", value: model.snapshot.onboardingComplete ? "Verified" : "Incomplete")
            }
        }
    }
}

private struct PreferencePage<Content: View>: View {
    let title: String
    let subtitle: String
    @ViewBuilder let content: Content

    init(title: String, subtitle: String, @ViewBuilder content: () -> Content) {
        self.title = title
        self.subtitle = subtitle
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 5) {
                Text(title).font(.system(size: 26, weight: .bold))
                Text(subtitle).foregroundStyle(.secondary)
            }
            Divider()
            content
            Spacer()
        }
    }
}

private struct PermissionRow: View {
    let permission: PermissionSnapshot
    let request: () -> Void

    var body: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 3) {
                Text(permission.kind.displayName).fontWeight(.semibold)
                Text(permission.detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Text(permission.state.rawValue)
                .font(.caption.monospaced())
                .foregroundStyle(permission.state == .verified ? .green : .orange)
            if permission.state != .verified {
                Button("Set Up", action: request)
            }
        }
        .padding(.vertical, 4)
    }
}
