import Foundation

public protocol FridayID: Codable, Hashable, Sendable, CustomStringConvertible {
    var rawValue: String { get }
    init(rawValue: String)
}

public extension FridayID {
    init() {
        self.init(rawValue: UUID().uuidString.lowercased())
    }

    var description: String { rawValue }
}

public struct TurnID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct TaskID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct RunID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct ActionID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct TargetID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct ObservationID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct AuthorizationID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct ResponseAttemptID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }
public struct ProcedureID: FridayID { public let rawValue: String; public init(rawValue: String) { self.rawValue = rawValue } }

public enum AppPhase: String, Codable, CaseIterable, Sendable {
    case onboarding
    case ready
    case listening
    case understanding
    case workingBackground
    case takeoverCountdown
    case controllingForeground
    case needsUser
    case blocked
    case speaking
    case stopping
    case offline
}

public enum ActivationSource: String, Codable, Sendable {
    case wakeWord
    case pushToTalk
    case typed
}

public enum InterruptionKind: String, Codable, Sendable {
    case stop
    case correction
    case question
}

public enum PermissionKind: String, Codable, CaseIterable, Sendable {
    case microphone
    case accessibility
    case screenCapture
    case inputMonitoring
    case automation
    case fullKeyboardAccess

    public var displayName: String {
        switch self {
        case .microphone: "Microphone"
        case .accessibility: "Accessibility"
        case .screenCapture: "Screen & System Audio Recording"
        case .inputMonitoring: "Input Monitoring"
        case .automation: "Automation"
        case .fullKeyboardAccess: "Full Keyboard Access"
        }
    }
}

public enum PermissionState: String, Codable, Sendable {
    case unknown
    case denied
    case needsUserAction
    case granted
    case verified
}

public struct PermissionSnapshot: Codable, Equatable, Sendable, Identifiable {
    public var id: PermissionKind { kind }
    public let kind: PermissionKind
    public var state: PermissionState
    public var detail: String

    public init(kind: PermissionKind, state: PermissionState = .unknown, detail: String = "") {
        self.kind = kind
        self.state = state
        self.detail = detail
    }
}

public struct TaskProgress: Codable, Equatable, Sendable {
    public let taskID: TaskID
    public var title: String
    public var completedSteps: Int
    public var totalSteps: Int

    public init(taskID: TaskID, title: String, completedSteps: Int = 0, totalSteps: Int = 0) {
        self.taskID = taskID
        self.title = title
        self.completedSteps = completedSteps
        self.totalSteps = totalSteps
    }
}

public struct ApprovalPrompt: Codable, Equatable, Sendable {
    public let authorizationID: AuthorizationID
    public let title: String
    public let detail: String
    public let expiresAt: Date

    public init(
        authorizationID: AuthorizationID = AuthorizationID(),
        title: String,
        detail: String,
        expiresAt: Date
    ) {
        self.authorizationID = authorizationID
        self.title = title
        self.detail = detail
        self.expiresAt = expiresAt
    }
}

public struct AppSnapshot: Codable, Equatable, Sendable {
    public var phase: AppPhase
    public var statusLine: String
    public var audioLevel: Double
    public var activeTurnID: TurnID?
    public var activeTask: TaskProgress?
    public var approval: ApprovalPrompt?
    public var takeoverSecondsRemaining: Int?
    public var permissions: [PermissionSnapshot]
    public var lastVerifiedResult: String?
    public var errorMessage: String?

    public init(
        phase: AppPhase = .onboarding,
        statusLine: String = "Setup required",
        audioLevel: Double = 0,
        activeTurnID: TurnID? = nil,
        activeTask: TaskProgress? = nil,
        approval: ApprovalPrompt? = nil,
        takeoverSecondsRemaining: Int? = nil,
        permissions: [PermissionSnapshot] = PermissionKind.allCases.map { PermissionSnapshot(kind: $0) },
        lastVerifiedResult: String? = nil,
        errorMessage: String? = nil
    ) {
        self.phase = phase
        self.statusLine = statusLine
        self.audioLevel = audioLevel
        self.activeTurnID = activeTurnID
        self.activeTask = activeTask
        self.approval = approval
        self.takeoverSecondsRemaining = takeoverSecondsRemaining
        self.permissions = permissions
        self.lastVerifiedResult = lastVerifiedResult
        self.errorMessage = errorMessage
    }

    public var onboardingComplete: Bool {
        permissions.allSatisfy { $0.state == .verified }
    }
}

public enum AppEvent: Sendable {
    case permissionUpdated(PermissionSnapshot)
    case onboardingCompleted
    case activationStarted(TurnID, ActivationSource)
    case audioLevel(Double)
    case utteranceSealed(TurnID)
    case taskStarted(TaskProgress)
    case taskProgress(TaskProgress)
    case backgroundWork(String)
    case takeoverCountdown(Int)
    case foregroundControl(String)
    case approvalRequested(ApprovalPrompt)
    case approvalResolved(AuthorizationID)
    case needsUser(String)
    case assistantSpeaking(String)
    case conversationCompleted
    case verifiedResult(String)
    case blocked(String)
    case stopping
    case stopped
    case disconnected(String)
    case reconnected
}

public enum AppReducer {
    public static func reduce(_ state: inout AppSnapshot, event: AppEvent) {
        switch event {
        case let .permissionUpdated(permission):
            if let index = state.permissions.firstIndex(where: { $0.kind == permission.kind }) {
                state.permissions[index] = permission
            } else {
                state.permissions.append(permission)
            }
            if !state.onboardingComplete {
                state.phase = .onboarding
                state.statusLine = "Setup required"
            }

        case .onboardingCompleted:
            guard state.onboardingComplete else {
                state.phase = .onboarding
                state.statusLine = "Finish setup"
                return
            }
            state.phase = .ready
            state.statusLine = "Ready"
            state.errorMessage = nil

        case let .activationStarted(turnID, _):
            guard state.phase != .stopping else { return }
            state.activeTurnID = turnID
            state.phase = .listening
            state.statusLine = "Listening"
            state.lastVerifiedResult = nil
            state.errorMessage = nil

        case let .audioLevel(level):
            state.audioLevel = max(0, min(level, 1))

        case let .utteranceSealed(turnID):
            guard state.activeTurnID == turnID else { return }
            state.phase = .understanding
            state.statusLine = "Understanding"
            state.audioLevel = 0

        case let .taskStarted(progress), let .taskProgress(progress):
            state.activeTask = progress
            state.phase = .workingBackground
            state.statusLine = progress.title

        case let .backgroundWork(summary):
            state.phase = .workingBackground
            state.statusLine = summary

        case let .takeoverCountdown(seconds):
            state.phase = .takeoverCountdown
            state.takeoverSecondsRemaining = max(seconds, 0)
            state.statusLine = "Taking control in \(max(seconds, 0))"

        case let .foregroundControl(summary):
            state.phase = .controllingForeground
            state.takeoverSecondsRemaining = nil
            state.statusLine = summary

        case let .approvalRequested(prompt):
            state.approval = prompt
            state.phase = .needsUser
            state.statusLine = prompt.title

        case let .approvalResolved(id):
            guard state.approval?.authorizationID == id else { return }
            state.approval = nil
            state.phase = state.activeTask == nil ? .understanding : .workingBackground
            state.statusLine = state.activeTask?.title ?? "Continuing"

        case let .needsUser(message):
            state.phase = .needsUser
            state.statusLine = message

        case let .assistantSpeaking(message):
            state.phase = .speaking
            state.statusLine = message

        case .conversationCompleted:
            guard state.activeTask == nil else { return }
            state.phase = state.onboardingComplete ? .ready : .onboarding
            state.statusLine = state.onboardingComplete ? "Ready" : "Setup required"
            state.activeTurnID = nil
            state.audioLevel = 0

        case let .verifiedResult(message):
            state.phase = .ready
            state.statusLine = "Ready"
            state.lastVerifiedResult = message
            state.activeTask = nil
            state.activeTurnID = nil
            state.approval = nil
            state.takeoverSecondsRemaining = nil
            state.errorMessage = nil

        case let .blocked(message):
            state.phase = .blocked
            state.statusLine = "Blocked"
            state.errorMessage = message

        case .stopping:
            state.phase = .stopping
            state.statusLine = "Stopping"
            state.approval = nil
            state.takeoverSecondsRemaining = nil

        case .stopped:
            state.phase = state.onboardingComplete ? .ready : .onboarding
            state.statusLine = state.onboardingComplete ? "Ready" : "Setup required"
            state.audioLevel = 0
            state.activeTurnID = nil
            state.activeTask = nil
            state.approval = nil
            state.takeoverSecondsRemaining = nil

        case let .disconnected(message):
            state.phase = .offline
            state.statusLine = "Offline"
            state.errorMessage = message

        case .reconnected:
            state.phase = state.onboardingComplete ? .ready : .onboarding
            state.statusLine = state.onboardingComplete ? "Ready" : "Setup required"
            state.errorMessage = nil
        }
    }
}

public actor AppStateStore {
    private var snapshot: AppSnapshot
    private var continuations: [UUID: AsyncStream<AppSnapshot>.Continuation] = [:]

    public init(initial: AppSnapshot = AppSnapshot()) {
        snapshot = initial
    }

    public func current() -> AppSnapshot { snapshot }

    @discardableResult
    public func send(_ event: AppEvent) -> AppSnapshot {
        AppReducer.reduce(&snapshot, event: event)
        for continuation in continuations.values {
            continuation.yield(snapshot)
        }
        return snapshot
    }

    public func updates() -> AsyncStream<AppSnapshot> {
        let id = UUID()
        return AsyncStream { continuation in
            continuations[id] = continuation
            continuation.yield(snapshot)
            continuation.onTermination = { [weak self] _ in
                Task { await self?.removeContinuation(id) }
            }
        }
    }

    private func removeContinuation(_ id: UUID) {
        continuations.removeValue(forKey: id)
    }
}
