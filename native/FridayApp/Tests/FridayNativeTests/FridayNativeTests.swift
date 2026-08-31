import Foundation
import XCTest
@testable import FridayAutomation
@testable import FridayCore
@testable import FridayPersistence
@testable import FridayRealtime
@testable import FridayVoice

final class AppReducerTests: XCTestCase {
    func testOnboardingRequiresEveryFunctionalProbe() {
        var state = AppSnapshot()
        for permission in PermissionKind.allCases.dropLast() {
            AppReducer.reduce(
                &state,
                event: .permissionUpdated(
                    PermissionSnapshot(kind: permission, state: .verified)
                )
            )
        }
        AppReducer.reduce(&state, event: .onboardingCompleted)
        XCTAssertEqual(state.phase, .onboarding)

        AppReducer.reduce(
            &state,
            event: .permissionUpdated(
                PermissionSnapshot(kind: PermissionKind.allCases.last!, state: .verified)
            )
        )
        AppReducer.reduce(&state, event: .onboardingCompleted)
        XCTAssertEqual(state.phase, .ready)
    }

    func testTaskProgressNeverChangesVoiceOwnership() {
        var state = verifiedReadyState()
        let turnID = TurnID()
        AppReducer.reduce(&state, event: .activationStarted(turnID, .wakeWord))
        AppReducer.reduce(
            &state,
            event: .taskStarted(
                TaskProgress(taskID: TaskID(), title: "Message Frank", totalSteps: 3)
            )
        )
        XCTAssertEqual(state.activeTurnID, turnID)
        XCTAssertEqual(state.phase, .workingBackground)
    }

    func testStopClearsTaskApprovalAndTurn() {
        var state = verifiedReadyState()
        let turnID = TurnID()
        AppReducer.reduce(&state, event: .activationStarted(turnID, .pushToTalk))
        AppReducer.reduce(
            &state,
            event: .approvalRequested(
                ApprovalPrompt(
                    title: "Delete file?",
                    detail: "Irreversible",
                    expiresAt: Date().addingTimeInterval(30)
                )
            )
        )
        AppReducer.reduce(&state, event: .stopping)
        AppReducer.reduce(&state, event: .stopped)
        XCTAssertEqual(state.phase, .ready)
        XCTAssertNil(state.activeTurnID)
        XCTAssertNil(state.activeTask)
        XCTAssertNil(state.approval)
    }

    func testReducerSoakMaintainsAudioBoundsAndStopBarrier() {
        var state = verifiedReadyState()
        for index in 0..<10_000 {
            let turnID = TurnID(rawValue: "turn-\(index)")
            AppReducer.reduce(&state, event: .activationStarted(turnID, .wakeWord))
            AppReducer.reduce(&state, event: .audioLevel(Double(index % 300) / 100 - 1))
            XCTAssertGreaterThanOrEqual(state.audioLevel, 0)
            XCTAssertLessThanOrEqual(state.audioLevel, 1)
            AppReducer.reduce(&state, event: .utteranceSealed(turnID))
            AppReducer.reduce(
                &state,
                event: .taskStarted(
                    TaskProgress(
                        taskID: TaskID(rawValue: "task-\(index)"),
                        title: "Soak",
                        completedSteps: 0,
                        totalSteps: 2
                    )
                )
            )
            AppReducer.reduce(&state, event: .stopping)
            AppReducer.reduce(&state, event: .stopped)
            XCTAssertEqual(state.phase, .ready)
            XCTAssertNil(state.activeTurnID)
            XCTAssertNil(state.activeTask)
        }
    }

    private func verifiedReadyState() -> AppSnapshot {
        AppSnapshot(
            phase: .ready,
            statusLine: "Ready",
            permissions: PermissionKind.allCases.map {
                PermissionSnapshot(kind: $0, state: .verified)
            }
        )
    }
}

final class PolicyTests: XCTestCase {
    func testDirectExternalCommandIsAuthorization() {
        let intent = TaskIntent(
            utterance: "Message Frank saying hey",
            goal: "Send one message",
            targetDescription: "Frank in Slack",
            expectedOutcome: "One message saying hey is visible in Frank's DM",
            effect: .externalCommunication,
            constraints: ["text=hey", "count=1"]
        )
        let scope = PolicyEngine.scope(for: intent)
        XCTAssertFalse(scope.requiresExplicitConfirmation)
    }

    func testIrreversibleCommandRequiresCompactConfirmation() {
        let intent = TaskIntent(
            utterance: "Permanently delete the folder",
            goal: "Delete folder",
            targetDescription: "~/Documents/report",
            expectedOutcome: "Folder no longer exists",
            effect: .deletion
        )
        XCTAssertTrue(PolicyEngine.scope(for: intent).requiresExplicitConfirmation)
    }

    func testInterruptionClassification() {
        XCTAssertEqual(InterruptionClassifier.classify("Stop"), .stop)
        XCTAssertEqual(InterruptionClassifier.classify("Actually, send it to Sarah"), .correction)
        XCTAssertEqual(InterruptionClassifier.classify("How far along are you?"), .question)
    }

    func testNaturalJSONValueRoundTrip() throws {
        let original: JSONValue = .object([
            "text": .string("hey"),
            "count": .number(1),
            "flags": .array([.bool(true), .null]),
        ])
        let data = try JSONEncoder().encode(original)
        XCTAssertEqual(try JSONDecoder().decode(JSONValue.self, from: data), original)
        let object = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        XCTAssertEqual(object?["text"] as? String, "hey")
    }
}

final class TurnBindingTests: XCTestCase {
    func testInvalidatedTurnRejectsLateResponse() async {
        let registry = TurnBindingRegistry()
        let turn = TurnID()
        await registry.start(turn)
        let bound = await registry.bind(responseID: "response-1", to: turn)
        XCTAssertTrue(bound)
        await registry.invalidate(turn)
        let accepted = await registry.accepts(responseID: "response-1", turnID: turn)
        XCTAssertFalse(accepted)
    }

    func testResponseCannotBeRebound() async {
        let registry = TurnBindingRegistry()
        let first = TurnID()
        let second = TurnID()
        await registry.start(first)
        await registry.start(second)
        let firstBound = await registry.bind(responseID: "same", to: first)
        let secondBound = await registry.bind(responseID: "same", to: second)
        XCTAssertTrue(firstBound)
        XCTAssertFalse(secondBound)
    }
}

final class RealtimeEventTests: XCTestCase {
    func testResponseCarriesImmutableTurnMetadata() throws {
        let turn = TurnID()
        let data = try JSONSerialization.data(withJSONObject: [
            "type": "response.created",
            "response": [
                "id": "response-1",
                "metadata": ["turn_id": turn.rawValue],
            ],
        ])
        let event = try RealtimeReader.decode(data)
        XCTAssertEqual(event.responseID, "response-1")
        XCTAssertEqual(event.turnID, turn)
    }

    func testFunctionArgumentsRemainBoundToCall() throws {
        let data = try JSONSerialization.data(withJSONObject: [
            "type": "response.function_call_arguments.done",
            "response_id": "response-1",
            "call_id": "call-1",
            "name": "submit_task",
            "arguments": "{\"goal\":\"test\"}",
        ])
        let event = try RealtimeReader.decode(data)
        XCTAssertEqual(event.callID, "call-1")
        XCTAssertEqual(event.functionName, "submit_task")
        XCTAssertEqual(event.functionArguments, "{\"goal\":\"test\"}")
    }
}

final class VoiceTurnTests: XCTestCase {
    func testResamplingProducesExactRealtimeFrameRatio() {
        let source = (0..<4_800).map { Float($0 % 100) / 100 }
        let realtime = VoiceSession.resample(source, from: 48_000, to: 24_000)
        let wakeWord = VoiceSession.resample(source, from: 48_000, to: 16_000)
        XCTAssertEqual(realtime.count, 2_400)
        XCTAssertEqual(wakeWord.count, 1_600)
    }

    func testPushToTalkCreatesAndExplicitlySealsOneTurn() async {
        let voice = VoiceSession()
        let stream = await voice.events()
        let collector = Task { () -> [VoiceEvent] in
            var values: [VoiceEvent] = []
            for await event in stream {
                values.append(event)
                if values.count == 2 { break }
            }
            return values
        }
        await voice.begin(.pushToTalk)
        await voice.sealCurrentTurn()
        let values = await collector.value
        XCTAssertEqual(values.count, 2)
        guard
            case let .activated(turnID, .pushToTalk) = values[0],
            case let .sealed(sealedID) = values[1]
        else {
            return XCTFail("Expected activation followed by explicit seal")
        }
        XCTAssertEqual(turnID, sealedID)
    }
}

final class TaskEngineTests: XCTestCase {
    func testExternalEffectExecutesOnceAndRequiresVerification() async throws {
        let executor = FakeExecutor()
        let verifier = FakeVerifier(verified: true)
        let engine = TaskEngine(executor: executor, verifier: verifier)
        let intent = TaskIntent(
            utterance: "Message Frank saying hey",
            goal: "Send one message",
            targetDescription: "Frank in Slack",
            expectedOutcome: "Sent",
            effect: .externalCommunication
        )
        let action = actionFor(intent: intent, key: "slack-frank-hey")
        let graph = ActionGraph(taskID: intent.taskID, actions: [action])

        let outcomes = try await engine.run(intent: intent, graph: graph)
        XCTAssertEqual(outcomes.count, 1)
        let count = await executor.executionCount()
        XCTAssertEqual(count, 1)
    }

    func testDuplicateIdempotencyKeyIsRejected() async throws {
        let executor = FakeExecutor()
        let verifier = FakeVerifier(verified: true)
        let engine = TaskEngine(executor: executor, verifier: verifier)
        let first = TaskIntent(
            utterance: "Do it",
            goal: "Update",
            targetDescription: "Test App",
            expectedOutcome: "Updated",
            effect: .localMutation
        )
        let firstAction = actionFor(intent: first, key: "same-effect")
        _ = try await engine.run(
            intent: first,
            graph: ActionGraph(taskID: first.taskID, actions: [firstAction])
        )

        let second = TaskIntent(
            utterance: "Do it again",
            goal: "Update",
            targetDescription: "Test App",
            expectedOutcome: "Updated",
            effect: .localMutation
        )
        let secondAction = actionFor(intent: second, key: "same-effect")
        do {
            _ = try await engine.run(
                intent: second,
                graph: ActionGraph(taskID: second.taskID, actions: [secondAction])
            )
            XCTFail("Expected duplicate effect prevention")
        } catch TaskEngineError.duplicateEffect {
            let count = await executor.executionCount()
            XCTAssertEqual(count, 1)
        }
    }

    func testStopPreventsQueuedSecondEffect() async throws {
        let executor = SlowExecutor()
        let verifier = FakeVerifier(verified: true)
        let engine = TaskEngine(executor: executor, verifier: verifier)
        let intent = TaskIntent(
            utterance: "Run two changes",
            goal: "Two changes",
            targetDescription: "Fixture",
            expectedOutcome: "Done",
            effect: .localMutation
        )
        let graph = ActionGraph(
            taskID: intent.taskID,
            actions: [
                actionFor(intent: intent, key: "stop-first"),
                actionFor(intent: intent, key: "stop-second"),
            ]
        )
        let run = Task {
            try await engine.run(intent: intent, graph: graph)
        }
        try await Task.sleep(for: .milliseconds(30))
        await engine.stop(reason: "test stop")
        do {
            _ = try await run.value
            XCTFail("Expected cancellation")
        } catch is CancellationError {
            let count = await executor.executionCount()
            XCTAssertEqual(count, 1)
        }
    }

    private func actionFor(intent: TaskIntent, key: String) -> ActionIntent {
        ActionIntent(
            capability: "fake",
            targetDescription: intent.targetDescription,
            arguments: [:],
            effect: intent.effect,
            risk: .external,
            resources: [.network],
            verification: VerificationSpec(predicate: "fake", expected: .bool(true)),
            idempotencyKey: key,
            deadline: Date().addingTimeInterval(5)
        )
    }
}

final class PersistenceTests: XCTestCase {
    func testHistoryIsEncryptedAtRestAndRoundTrips() async throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("FridayNativeTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let database = directory.appendingPathComponent("history.sqlite3")
        let keyStore = KeychainKeyStore(
            service: "ai.prosus.friday.tests.\(UUID().uuidString)",
            account: "test-key"
        )
        let store = try EncryptedHistoryStore(databaseURL: database, keyStore: keyStore)
        let canary = "FRIDAY_PLAINTEXT_CANARY_9E4A"
        try await store.append(
            HistoryEnvelope(kind: .transcript, payload: Data(canary.utf8))
        )

        let values = try await store.recent()
        XCTAssertEqual(String(decoding: values[0].payload, as: UTF8.self), canary)
        let bytes = try Data(contentsOf: database)
        XCTAssertFalse(String(decoding: bytes, as: UTF8.self).contains(canary))
    }

    func testProcedurePromotionAndFailureQuarantine() async throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("FridayProcedureTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let store = try EncryptedHistoryStore(
            databaseURL: directory.appendingPathComponent("history.sqlite3"),
            keyStore: KeychainKeyStore(
                service: "ai.prosus.friday.tests.\(UUID().uuidString)",
                account: "procedure-key"
            )
        )
        let miner = ProcedureMiner(store: store)
        var record = try await miner.recordSuccess(
            name: "Search then open",
            bundleID: "com.example.fixture",
            appVersion: "1",
            macOSVersion: "26",
            fingerprint: "fixture-v1",
            template: Data("semantic-actions-only".utf8)
        )
        XCTAssertEqual(record.status, .candidate)
        record = try await miner.recordSuccess(
            name: record.name,
            bundleID: record.appBundleID,
            appVersion: record.appVersion,
            macOSVersion: record.macOSVersion,
            fingerprint: record.fingerprint,
            template: record.encryptedTemplate
        )
        XCTAssertEqual(record.status, .tested)
        for _ in 0..<3 {
            record = try await miner.recordSuccess(
                name: record.name,
                bundleID: record.appBundleID,
                appVersion: record.appVersion,
                macOSVersion: record.macOSVersion,
                fingerprint: record.fingerprint,
                template: record.encryptedTemplate
            )
        }
        XCTAssertEqual(record.status, .trusted)
        let quarantined = try await miner.recordFailure(procedureID: record.procedureID)
        XCTAssertEqual(quarantined?.status, .quarantined)
    }
}

final class NativeCapabilityTests: XCTestCase {
    func testAtomicFileWriteAndIndependentReadback() async throws {
        let directory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".friday-native-tests", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let target = directory.appendingPathComponent("atomic.txt")
        let intent = TaskIntent(
            utterance: "Write the fixture",
            goal: "Write fixture",
            targetDescription: target.path,
            expectedOutcome: "fixture-value",
            effect: .localMutation
        )
        let cancellation = RunCancellation()
        let context = ExecutionContext(
            runID: RunID(),
            taskID: intent.taskID,
            authorization: PolicyEngine.scope(for: intent),
            cancellation: cancellation
        )
        let action = ActionIntent(
            capability: "write_file",
            targetDescription: target.path,
            arguments: [
                "path": .string(target.path),
                "content": .string("fixture-value"),
            ],
            effect: .localMutation,
            risk: .reversible,
            resources: [.path(target.path)],
            verification: VerificationSpec(
                predicate: "file_content",
                expected: .string("fixture-value")
            ),
            idempotencyKey: UUID().uuidString,
            deadline: Date().addingTimeInterval(5)
        )
        let broker = NativeCapabilityBroker()
        let receipt = try await broker.execute(action, context: context)
        let outcome = try await broker.verify(action: action, dispatch: receipt, context: context)
        XCTAssertTrue(outcome.verified)
    }

    func testPrivateNetworkURLIsRejectedBeforeFetch() async throws {
        let intent = TaskIntent(
            utterance: "Fetch localhost",
            goal: "Fetch",
            targetDescription: "http://127.0.0.1",
            expectedOutcome: "none",
            effect: .read
        )
        let context = ExecutionContext(
            runID: RunID(),
            taskID: intent.taskID,
            authorization: PolicyEngine.scope(for: intent),
            cancellation: RunCancellation()
        )
        let action = ActionIntent(
            capability: "fetch_url",
            targetDescription: intent.targetDescription,
            arguments: ["url": .string(intent.targetDescription)],
            effect: .read,
            risk: .readOnly,
            resources: [.network],
            verification: VerificationSpec(predicate: "result_equals", expected: .null),
            idempotencyKey: UUID().uuidString,
            deadline: Date().addingTimeInterval(5)
        )
        do {
            _ = try await NativeCapabilityBroker().execute(action, context: context)
            XCTFail("Expected URL rejection")
        } catch NativeCapabilityError.unsafeURL {
            // Expected.
        }
    }

    func testProcessSupervisorCancelsLongCommand() async throws {
        let supervisor = NativeProcessSupervisor()
        let actionID = ActionID()
        let started = ContinuousClock.now
        let run = Task {
            try await supervisor.run(
                actionID: actionID,
                command: "sleep 10",
                timeout: .seconds(15)
            )
        }
        try await Task.sleep(for: .milliseconds(80))
        await supervisor.cancelAll()
        let result = try await run.value
        XCTAssertNotEqual(result.exitCode, 0)
        XCTAssertLessThan(
            ContinuousClock.now - started,
            .seconds(1)
        )
    }

    func testTargetTokenPreservesNegativeDisplayCoordinates() throws {
        let token = TargetToken(
            bundleID: "com.example.fixture",
            pid: 42,
            processIdentity: "42:fixture",
            windowID: 7,
            windowTitle: "Fixture",
            windowFrame: CGRect(x: -1_440, y: 120, width: 1_200, height: 800)
        )
        let data = try JSONEncoder().encode(token)
        let decoded = try JSONDecoder().decode(TargetToken.self, from: data)
        XCTAssertEqual(decoded.windowFrame.x, -1_440)
        XCTAssertEqual(decoded.windowFrame.width, 1_200)
    }

    func testPrivateDriverIsDisabledWithoutExplicitEnablement() async {
        let driver = DisabledPrivateBackgroundDriver()
        let token = TargetToken(
            bundleID: "com.example.fixture",
            pid: 42,
            processIdentity: "42:fixture",
            windowID: 7,
            windowTitle: "Fixture",
            windowFrame: .zero
        )
        let action = ActionIntent(
            capability: "foreground_type",
            targetDescription: "Fixture",
            arguments: ["text": .string("hello")],
            effect: .localMutation,
            risk: .reversible,
            resources: [.globalInput],
            verification: VerificationSpec(
                predicate: "element_value",
                expected: .string("hello")
            ),
            idempotencyKey: UUID().uuidString,
            deadline: Date().addingTimeInterval(5)
        )
        let allowed = await driver.isAllowlisted(target: token, action: action)
        XCTAssertFalse(allowed)
    }
}

private actor FakeExecutor: ActionExecutor {
    private(set) var count = 0

    func executionCount() -> Int { count }

    func execute(_ action: ActionIntent, context: ExecutionContext) async throws -> ActionDispatchResult {
        try await context.cancellation.check()
        count += 1
        return ActionDispatchResult(actionID: action.actionID, route: "fake", receipt: .bool(true))
    }
}

private actor SlowExecutor: ActionExecutor {
    private var count = 0

    func executionCount() -> Int { count }

    func execute(_ action: ActionIntent, context: ExecutionContext) async throws -> ActionDispatchResult {
        count += 1
        for _ in 0..<50 {
            try await Task.sleep(for: .milliseconds(5))
            try await context.cancellation.check()
        }
        return ActionDispatchResult(actionID: action.actionID, route: "slow", receipt: .bool(true))
    }
}

private struct FakeVerifier: ActionVerifier {
    let verified: Bool

    func verify(
        action: ActionIntent,
        dispatch: ActionDispatchResult,
        context: ExecutionContext
    ) async throws -> VerificationOutcome {
        try await context.cancellation.check()
        return VerificationOutcome(verified: verified, evidence: verified ? "exact state" : "missing")
    }
}
