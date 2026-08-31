import Foundation

public enum EffectKind: String, Codable, Sendable {
    case read
    case localMutation
    case externalCommunication
    case publication
    case deletion
    case payment
    case credential
    case security
}

public enum RiskClass: String, Codable, Sendable {
    case readOnly
    case reversible
    case external
    case irreversible
    case protected
}

public struct TaskIntent: Codable, Equatable, Sendable {
    public let taskID: TaskID
    public var utterance: String
    public var goal: String
    public var targetDescription: String
    public var accountDescription: String?
    public var expectedOutcome: String
    public var effect: EffectKind
    public var constraints: [String]
    public var createdAt: Date

    public init(
        taskID: TaskID = TaskID(),
        utterance: String,
        goal: String,
        targetDescription: String,
        accountDescription: String? = nil,
        expectedOutcome: String,
        effect: EffectKind,
        constraints: [String] = [],
        createdAt: Date = Date()
    ) {
        self.taskID = taskID
        self.utterance = utterance
        self.goal = goal
        self.targetDescription = targetDescription
        self.accountDescription = accountDescription
        self.expectedOutcome = expectedOutcome
        self.effect = effect
        self.constraints = constraints
        self.createdAt = createdAt
    }
}

public indirect enum JSONValue: Codable, Equatable, Sendable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])

    public init(from decoder: Decoder) throws {
        if var array = try? decoder.unkeyedContainer() {
            var values: [JSONValue] = []
            while !array.isAtEnd {
                values.append(try array.decode(JSONValue.self))
            }
            self = .array(values)
            return
        }
        if let object = try? decoder.container(keyedBy: DynamicCodingKey.self) {
            var values: [String: JSONValue] = [:]
            for key in object.allKeys {
                values[key.stringValue] = try object.decode(JSONValue.self, forKey: key)
            }
            self = .object(values)
            return
        }
        let scalar = try decoder.singleValueContainer()
        if scalar.decodeNil() { self = .null }
        else if let value = try? scalar.decode(Bool.self) { self = .bool(value) }
        else if let value = try? scalar.decode(Double.self) { self = .number(value) }
        else { self = .string(try scalar.decode(String.self)) }
    }

    public func encode(to encoder: Encoder) throws {
        switch self {
        case .null:
            var container = encoder.singleValueContainer()
            try container.encodeNil()
        case let .bool(value):
            var container = encoder.singleValueContainer()
            try container.encode(value)
        case let .number(value):
            var container = encoder.singleValueContainer()
            try container.encode(value)
        case let .string(value):
            var container = encoder.singleValueContainer()
            try container.encode(value)
        case let .array(value):
            var container = encoder.unkeyedContainer()
            for item in value {
                try container.encode(item)
            }
        case let .object(value):
            var container = encoder.container(keyedBy: DynamicCodingKey.self)
            for (key, item) in value {
                try container.encode(item, forKey: DynamicCodingKey(key))
            }
        }
    }
}

private struct DynamicCodingKey: CodingKey {
    let stringValue: String
    let intValue: Int?

    init(_ string: String) {
        stringValue = string
        intValue = nil
    }

    init?(stringValue: String) {
        self.init(stringValue)
    }

    init?(intValue: Int) {
        stringValue = String(intValue)
        self.intValue = intValue
    }
}

public enum ResourceClaim: Codable, Hashable, Sendable {
    case network
    case path(String)
    case app(String)
    case target(TargetID)
    case globalInput
    case helper
}

public struct VerificationSpec: Codable, Equatable, Sendable {
    public let predicate: String
    public let expected: JSONValue
    public let requiresIndependentObservation: Bool

    public init(
        predicate: String,
        expected: JSONValue,
        requiresIndependentObservation: Bool = true
    ) {
        self.predicate = predicate
        self.expected = expected
        self.requiresIndependentObservation = requiresIndependentObservation
    }
}

public struct ActionIntent: Codable, Equatable, Sendable, Identifiable {
    public var id: ActionID { actionID }
    public let actionID: ActionID
    public let capability: String
    public let targetDescription: String
    public let arguments: [String: JSONValue]
    public let effect: EffectKind
    public let risk: RiskClass
    public let resources: Set<ResourceClaim>
    public let verification: VerificationSpec
    public let idempotencyKey: String
    public let deadline: Date

    public init(
        actionID: ActionID = ActionID(),
        capability: String,
        targetDescription: String,
        arguments: [String: JSONValue],
        effect: EffectKind,
        risk: RiskClass,
        resources: Set<ResourceClaim>,
        verification: VerificationSpec,
        idempotencyKey: String,
        deadline: Date
    ) {
        self.actionID = actionID
        self.capability = capability
        self.targetDescription = targetDescription
        self.arguments = arguments
        self.effect = effect
        self.risk = risk
        self.resources = resources
        self.verification = verification
        self.idempotencyKey = idempotencyKey
        self.deadline = deadline
    }
}

public struct ActionGraph: Codable, Equatable, Sendable {
    public let runID: RunID
    public let taskID: TaskID
    public var actions: [ActionIntent]
    public var tokenBudget: Int
    public var costBudgetUSD: Double
    public var deadline: Date

    public init(
        runID: RunID = RunID(),
        taskID: TaskID,
        actions: [ActionIntent],
        tokenBudget: Int = 30_000,
        costBudgetUSD: Double = 1,
        deadline: Date = Date().addingTimeInterval(180)
    ) {
        self.runID = runID
        self.taskID = taskID
        self.actions = actions
        self.tokenBudget = tokenBudget
        self.costBudgetUSD = costBudgetUSD
        self.deadline = deadline
    }
}

public struct AuthorizationScope: Codable, Equatable, Sendable {
    public let authorizationID: AuthorizationID
    public let taskID: TaskID
    public let effect: EffectKind
    public let targetDescription: String
    public let accountDescription: String?
    public let argumentConstraints: [String]
    public let expiresAt: Date
    public let requiresExplicitConfirmation: Bool

    public init(
        authorizationID: AuthorizationID = AuthorizationID(),
        taskID: TaskID,
        effect: EffectKind,
        targetDescription: String,
        accountDescription: String?,
        argumentConstraints: [String],
        expiresAt: Date,
        requiresExplicitConfirmation: Bool
    ) {
        self.authorizationID = authorizationID
        self.taskID = taskID
        self.effect = effect
        self.targetDescription = targetDescription
        self.accountDescription = accountDescription
        self.argumentConstraints = argumentConstraints
        self.expiresAt = expiresAt
        self.requiresExplicitConfirmation = requiresExplicitConfirmation
    }

    public func authorizes(_ action: ActionIntent, now: Date = Date()) -> Bool {
        guard now < expiresAt, action.effect == effect else { return false }
        return action.targetDescription.localizedCaseInsensitiveContains(targetDescription)
            || targetDescription.localizedCaseInsensitiveContains(action.targetDescription)
    }
}

public enum PolicyEngine {
    public static func scope(for intent: TaskIntent, now: Date = Date()) -> AuthorizationScope {
        let requiresConfirmation: Bool
        switch intent.effect {
        case .read, .localMutation, .externalCommunication:
            requiresConfirmation = false
        case .publication, .deletion, .payment, .credential, .security:
            requiresConfirmation = true
        }
        return AuthorizationScope(
            taskID: intent.taskID,
            effect: intent.effect,
            targetDescription: intent.targetDescription,
            accountDescription: intent.accountDescription,
            argumentConstraints: intent.constraints,
            expiresAt: now.addingTimeInterval(10 * 60),
            requiresExplicitConfirmation: requiresConfirmation
        )
    }
}

public struct ActionDispatchResult: Sendable, Equatable {
    public let actionID: ActionID
    public let route: String
    public let receipt: JSONValue

    public init(actionID: ActionID, route: String, receipt: JSONValue) {
        self.actionID = actionID
        self.route = route
        self.receipt = receipt
    }
}

public struct VerificationOutcome: Sendable, Equatable {
    public let verified: Bool
    public let evidence: String
    public let observationID: ObservationID?

    public init(verified: Bool, evidence: String, observationID: ObservationID? = nil) {
        self.verified = verified
        self.evidence = evidence
        self.observationID = observationID
    }
}

public protocol TaskPlanner: Sendable {
    func plan(
        intent: TaskIntent,
        availableCapabilities: [String],
        procedureHints: [String]
    ) async throws -> ActionGraph
    func amend(graph: ActionGraph, with correction: String) async throws -> ActionGraph
}

public protocol ActionExecutor: Sendable {
    func execute(_ action: ActionIntent, context: ExecutionContext) async throws -> ActionDispatchResult
}

public protocol ActionVerifier: Sendable {
    func verify(
        action: ActionIntent,
        dispatch: ActionDispatchResult,
        context: ExecutionContext
    ) async throws -> VerificationOutcome
}

public struct ExecutionContext: Sendable {
    public let runID: RunID
    public let taskID: TaskID
    public let authorization: AuthorizationScope
    public let cancellation: RunCancellation

    public init(
        runID: RunID,
        taskID: TaskID,
        authorization: AuthorizationScope,
        cancellation: RunCancellation
    ) {
        self.runID = runID
        self.taskID = taskID
        self.authorization = authorization
        self.cancellation = cancellation
    }
}

public actor RunCancellation {
    private var cancelled = false
    private var reason = ""

    public init() {}

    public func cancel(reason: String) {
        cancelled = true
        self.reason = reason
    }

    public func check() throws {
        if cancelled || Task.isCancelled {
            throw CancellationError()
        }
    }

    public func status() -> (cancelled: Bool, reason: String) {
        (cancelled, reason)
    }
}

public enum TaskEvent: Sendable, Equatable {
    case runStarted(RunID, TaskID, Int)
    case actionStarted(ActionID, Int, Int)
    case actionVerified(ActionID, String)
    case approvalRequired(AuthorizationScope)
    case runCompleted(RunID, String)
    case runFailed(RunID, String)
    case runCancelled(RunID, String)
}

public actor AuthorizationBroker {
    private var waiters: [AuthorizationID: CheckedContinuation<Bool, Never>] = [:]
    private var decisions: [AuthorizationID: Bool] = [:]

    public init() {}

    public func wait(for scope: AuthorizationScope) async -> Bool {
        if let decision = decisions.removeValue(forKey: scope.authorizationID) {
            return decision
        }
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                waiters[scope.authorizationID] = continuation
            }
        } onCancel: {
            Task { await self.resolve(scope.authorizationID, approved: false) }
        }
    }

    public func resolve(_ id: AuthorizationID, approved: Bool) {
        if let waiter = waiters.removeValue(forKey: id) {
            waiter.resume(returning: approved)
        } else {
            decisions[id] = approved
        }
    }

    public func denyAll() {
        let values = waiters.values
        waiters.removeAll()
        decisions.removeAll()
        for waiter in values {
            waiter.resume(returning: false)
        }
    }
}

public actor TaskEngine {
    private let executor: ActionExecutor
    private let verifier: ActionVerifier
    private let authorizationBroker: AuthorizationBroker
    private var activeRun: (graph: ActionGraph, cancellation: RunCancellation)?
    private var eventContinuations: [UUID: AsyncStream<TaskEvent>.Continuation] = [:]
    private var committedIdempotencyKeys: Set<String> = []
    private var paused = false
    private var pauseWaiters: [CheckedContinuation<Void, Never>] = []

    public init(
        executor: ActionExecutor,
        verifier: ActionVerifier,
        authorizationBroker: AuthorizationBroker = AuthorizationBroker()
    ) {
        self.executor = executor
        self.verifier = verifier
        self.authorizationBroker = authorizationBroker
    }

    public func events() -> AsyncStream<TaskEvent> {
        let id = UUID()
        return AsyncStream { continuation in
            eventContinuations[id] = continuation
            continuation.onTermination = { [weak self] _ in
                Task { await self?.removeContinuation(id) }
            }
        }
    }

    public func run(intent: TaskIntent, graph: ActionGraph) async throws -> [VerificationOutcome] {
        guard activeRun == nil else {
            throw TaskEngineError.runAlreadyActive
        }
        guard graph.taskID == intent.taskID else {
            throw TaskEngineError.taskMismatch
        }
        let cancellation = RunCancellation()
        activeRun = (graph, cancellation)
        let scope = PolicyEngine.scope(for: intent)
        emit(.runStarted(graph.runID, intent.taskID, graph.actions.count))

        if scope.requiresExplicitConfirmation {
            emit(.approvalRequired(scope))
            let approved = await authorizationBroker.wait(for: scope)
            guard approved else {
                await cancellation.cancel(reason: "Authorization denied.")
                activeRun = nil
                emit(.runCancelled(graph.runID, "Authorization denied."))
                throw TaskEngineError.authorizationDenied
            }
        }

        let context = ExecutionContext(
            runID: graph.runID,
            taskID: intent.taskID,
            authorization: scope,
            cancellation: cancellation
        )
        var outcomes: [VerificationOutcome] = []

        do {
            for (index, action) in graph.actions.enumerated() {
                await waitWhilePaused()
                try await cancellation.check()
                guard Date() < graph.deadline, Date() < action.deadline else {
                    throw TaskEngineError.deadlineExceeded
                }
                guard scope.authorizes(action) else {
                    throw TaskEngineError.actionOutsideScope(action.actionID)
                }
                if committedIdempotencyKeys.contains(action.idempotencyKey) {
                    throw TaskEngineError.duplicateEffect(action.idempotencyKey)
                }

                emit(.actionStarted(action.actionID, index + 1, graph.actions.count))
                let dispatch = try await executor.execute(action, context: context)
                try await cancellation.check()
                let outcome = try await verifier.verify(action: action, dispatch: dispatch, context: context)
                guard outcome.verified else {
                    throw TaskEngineError.verificationFailed(action.actionID, outcome.evidence)
                }
                committedIdempotencyKeys.insert(action.idempotencyKey)
                outcomes.append(outcome)
                emit(.actionVerified(action.actionID, outcome.evidence))
            }
            activeRun = nil
            emit(.runCompleted(graph.runID, intent.expectedOutcome))
            return outcomes
        } catch is CancellationError {
            let status = await cancellation.status()
            activeRun = nil
            emit(.runCancelled(graph.runID, status.reason.isEmpty ? "Stopped." : status.reason))
            throw CancellationError()
        } catch {
            activeRun = nil
            emit(.runFailed(graph.runID, error.localizedDescription))
            throw error
        }
    }

    public func stop(reason: String = "Stopped by user.") async {
        await activeRun?.cancellation.cancel(reason: reason)
        await authorizationBroker.denyAll()
        resume()
    }

    public func resolveApproval(_ id: AuthorizationID, approved: Bool) async {
        await authorizationBroker.resolve(id, approved: approved)
    }

    public func activeGraph() -> ActionGraph? {
        activeRun?.graph
    }

    public func pause() {
        paused = true
    }

    public func resume() {
        paused = false
        let values = pauseWaiters
        pauseWaiters.removeAll()
        for waiter in values {
            waiter.resume()
        }
    }

    private func waitWhilePaused() async {
        guard paused else { return }
        await withCheckedContinuation { continuation in
            pauseWaiters.append(continuation)
        }
    }

    private func emit(_ event: TaskEvent) {
        for continuation in eventContinuations.values {
            continuation.yield(event)
        }
    }

    private func removeContinuation(_ id: UUID) {
        eventContinuations.removeValue(forKey: id)
    }
}

public enum TaskEngineError: Error, LocalizedError, Sendable {
    case runAlreadyActive
    case taskMismatch
    case authorizationDenied
    case deadlineExceeded
    case actionOutsideScope(ActionID)
    case duplicateEffect(String)
    case verificationFailed(ActionID, String)

    public var errorDescription: String? {
        switch self {
        case .runAlreadyActive: "Another task is already active."
        case .taskMismatch: "The action graph does not belong to this task."
        case .authorizationDenied: "The action was denied. Nothing changed."
        case .deadlineExceeded: "The task deadline elapsed before dispatch."
        case let .actionOutsideScope(id): "Action \(id) is outside the user command’s authorization scope."
        case let .duplicateEffect(key): "Duplicate effect \(key) was prevented."
        case let .verificationFailed(id, reason): "Action \(id) could not be verified: \(reason)"
        }
    }
}

public enum InterruptionClassifier {
    public static func classify(_ transcript: String) -> InterruptionKind {
        let normalized = transcript
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        let stopPhrases = ["stop", "cancel", "never mind", "nevermind", "abort"]
        if stopPhrases.contains(where: { normalized == $0 || normalized.hasPrefix("\($0) ") }) {
            return .stop
        }
        let correctionMarkers = ["actually", "instead", "change that", "don’t", "don't", "make it"]
        if correctionMarkers.contains(where: normalized.contains) {
            return .correction
        }
        return .question
    }
}
