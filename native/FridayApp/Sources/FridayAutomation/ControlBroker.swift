import AppKit
import ApplicationServices
import Carbon.HIToolbox
import CoreGraphics
import Foundation
import FridayCore

public enum ControlRoute: String, Codable, Sendable {
    case structured
    case accessibility
    case supervisedForeground
    case privateBackground
}

public struct RectValue: Codable, Equatable, Sendable {
    public let x: Double
    public let y: Double
    public let width: Double
    public let height: Double

    public init(_ rect: CGRect) {
        x = rect.origin.x
        y = rect.origin.y
        width = rect.width
        height = rect.height
    }

    public var cgRect: CGRect {
        CGRect(x: x, y: y, width: width, height: height)
    }
}

public struct TargetToken: Codable, Equatable, Sendable {
    public let targetID: TargetID
    public let bundleID: String
    public let pid: pid_t
    public let processIdentity: String
    public let windowID: CGWindowID
    public let windowTitle: String
    public let windowFrame: RectValue
    public let observationID: ObservationID
    public let createdAt: Date

    public init(
        targetID: TargetID = TargetID(),
        bundleID: String,
        pid: pid_t,
        processIdentity: String,
        windowID: CGWindowID,
        windowTitle: String,
        windowFrame: CGRect,
        observationID: ObservationID = ObservationID(),
        createdAt: Date = Date()
    ) {
        self.targetID = targetID
        self.bundleID = bundleID
        self.pid = pid
        self.processIdentity = processIdentity
        self.windowID = windowID
        self.windowTitle = windowTitle
        self.windowFrame = RectValue(windowFrame)
        self.observationID = observationID
        self.createdAt = createdAt
    }
}

public struct AXElementSnapshot: Codable, Equatable, Sendable {
    public let path: [Int]
    public let role: String
    public let title: String
    public let description: String
    public let value: String
    public let identifier: String
    public let enabled: Bool
    public let selected: Bool
    public let focused: Bool
    public let frame: RectValue?
    public let actions: [String]

    public init(
        path: [Int],
        role: String,
        title: String,
        description: String,
        value: String,
        identifier: String,
        enabled: Bool,
        selected: Bool,
        focused: Bool,
        frame: CGRect?,
        actions: [String]
    ) {
        self.path = path
        self.role = role
        self.title = title
        self.description = description
        self.value = value
        self.identifier = identifier
        self.enabled = enabled
        self.selected = selected
        self.focused = focused
        self.frame = frame.map(RectValue.init)
        self.actions = actions
    }
}

public struct TargetObservation: Codable, Equatable, Sendable {
    public let token: TargetToken
    public let elements: [AXElementSnapshot]
    public let capturedAt: Date

    public init(token: TargetToken, elements: [AXElementSnapshot], capturedAt: Date = Date()) {
        self.token = token
        self.elements = elements
        self.capturedAt = capturedAt
    }
}

public enum ControlBrokerError: Error, LocalizedError, Sendable {
    case applicationNotFound(String)
    case targetAmbiguous(String)
    case windowNotFound(String)
    case elementNotFound(String)
    case elementAmbiguous(String)
    case unsupported(String)
    case staleTarget
    case focusChanged
    case userActive
    case secureInput
    case dispatchFailed(String)
    case unverified(String)

    public var errorDescription: String? {
        switch self {
        case let .applicationNotFound(value): "Application not found: \(value)"
        case let .targetAmbiguous(value): "Target is ambiguous: \(value)"
        case let .windowNotFound(value): "Window not found: \(value)"
        case let .elementNotFound(value): "Element not found: \(value)"
        case let .elementAmbiguous(value): "Element is ambiguous: \(value)"
        case let .unsupported(value): "Control route is unsupported: \(value)"
        case .staleTarget: "The target changed; a fresh observation is required."
        case .focusChanged: "Foreground focus changed before input dispatch."
        case .userActive: "Physical user input was detected; Friday yielded."
        case .secureInput: "Secure Input is active; synthetic input is blocked."
        case let .dispatchFailed(value): "Input dispatch failed: \(value)"
        case let .unverified(value): "The action could not be verified: \(value)"
        }
    }
}

public actor InteractionLease {
    private var holder: RunID?

    public init() {}

    public func acquire(for runID: RunID) throws {
        guard holder == nil || holder == runID else {
            throw ControlBrokerError.userActive
        }
        holder = runID
    }

    public func release(for runID: RunID) {
        if holder == runID { holder = nil }
    }
}

public protocol PrivateBackgroundDriver: Sendable {
    func isAllowlisted(target: TargetToken, action: ActionIntent) async -> Bool
    func execute(action: ActionIntent, target: TargetToken) async throws -> ActionDispatchResult
}

public struct DisabledPrivateBackgroundDriver: PrivateBackgroundDriver {
    public init() {}
    public func isAllowlisted(target: TargetToken, action: ActionIntent) async -> Bool {
        _ = target
        _ = action
        return false
    }
    public func execute(action: ActionIntent, target: TargetToken) async throws -> ActionDispatchResult {
        _ = action
        _ = target
        throw ControlBrokerError.unsupported("Private background driver is disabled.")
    }
}

public actor ControlBroker: ActionExecutor, ActionVerifier {
    public typealias ProgressSink = @Sendable (String, Int?) async -> Void

    private let lease: InteractionLease
    private let privateDriver: any PrivateBackgroundDriver
    private let progress: ProgressSink
    private var observations: [TargetID: TargetObservation] = [:]
    private var receipts: [ActionID: (target: TargetToken, route: ControlRoute)] = [:]
    private var lastSyntheticDispatch: ContinuousClock.Instant?

    public init(
        lease: InteractionLease = InteractionLease(),
        privateDriver: any PrivateBackgroundDriver = DisabledPrivateBackgroundDriver(),
        progress: @escaping ProgressSink = { _, _ in }
    ) {
        self.lease = lease
        self.privateDriver = privateDriver
        self.progress = progress
    }

    public func availableCapabilities() -> [String] {
        [
            "open_app",
            "observe_accessibility",
            "ax_press",
            "ax_focus",
            "ax_set_value",
            "foreground_key",
            "foreground_type",
            "foreground_click",
        ]
    }

    public func observe(application query: String, windowTitle: String? = nil) throws -> TargetObservation {
        let application = try resolveApplication(query)
        let token: TargetToken
        do {
            token = try resolveWindow(application: application, title: windowTitle)
        } catch {
            throw ControlBrokerError.dispatchFailed(
                "CG window binding failed: \(error.localizedDescription)"
            )
        }
        let applicationElement = AXUIElementCreateApplication(application.processIdentifier)
        var root: AXUIElement?
        var lastAXError: Error?
        for attempt in 0..<4 {
            do {
                root = try axWindow(applicationElement, token: token)
                break
            } catch {
                lastAXError = error
                if attempt < 3 {
                    Thread.sleep(forTimeInterval: 0.08 * Double(attempt + 1))
                }
            }
        }
        guard let root else {
            throw ControlBrokerError.dispatchFailed(
                "AX window binding failed: \(lastAXError?.localizedDescription ?? "unknown")"
            )
        }
        var elements: [AXElementSnapshot] = []
        snapshot(
            element: root,
            path: [],
            depth: 0,
            maxDepth: 10,
            maxElements: 800,
            output: &elements
        )
        let observation = TargetObservation(token: token, elements: elements)
        observations[token.targetID] = observation
        return observation
    }

    public func execute(
        _ action: ActionIntent,
        context: ExecutionContext
    ) async throws -> ActionDispatchResult {
        try await context.cancellation.check()
        let appQuery = action.arguments.string("app") ?? action.targetDescription

        if action.capability == "open_app" {
            let result = try await openApplication(appQuery)
            receipts[action.actionID] = (result.target, .structured)
            return ActionDispatchResult(
                actionID: action.actionID,
                route: ControlRoute.structured.rawValue,
                receipt: .object([
                    "bundle_id": .string(result.target.bundleID),
                    "pid": .number(Double(result.target.pid)),
                ])
            )
        }

        let observation = try observe(
            application: appQuery,
            windowTitle: action.arguments.string("window_title")
        )
        try validateFresh(observation.token)

        switch action.capability {
        case "observe_accessibility":
            receipts[action.actionID] = (observation.token, .accessibility)
            return ActionDispatchResult(
                actionID: action.actionID,
                route: ControlRoute.accessibility.rawValue,
                receipt: .object([
                    "element_count": .number(Double(observation.elements.count)),
                    "observation_id": .string(observation.token.observationID.rawValue),
                ])
            )

        case "ax_press":
            let element = try uniqueElement(action, observation: observation)
            try performAXPress(element, token: observation.token)
            receipts[action.actionID] = (observation.token, .accessibility)
            return ActionDispatchResult(
                actionID: action.actionID,
                route: ControlRoute.accessibility.rawValue,
                receipt: .string("AXPress dispatched to a uniquely rebound element.")
            )

        case "ax_set_value":
            let element = try uniqueElement(action, observation: observation)
            guard let value = action.arguments.string("value") else {
                throw ControlBrokerError.unsupported("ax_set_value requires a string value.")
            }
            try setAXValue(value, element: element, token: observation.token)
            receipts[action.actionID] = (observation.token, .accessibility)
            return ActionDispatchResult(
                actionID: action.actionID,
                route: ControlRoute.accessibility.rawValue,
                receipt: .string("AX value set on a uniquely rebound element.")
            )

        case "ax_focus":
            let element = try uniqueElement(action, observation: observation)
            try focusAXElement(element, token: observation.token)
            receipts[action.actionID] = (observation.token, .accessibility)
            return ActionDispatchResult(
                actionID: action.actionID,
                route: ControlRoute.accessibility.rawValue,
                receipt: .string("AX focus set on a uniquely rebound element.")
            )

        case "foreground_key", "foreground_type", "foreground_click":
            if await privateDriver.isAllowlisted(target: observation.token, action: action) {
                let result = try await privateDriver.execute(action: action, target: observation.token)
                receipts[action.actionID] = (observation.token, .privateBackground)
                return result
            }
            return try await foreground(action, observation: observation, context: context)

        default:
            if await privateDriver.isAllowlisted(target: observation.token, action: action) {
                let result = try await privateDriver.execute(action: action, target: observation.token)
                receipts[action.actionID] = (observation.token, .privateBackground)
                return result
            }
            throw ControlBrokerError.unsupported(action.capability)
        }
    }

    public func verify(
        action: ActionIntent,
        dispatch: ActionDispatchResult,
        context: ExecutionContext
    ) async throws -> VerificationOutcome {
        try await context.cancellation.check()
        guard let receipt = receipts[action.actionID] else {
            throw ControlBrokerError.unverified("No target-bound dispatch receipt exists.")
        }
        let fresh = try observe(
            application: receipt.target.bundleID,
            windowTitle: receipt.target.windowTitle.isEmpty ? nil : receipt.target.windowTitle
        )
        guard fresh.token.pid == receipt.target.pid else {
            throw ControlBrokerError.staleTarget
        }

        let expected = action.verification.expected
        let verified: Bool
        switch action.verification.predicate {
        case "app_running":
            verified = NSRunningApplication(processIdentifier: receipt.target.pid) != nil

        case "element_value":
            let title = action.arguments.string("verify_title")
                ?? action.arguments.string("element_title")
                ?? ""
            let identifier = action.arguments.string("element_identifier") ?? ""
            let values = fresh.elements.filter {
                (title.isEmpty
                    || $0.title.localizedCaseInsensitiveContains(title)
                    || $0.description.localizedCaseInsensitiveContains(title)
                    || $0.value.localizedCaseInsensitiveContains(title))
                    && (identifier.isEmpty || $0.identifier == identifier)
            }
            if case let .string(value) = expected {
                verified = values.contains { $0.value == value || $0.value.contains(value) }
            } else {
                verified = false
            }

        case "element_exists":
            let title = action.arguments.string("verify_title")
                ?? action.arguments.string("element_title")
                ?? ""
            verified = !title.isEmpty
                && fresh.elements.contains {
                    $0.title.localizedCaseInsensitiveContains(title)
                        || $0.description.localizedCaseInsensitiveContains(title)
                        || $0.value.localizedCaseInsensitiveContains(title)
                }

        case "element_selected":
            let title = action.arguments.string("verify_title")
                ?? action.arguments.string("element_title")
                ?? ""
            let identifier = action.arguments.string("element_identifier") ?? ""
            verified = fresh.elements.contains {
                (title.isEmpty
                    || $0.title.localizedCaseInsensitiveContains(title)
                    || $0.description.localizedCaseInsensitiveContains(title)
                    || $0.value.localizedCaseInsensitiveContains(title))
                    && (identifier.isEmpty || $0.identifier == identifier)
                    && $0.selected
            }

        case "element_focused":
            let title = action.arguments.string("verify_title")
                ?? action.arguments.string("element_title")
                ?? ""
            let identifier = action.arguments.string("element_identifier") ?? ""
            verified = fresh.elements.contains {
                (title.isEmpty
                    || $0.title.localizedCaseInsensitiveContains(title)
                    || $0.description.localizedCaseInsensitiveContains(title)
                    || $0.value.localizedCaseInsensitiveContains(title))
                    && (identifier.isEmpty || $0.identifier == identifier)
                    && $0.focused
            }

        case "text_visible":
            if case let .string(value) = expected {
                verified = fresh.elements.contains {
                    $0.title.localizedCaseInsensitiveContains(value)
                        || $0.description.localizedCaseInsensitiveContains(value)
                        || $0.value.localizedCaseInsensitiveContains(value)
                }
            } else {
                verified = false
            }

        default:
            throw ControlBrokerError.unverified(
                "Verifier \(action.verification.predicate) is not implemented."
            )
        }
        return VerificationOutcome(
            verified: verified,
            evidence: verified
                ? "Fresh \(receipt.route.rawValue) observation satisfied \(action.verification.predicate)."
                : "Fresh observation did not satisfy \(action.verification.predicate).",
            observationID: fresh.token.observationID
        )
    }

    private func foreground(
        _ action: ActionIntent,
        observation: TargetObservation,
        context: ExecutionContext
    ) async throws -> ActionDispatchResult {
        try await lease.acquire(for: context.runID)
        defer { Task { await lease.release(for: context.runID) } }

        let previous = NSWorkspace.shared.frontmostApplication
        defer {
            if
                let previous,
                previous.processIdentifier != observation.token.pid
            {
                _ = previous.activate()
            }
        }
        for seconds in stride(from: 2, through: 1, by: -1) {
            try await context.cancellation.check()
            await progress("takeover", seconds)
            try await Task.sleep(for: .seconds(1))
        }

        guard let target = NSRunningApplication(processIdentifier: observation.token.pid) else {
            throw ControlBrokerError.staleTarget
        }
        let activated = target.activate(options: [.activateAllWindows])
        guard activated else {
            throw ControlBrokerError.dispatchFailed("Target application could not be activated.")
        }
        try await Task.sleep(for: .milliseconds(180))
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == observation.token.pid else {
            throw ControlBrokerError.focusChanged
        }
        if recentPhysicalActivity() {
            throw ControlBrokerError.userActive
        }
        try validateFresh(observation.token)
        await progress("controlling", nil)

        if
            ["foreground_type", "foreground_key"].contains(action.capability),
            action.arguments.string("element_title") != nil
                || action.arguments.string("element_identifier") != nil
        {
            let element = try uniqueElement(action, observation: observation)
            try focusAXElement(element, token: observation.token)
            try await Task.sleep(for: .milliseconds(80))
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == observation.token.pid else {
                throw ControlBrokerError.focusChanged
            }
        }

        switch action.capability {
        case "foreground_key":
            guard let key = action.arguments.string("key") else {
                throw ControlBrokerError.unsupported("foreground_key requires a key.")
            }
            try postKey(key, modifiers: action.arguments.stringArray("modifiers"))
        case "foreground_type":
            guard let text = action.arguments.string("text") else {
                throw ControlBrokerError.unsupported("foreground_type requires text.")
            }
            try postText(text)
        case "foreground_click":
            guard
                let x = action.arguments.number("x"),
                let y = action.arguments.number("y")
            else {
                throw ControlBrokerError.unsupported("foreground_click requires x and y.")
            }
            try postClick(CGPoint(x: x, y: y))
        default:
            throw ControlBrokerError.unsupported(action.capability)
        }
        lastSyntheticDispatch = .now

        receipts[action.actionID] = (observation.token, .supervisedForeground)
        return ActionDispatchResult(
            actionID: action.actionID,
            route: ControlRoute.supervisedForeground.rawValue,
            receipt: .string("Foreground event dispatched after exact focus revalidation.")
        )
    }

    private func resolveApplication(_ query: String) throws -> NSRunningApplication {
        let normalized = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let matches = NSWorkspace.shared.runningApplications.filter { app in
            let name = app.localizedName?.lowercased() ?? ""
            let bundle = app.bundleIdentifier?.lowercased() ?? ""
            return name == normalized || bundle == normalized
                || (!normalized.isEmpty && name.contains(normalized))
        }
        guard !matches.isEmpty else {
            throw ControlBrokerError.applicationNotFound(query)
        }
        guard matches.count == 1 else {
            throw ControlBrokerError.targetAmbiguous(
                matches.compactMap(\.bundleIdentifier).joined(separator: ", ")
            )
        }
        return matches[0]
    }

    private func resolveWindow(
        application: NSRunningApplication,
        title: String?
    ) throws -> TargetToken {
        let options: CGWindowListOption = [.excludeDesktopElements]
        guard let raw = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] else {
            throw ControlBrokerError.windowNotFound(application.localizedName ?? "application")
        }
        let normalizedTitle = title?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let windows = raw.filter { info in
            guard
                (info[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == application.processIdentifier,
                (info[kCGWindowLayer as String] as? NSNumber)?.intValue == 0
            else { return false }
            if let normalizedTitle, !normalizedTitle.isEmpty {
                let value = (info[kCGWindowName as String] as? String ?? "").lowercased()
                return value.contains(normalizedTitle)
            }
            return true
        }
        guard !windows.isEmpty else {
            throw ControlBrokerError.windowNotFound(title ?? application.localizedName ?? "application")
        }
        guard windows.count == 1 else {
            let names = windows.map { $0[kCGWindowName as String] as? String ?? "untitled" }
            throw ControlBrokerError.targetAmbiguous(names.joined(separator: ", "))
        }
        let info = windows[0]
        guard
            let number = info[kCGWindowNumber as String] as? NSNumber,
            let bounds = info[kCGWindowBounds as String] as? [String: Any],
            let frame = CGRect(dictionaryRepresentation: bounds as CFDictionary)
        else {
            throw ControlBrokerError.windowNotFound("Window metadata is incomplete.")
        }
        let bundleID = application.bundleIdentifier ?? ""
        let executable = application.executableURL?.path ?? ""
        let processIdentity = "\(application.processIdentifier):\(bundleID):\(executable)"
        return TargetToken(
            bundleID: bundleID,
            pid: application.processIdentifier,
            processIdentity: processIdentity,
            windowID: CGWindowID(number.uint32Value),
            windowTitle: info[kCGWindowName as String] as? String ?? "",
            windowFrame: frame
        )
    }

    private func validateFresh(_ token: TargetToken) throws {
        guard
            let app = NSRunningApplication(processIdentifier: token.pid),
            app.bundleIdentifier == token.bundleID
        else {
            throw ControlBrokerError.staleTarget
        }
        let fresh = try resolveWindow(
            application: app,
            title: token.windowTitle.isEmpty ? nil : token.windowTitle
        )
        guard fresh.windowID == token.windowID else {
            throw ControlBrokerError.staleTarget
        }
    }

    private func uniqueElement(
        _ action: ActionIntent,
        observation: TargetObservation
    ) throws -> AXElementSnapshot {
        let identifier = action.arguments.string("element_identifier") ?? ""
        let title = action.arguments.string("element_title") ?? ""
        let role = action.arguments.string("element_role") ?? ""
        let matches = observation.elements.filter { element in
            (identifier.isEmpty || element.identifier == identifier)
                && (title.isEmpty
                    || element.title.localizedCaseInsensitiveContains(title)
                    || element.description.localizedCaseInsensitiveContains(title)
                    || element.value.localizedCaseInsensitiveContains(title))
                && (role.isEmpty || element.role == role)
        }
        guard !matches.isEmpty else {
            throw ControlBrokerError.elementNotFound(
                [identifier, title, role].filter { !$0.isEmpty }.joined(separator: " / ")
            )
        }
        guard matches.count == 1 else {
            throw ControlBrokerError.elementAmbiguous(
                matches.prefix(5).map { "\($0.role):\($0.title)" }.joined(separator: ", ")
            )
        }
        return matches[0]
    }

    private func performAXPress(_ element: AXElementSnapshot, token: TargetToken) throws {
        let value = try rebind(element, token: token)
        let result = AXUIElementPerformAction(value, kAXPressAction as CFString)
        guard result == .success else {
            throw ControlBrokerError.dispatchFailed("AXPress returned \(result.rawValue).")
        }
    }

    private func setAXValue(_ text: String, element: AXElementSnapshot, token: TargetToken) throws {
        if secureInputEnabled() {
            throw ControlBrokerError.secureInput
        }
        let value = try rebind(element, token: token)
        let result = AXUIElementSetAttributeValue(
            value,
            kAXValueAttribute as CFString,
            text as CFTypeRef
        )
        guard result == .success else {
            throw ControlBrokerError.dispatchFailed("AXValue returned \(result.rawValue).")
        }
    }

    private func focusAXElement(_ element: AXElementSnapshot, token: TargetToken) throws {
        let value = try rebind(element, token: token)
        let result = AXUIElementSetAttributeValue(
            value,
            kAXFocusedAttribute as CFString,
            kCFBooleanTrue
        )
        guard result == .success else {
            throw ControlBrokerError.dispatchFailed("AXFocused returned \(result.rawValue).")
        }
    }

    private func rebind(_ snapshot: AXElementSnapshot, token: TargetToken) throws -> AXUIElement {
        try validateFresh(token)
        let application = AXUIElementCreateApplication(token.pid)
        var current = try axWindow(application, token: token)
        for index in snapshot.path {
            guard
                let children = copyAttribute(current, kAXChildrenAttribute) as? [AXUIElement],
                children.indices.contains(index)
            else {
                throw ControlBrokerError.staleTarget
            }
            current = children[index]
        }
        let role = copyString(current, kAXRoleAttribute)
        let title = copyString(current, kAXTitleAttribute)
        let description = copyString(current, kAXDescriptionAttribute)
        let identifier = copyString(current, kAXIdentifierAttribute)
        guard
            role == snapshot.role,
            snapshot.title.isEmpty || title == snapshot.title,
            snapshot.description.isEmpty || description == snapshot.description,
            snapshot.identifier.isEmpty || identifier == snapshot.identifier
        else {
            throw ControlBrokerError.staleTarget
        }
        return current
    }

    private func axWindow(_ application: AXUIElement, token: TargetToken) throws -> AXUIElement {
        let windows = copyAttribute(application, kAXWindowsAttribute) as? [AXUIElement] ?? []
        if
            windows.isEmpty,
            NSWorkspace.shared.frontmostApplication?.processIdentifier == token.pid,
            let rawFocused = copyAttribute(application, kAXFocusedWindowAttribute),
            CFGetTypeID(rawFocused) == AXUIElementGetTypeID()
        {
            let focused = rawFocused as! AXUIElement
            let title = copyString(focused, kAXTitleAttribute)
            if token.windowTitle.isEmpty || title == token.windowTitle {
                return focused
            }
        }
        let titleMatches = windows.filter { window in
            let title = copyString(window, kAXTitleAttribute)
            return !token.windowTitle.isEmpty && title == token.windowTitle
        }
        if titleMatches.count == 1, let window = titleMatches.first {
            return window
        }
        if titleMatches.count > 1 {
            throw ControlBrokerError.targetAmbiguous(token.windowTitle)
        }
        if windows.count == 1, let only = windows.first {
            return only
        }
        let frameMatches = windows.filter { window in
            copyFrame(window).map {
                abs($0.minX - token.windowFrame.cgRect.minX) <= 20
                    && abs($0.minY - token.windowFrame.cgRect.minY) <= 20
                    && abs($0.width - token.windowFrame.cgRect.width) <= 20
                    && abs($0.height - token.windowFrame.cgRect.height) <= 20
            } ?? false
        }
        guard frameMatches.count == 1, let window = frameMatches.first else {
            if frameMatches.isEmpty {
                let detail = windows.map {
                    let title = copyString($0, kAXTitleAttribute)
                    let frame = copyFrame($0).map {
                        "\(Int($0.minX)),\(Int($0.minY)),\(Int($0.width)),\(Int($0.height))"
                    } ?? "no-frame"
                    return "\(title)[\(frame)]"
                }.joined(separator: ", ")
                throw ControlBrokerError.windowNotFound(
                    "\(token.windowTitle); AX candidates: \(detail); CG frame: \(token.windowFrame)"
                )
            }
            throw ControlBrokerError.targetAmbiguous(token.windowTitle)
        }
        return window
    }

    private func snapshot(
        element: AXUIElement,
        path: [Int],
        depth: Int,
        maxDepth: Int,
        maxElements: Int,
        output: inout [AXElementSnapshot]
    ) {
        guard depth <= maxDepth, output.count < maxElements else { return }
        let role = copyString(element, kAXRoleAttribute)
        let title = copyString(element, kAXTitleAttribute)
        let description = copyString(element, kAXDescriptionAttribute)
        let value = copyString(element, kAXValueAttribute)
        let identifier = copyString(element, kAXIdentifierAttribute)
        let enabled = (copyAttribute(element, kAXEnabledAttribute) as? Bool) ?? true
        let selected = (copyAttribute(element, kAXSelectedAttribute) as? Bool) ?? false
        let focused = (copyAttribute(element, kAXFocusedAttribute) as? Bool) ?? false
        let frame = copyFrame(element)
        var actionNames: CFArray?
        let result = AXUIElementCopyActionNames(element, &actionNames)
        let actions = result == .success ? (actionNames as? [String] ?? []) : []
        output.append(
            AXElementSnapshot(
                path: path,
                role: role,
                title: title,
                description: description,
                value: value,
                identifier: identifier,
                enabled: enabled,
                selected: selected,
                focused: focused,
                frame: frame,
                actions: actions
            )
        )
        guard let children = copyAttribute(element, kAXChildrenAttribute) as? [AXUIElement] else {
            return
        }
        for (index, child) in children.enumerated() {
            guard output.count < maxElements else { return }
            snapshot(
                element: child,
                path: path + [index],
                depth: depth + 1,
                maxDepth: maxDepth,
                maxElements: maxElements,
                output: &output
            )
        }
    }

    private func copyAttribute(_ element: AXUIElement, _ name: String) -> AnyObject? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else {
            return nil
        }
        return value
    }

    private func copyString(_ element: AXUIElement, _ name: String) -> String {
        let value = copyAttribute(element, name)
        if let string = value as? String { return string }
        if let number = value as? NSNumber { return number.stringValue }
        return ""
    }

    private func copyFrame(_ element: AXUIElement) -> CGRect? {
        guard
            let positionValue = copyAttribute(element, kAXPositionAttribute),
            let sizeValue = copyAttribute(element, kAXSizeAttribute),
            CFGetTypeID(positionValue) == AXValueGetTypeID(),
            CFGetTypeID(sizeValue) == AXValueGetTypeID()
        else { return nil }
        var position = CGPoint.zero
        var size = CGSize.zero
        guard
            AXValueGetValue(positionValue as! AXValue, .cgPoint, &position),
            AXValueGetValue(sizeValue as! AXValue, .cgSize, &size)
        else { return nil }
        return CGRect(origin: position, size: size)
    }

    private func openApplication(_ query: String) async throws -> (application: NSRunningApplication, target: TargetToken) {
        if let existing = try? resolveApplication(query) {
            _ = existing.activate()
            try await Task.sleep(for: .milliseconds(120))
            return (existing, try resolveWindow(application: existing, title: nil))
        }
        let namedCandidates = [
            URL(fileURLWithPath: "/Applications/\(query).app"),
            FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Applications/\(query).app"),
            URL(fileURLWithPath: "/System/Applications/\(query).app"),
        ]
        guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: query)
            ?? namedCandidates.first(where: { FileManager.default.fileExists(atPath: $0.path) })
        else {
            throw ControlBrokerError.applicationNotFound(query)
        }
        let configuration = NSWorkspace.OpenConfiguration()
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "ELECTRON_RUN_AS_NODE")
        configuration.environment = environment
        let app = try await NSWorkspace.shared.openApplication(
            at: url,
            configuration: configuration
        )
        try await Task.sleep(for: .milliseconds(220))
        return (app, try resolveWindow(application: app, title: nil))
    }

    private func recentPhysicalActivity() -> Bool {
        if
            let lastSyntheticDispatch,
            ContinuousClock.now - lastSyntheticDispatch < .milliseconds(500)
        {
            return false
        }
        let types: [CGEventType] = [.keyDown, .leftMouseDown, .rightMouseDown, .mouseMoved, .scrollWheel]
        let minimum = types.map {
            CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: $0)
        }.min() ?? .infinity
        return minimum < 0.35
    }

    private func secureInputEnabled() -> Bool {
        IsSecureEventInputEnabled()
    }

    private func postKey(_ key: String, modifiers: [String]) throws {
        if secureInputEnabled() { throw ControlBrokerError.secureInput }
        guard let keyCode = Self.keyCodes[key.lowercased()] else {
            throw ControlBrokerError.unsupported("Unknown key \(key).")
        }
        let source = CGEventSource(stateID: .hidSystemState)
        guard
            let down = CGEvent(keyboardEventSource: source, virtualKey: keyCode, keyDown: true),
            let up = CGEvent(keyboardEventSource: source, virtualKey: keyCode, keyDown: false)
        else {
            throw ControlBrokerError.dispatchFailed("Could not create keyboard events.")
        }
        let flags = modifierFlags(modifiers)
        down.flags = flags
        up.flags = flags
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }

    private func postText(_ text: String) throws {
        if secureInputEnabled() { throw ControlBrokerError.secureInput }
        let source = CGEventSource(stateID: .hidSystemState)
        let units = Array(text.utf16)
        for chunkStart in stride(from: 0, to: units.count, by: 20) {
            let chunk = Array(units[chunkStart..<min(chunkStart + 20, units.count)])
            guard
                let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
                let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false)
            else {
                throw ControlBrokerError.dispatchFailed("Could not create text events.")
            }
            down.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
            up.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
            down.post(tap: .cghidEventTap)
            up.post(tap: .cghidEventTap)
        }
    }

    private func postClick(_ point: CGPoint) throws {
        let source = CGEventSource(stateID: .hidSystemState)
        guard
            let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
            let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left)
        else {
            throw ControlBrokerError.dispatchFailed("Could not create pointer events.")
        }
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }

    private func modifierFlags(_ values: [String]) -> CGEventFlags {
        values.reduce(into: CGEventFlags()) { result, value in
            switch value.lowercased() {
            case "command", "cmd": result.insert(.maskCommand)
            case "option", "alt": result.insert(.maskAlternate)
            case "control", "ctrl": result.insert(.maskControl)
            case "shift": result.insert(.maskShift)
            default: break
            }
        }
    }

    private static let keyCodes: [String: CGKeyCode] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
        "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
        "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
        "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
        "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
        "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
        "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
        "`": 50, "delete": 51, "escape": 53, "left": 123, "right": 124,
        "down": 125, "up": 126,
    ]
}

private extension Dictionary where Key == String, Value == JSONValue {
    func string(_ key: String) -> String? {
        guard case let .string(value)? = self[key] else { return nil }
        return value
    }

    func number(_ key: String) -> Double? {
        guard case let .number(value)? = self[key] else { return nil }
        return value
    }

    func stringArray(_ key: String) -> [String] {
        guard case let .array(values)? = self[key] else { return [] }
        return values.compactMap {
            guard case let .string(value) = $0 else { return nil }
            return value
        }
    }
}
