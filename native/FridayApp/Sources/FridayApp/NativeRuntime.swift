import AppKit
import Foundation
import FridayAutomation
import FridayCore
import FridayPersistence
import FridayRealtime
import FridayVoice

actor NativeRuntime {
    private let state: AppStateStore
    private let voice: VoiceSession
    private let transport: RealtimeTransport
    private let bindings: TurnBindingRegistry
    private let capabilities: NativeCapabilityBroker
    private let planner: OpenAITaskPlanner
    private let taskEngine: TaskEngine
    private let history: EncryptedHistoryStore
    private let miner: ProcedureMiner
    private let apiKey: String

    private var voiceTask: Task<Void, Never>?
    private var realtimeTask: Task<Void, Never>?
    private var taskEventTask: Task<Void, Never>?
    private var activeTaskRun: Task<Void, Never>?
    private var activeIntent: TaskIntent?
    private var activeGraph: ActionGraph?
    private var activeCallID: String?
    private var activeTurns: Set<TurnID> = []
    private var transcripts: [String: String] = [:]
    private var started = false

    init(state: AppStateStore, apiKey: String) throws {
        self.state = state
        self.apiKey = apiKey
        voice = VoiceSession()
        transport = RealtimeTransport()
        bindings = TurnBindingRegistry()
        history = try EncryptedHistoryStore()
        miner = ProcedureMiner(store: history)

        let stateSink = state
        let privateDriver: any PrivateBackgroundDriver
        if
            ProcessInfo.processInfo.environment["FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER"] == "1",
            let helperPath = Self.privateHelperPath(),
            let allowlistPath = ProcessInfo.processInfo.environment["FRIDAY_PRIVATE_DRIVER_ALLOWLIST"],
            let data = try? Data(contentsOf: URL(fileURLWithPath: allowlistPath)),
            let rules = try? JSONDecoder().decode([PrivateDriverRule].self, from: data)
        {
            privateDriver = AllowlistedPrivateBackgroundDriver(
                executable: helperPath,
                rules: rules,
                enabled: true
            )
        } else {
            privateDriver = DisabledPrivateBackgroundDriver()
        }
        let control = ControlBroker(privateDriver: privateDriver) { status, seconds in
            if let seconds {
                await stateSink.send(.takeoverCountdown(seconds))
            } else {
                await stateSink.send(.foregroundControl(status == "controlling" ? "Controlling Mac" : status))
            }
        }
        let broker = NativeCapabilityBroker(control: control)
        capabilities = broker
        taskEngine = TaskEngine(executor: broker, verifier: broker)
        planner = OpenAITaskPlanner(
            configuration: OpenAIPlannerConfiguration(apiKey: apiKey)
        )
    }

    func start() async {
        guard !started else { return }
        started = true
        do {
            try await transport.connect(
                RealtimeConfiguration(
                    apiKey: apiKey,
                    instructions: Self.voiceInstructions
                )
            )
        } catch {
            await state.send(.disconnected(error.localizedDescription))
            started = false
            return
        }

        await state.send(.reconnected)
        voiceTask = Task { [weak self] in await self?.consumeVoice() }
        realtimeTask = Task { [weak self] in await self?.consumeRealtime() }
        taskEventTask = Task { [weak self] in await self?.consumeTaskEvents() }
        await voice.start()
    }

    func stop() async {
        await state.send(.stopping)
        let run = activeTaskRun
        run?.cancel()
        activeTaskRun = nil
        await taskEngine.stop(reason: "Stopped by user.")
        await capabilities.cancelAll()
        if let run {
            await run.value
        }
        await voice.stopPlayback()
        await voice.cancelCurrentTurn()
        try? await transport.cancelResponse()
        for turnID in activeTurns {
            await bindings.invalidate(turnID)
        }
        activeTurns.removeAll()
        activeIntent = nil
        activeGraph = nil
        activeCallID = nil
        await state.send(.stopped)
    }

    func shutdown() async {
        await stop()
        voiceTask?.cancel()
        realtimeTask?.cancel()
        taskEventTask?.cancel()
        await voice.stop()
        await transport.disconnect()
        started = false
    }

    func resolveApproval(_ id: AuthorizationID, approved: Bool) async {
        await taskEngine.resolveApproval(id, approved: approved)
        if approved {
            await state.send(.approvalResolved(id))
        } else {
            await state.send(.blocked("Action denied. Nothing changed."))
        }
    }

    func reviewData() async -> (history: [HistoryEnvelope], procedures: [ProcedureRecord]) {
        let events = (try? await history.recent(limit: 250)) ?? []
        let procedures = (try? await history.procedures()) ?? []
        return (events, procedures)
    }

    func deleteHistory(olderThan date: Date?) async {
        try? await history.deleteHistory(olderThan: date)
    }

    private func consumeVoice() async {
        let events = await voice.events()
        for await event in events {
            guard !Task.isCancelled else { return }
            switch event {
            case .wakeWordReady:
                await persist(kind: .diagnostic, text: "wake-word-ready")

            case let .activated(turnID, source):
                if activeIntent != nil {
                    await taskEngine.pause()
                }
                activeTurns.insert(turnID)
                await bindings.start(turnID)
                await state.send(.activationStarted(turnID, source))

            case let .audio(turnID, data):
                guard activeTurns.contains(turnID) else { continue }
                do {
                    try await transport.appendAudio(data)
                } catch {
                    await state.send(.disconnected(error.localizedDescription))
                }

            case let .level(turnID, level):
                guard activeTurns.contains(turnID) else { continue }
                await state.send(.audioLevel(level))

            case let .sealed(turnID):
                guard activeTurns.contains(turnID) else { continue }
                await state.send(.utteranceSealed(turnID))
                do {
                    try await transport.commitAudio()
                    try await transport.createResponse(turnID: turnID)
                } catch {
                    await state.send(.blocked(error.localizedDescription))
                }

            case let .pushToTalkUnavailable(message), let .failed(message):
                await persist(kind: .diagnostic, text: message)
                if case .failed = event {
                    await state.send(.blocked(message))
                }
            }
        }
    }

    private func consumeRealtime() async {
        do {
            let events = await transport.reader.events()
            for try await event in events {
                guard !Task.isCancelled else { return }
                await handle(event)
            }
        } catch {
            await state.send(.disconnected(error.localizedDescription))
        }
    }

    private func handle(_ event: RealtimeEvent) async {
        if event.type == "response.created",
           let responseID = event.responseID,
           let turnID = event.turnID
        {
            _ = await bindings.bind(responseID: responseID, to: turnID)
            return
        }

        if event.type.contains("input_audio_transcription") {
            let key = event.itemID ?? event.responseID ?? "input"
            if event.type.hasSuffix(".delta"), let delta = event.transcriptDelta {
                transcripts[key, default: ""] += delta
            } else if event.type.hasSuffix(".completed") {
                let transcript = event.transcriptDelta ?? transcripts.removeValue(forKey: key) ?? ""
                await persist(kind: .transcript, text: transcript)
                if activeIntent != nil {
                    await handleInterruption(transcript)
                }
            }
            return
        }

        if event.type.contains("audio_transcript") || event.type.contains("output_text") {
            let key = event.itemID ?? event.responseID ?? "assistant"
            if event.type.hasSuffix(".delta"), let delta = event.transcriptDelta {
                transcripts[key, default: ""] += delta
            } else if event.type.hasSuffix(".done") {
                let transcript = event.transcriptDelta ?? transcripts.removeValue(forKey: key) ?? ""
                await persist(kind: .transcript, text: transcript)
            }
        }

        if event.type.contains("audio.delta"),
           let responseID = event.responseID,
           let turnID = await bindings.turn(for: responseID),
           await bindings.accepts(responseID: responseID, turnID: turnID),
           let encoded = event.audioBase64,
           let data = Data(base64Encoded: encoded)
        {
            await state.send(.assistantSpeaking("Speaking"))
            try? await voice.playPCM24k(data)
            return
        }

        if event.type == "response.function_call_arguments.done",
           let callID = event.callID,
           let name = event.functionName,
           let arguments = event.functionArguments
        {
            let turnID: TurnID?
            if let responseID = event.responseID {
                turnID = await bindings.turn(for: responseID)
            } else {
                turnID = await state.current().activeTurnID
            }
            await handleFunction(name: name, callID: callID, arguments: arguments, turnID: turnID)
            return
        }

        if event.type == "response.done", activeIntent == nil {
            await state.send(.conversationCompleted)
        }
    }

    private func handleFunction(
        name: String,
        callID: String,
        arguments: String,
        turnID: TurnID?
    ) async {
        guard let data = arguments.data(using: .utf8) else { return }
        switch name {
        case "submit_task":
            do {
                let request = try JSONDecoder().decode(TaskSubmission.self, from: data)
                let intent = request.intent
                activeIntent = intent
                activeCallID = callID
                activeTaskRun?.cancel()
                activeTaskRun = Task { [weak self] in
                    await self?.execute(intent: intent, callID: callID, turnID: turnID)
                }
            } catch {
                await sendToolFailure(callID: callID, turnID: turnID, error: error)
            }

        case "amend_task":
            do {
                let request = try JSONDecoder().decode(TaskAmendment.self, from: data)
                await applyCorrection(request.correction, turnID: turnID)
                try await transport.sendFunctionResult(callID: callID, output: "Task correction applied.")
            } catch {
                await sendToolFailure(callID: callID, turnID: turnID, error: error)
            }

        default:
            await sendToolFailure(
                callID: callID,
                turnID: turnID,
                error: PlannerError.malformedResponse
            )
        }
    }

    private func execute(intent: TaskIntent, callID: String, turnID: TurnID?) async {
        do {
            let available = await capabilities.availableCapabilities()
            let hints = await procedureHints(for: intent)
            let graph = try await planner.plan(
                intent: intent,
                availableCapabilities: available,
                procedureHints: hints
            )
            activeGraph = graph
            await state.send(
                .taskStarted(
                    TaskProgress(
                        taskID: intent.taskID,
                        title: intent.goal,
                        totalSteps: graph.actions.count
                    )
                )
            )
            _ = try await taskEngine.run(intent: intent, graph: graph)
            await recordProcedure(intent: intent, graph: graph)
            await persist(kind: .outcome, text: intent.expectedOutcome, taskID: intent.taskID)
            try await transport.sendFunctionResult(
                callID: callID,
                output: "Task completed and independently verified: \(intent.expectedOutcome)"
            )
            if let turnID {
                try await transport.createResponse(
                    turnID: turnID,
                    instructions: "Report the verified result in one short sentence. Do not narrate steps."
                )
            }
            await state.send(.verifiedResult(intent.expectedOutcome))
            activeIntent = nil
            activeGraph = nil
            activeCallID = nil
        } catch is CancellationError {
            await persist(kind: .outcome, text: "cancelled", taskID: intent.taskID)
        } catch {
            await persist(kind: .outcome, text: "failed:\(error.localizedDescription)", taskID: intent.taskID)
            await sendToolFailure(callID: callID, turnID: turnID, error: error)
            await state.send(.blocked(error.localizedDescription))
            activeIntent = nil
            activeGraph = nil
            activeCallID = nil
        }
    }

    private func consumeTaskEvents() async {
        let events = await taskEngine.events()
        for await event in events {
            guard !Task.isCancelled else { return }
            switch event {
            case let .runStarted(_, taskID, total):
                let title = activeIntent?.goal ?? "Working"
                await state.send(
                    .taskStarted(
                        TaskProgress(taskID: taskID, title: title, totalSteps: total)
                    )
                )
            case let .actionStarted(_, current, total):
                guard var progress = await state.current().activeTask else { continue }
                progress.completedSteps = current - 1
                progress.totalSteps = total
                await state.send(.taskProgress(progress))
            case let .actionVerified(_, evidence):
                guard var progress = await state.current().activeTask else { continue }
                progress.completedSteps += 1
                await state.send(.taskProgress(progress))
                await persist(kind: .action, text: evidence, taskID: progress.taskID)
            case let .approvalRequired(scope):
                await state.send(
                    .approvalRequested(
                        ApprovalPrompt(
                            authorizationID: scope.authorizationID,
                            title: "Confirm protected action",
                            detail: "\(scope.effect.rawValue) on \(scope.targetDescription)",
                            expiresAt: scope.expiresAt
                        )
                    )
                )
            case let .runCompleted(_, result):
                await state.send(.assistantSpeaking(result))
            case let .runFailed(_, error):
                await state.send(.blocked(error))
            case let .runCancelled(_, reason):
                await state.send(.blocked(reason))
            }
        }
    }

    private func handleInterruption(_ transcript: String) async {
        switch InterruptionClassifier.classify(transcript) {
        case .stop:
            await stop()
        case .correction:
            await applyCorrection(transcript, turnID: await state.current().activeTurnID)
        case .question:
            await taskEngine.resume()
            if let turnID = await state.current().activeTurnID {
                try? await transport.createResponse(
                    turnID: turnID,
                    instructions: "Answer the user's question briefly without cancelling the active task."
                )
            }
        }
    }

    private func applyCorrection(_ correction: String, turnID: TurnID?) async {
        guard let intent = activeIntent, let graph = activeGraph else {
            await taskEngine.resume()
            return
        }
        activeTaskRun?.cancel()
        await taskEngine.stop(reason: "Superseded by user correction.")
        do {
            let amended = try await planner.amend(graph: graph, with: correction)
            var corrected = intent
            corrected.utterance = correction
            activeIntent = corrected
            activeGraph = amended
            await persist(kind: .correction, text: correction, taskID: intent.taskID)
            let callID = activeCallID ?? "correction-\(UUID().uuidString)"
            activeTaskRun = Task { [weak self] in
                await self?.runAmended(corrected, graph: amended, callID: callID, turnID: turnID)
            }
        } catch {
            await state.send(.blocked("Correction could not be applied: \(error.localizedDescription)"))
        }
    }

    private func runAmended(
        _ intent: TaskIntent,
        graph: ActionGraph,
        callID: String,
        turnID: TurnID?
    ) async {
        do {
            _ = try await taskEngine.run(intent: intent, graph: graph)
            try await transport.sendFunctionResult(
                callID: callID,
                output: "Corrected task completed and independently verified: \(intent.expectedOutcome)"
            )
            if let turnID {
                try await transport.createResponse(
                    turnID: turnID,
                    instructions: "Report the corrected verified result in one short sentence."
                )
            }
            await state.send(.verifiedResult(intent.expectedOutcome))
            activeIntent = nil
            activeGraph = nil
        } catch {
            await state.send(.blocked(error.localizedDescription))
        }
    }

    private func sendToolFailure(
        callID: String,
        turnID: TurnID?,
        error: Error
    ) async {
        try? await transport.sendFunctionResult(
            callID: callID,
            output: "Task failed without a verified effect: \(error.localizedDescription)"
        )
        if let turnID {
            try? await transport.createResponse(
                turnID: turnID,
                instructions: "State the precise blocker in one sentence. Do not suggest a nonexistent Slack CLI."
            )
        }
    }

    private func persist(
        kind: HistoryKind,
        text: String,
        taskID: TaskID? = nil,
        turnID: TurnID? = nil
    ) async {
        guard !text.isEmpty else { return }
        let envelope = HistoryEnvelope(
            taskID: taskID,
            turnID: turnID,
            kind: kind,
            payload: Data(text.utf8)
        )
        try? await history.append(envelope)
    }

    private func procedureHints(for intent: TaskIntent) async -> [String] {
        let target = intent.targetDescription.lowercased()
        let values = (try? await history.procedures()) ?? []
        return values
            .filter {
                $0.status == .tested || $0.status == .trusted
            }
            .filter {
                $0.name.lowercased().contains(target)
                    || $0.appBundleID.lowercased().contains(target)
                    || target.contains($0.appBundleID.lowercased())
            }
            .prefix(3)
            .compactMap { record in
                guard let template = String(data: record.encryptedTemplate, encoding: .utf8) else {
                    return nil
                }
                return "procedure_id=\(record.procedureID.rawValue) status=\(record.status.rawValue) template=\(template)"
            }
    }

    private func recordProcedure(intent: TaskIntent, graph: ActionGraph) async {
        guard ![EffectKind.credential, .payment, .security].contains(intent.effect) else {
            return
        }
        let appValue: String = graph.actions.lazy.compactMap { action in
            guard case let .string(value)? = action.arguments["app"] else { return nil }
            return value
        }.first ?? intent.targetDescription
        let running = NSWorkspace.shared.runningApplications.first {
            $0.bundleIdentifier == appValue
                || $0.localizedName?.localizedCaseInsensitiveContains(appValue) == true
        }
        let bundleID = running?.bundleIdentifier ?? appValue
        let appVersion = running?.bundleURL
            .flatMap { Bundle(url: $0) }
            .flatMap { $0.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String }
            ?? "unknown"
        let fingerprint = graph.actions.map {
            "\($0.capability):\($0.targetDescription):\($0.verification.predicate)"
        }.joined(separator: "|")
        let templateObject: [[String: Any]] = graph.actions.map { action in
            let arguments = action.arguments.reduce(into: [String: JSONValue]()) {
                result, entry in
                let sensitive = ["password", "secret", "token", "credential", "api_key"]
                    .contains { entry.key.lowercased().contains($0) }
                result[entry.key] = sensitive
                    ? .string("[redacted]")
                    : Self.redacted(entry.value)
            }
            let encodedArguments = (try? JSONEncoder().encode(arguments))
                .flatMap { try? JSONSerialization.jsonObject(with: $0) }
                ?? [:]
            return [
                "capability": action.capability,
                "target": action.targetDescription,
                "arguments": encodedArguments,
                "verification": action.verification.predicate,
            ]
        }
        guard
            JSONSerialization.isValidJSONObject(templateObject),
            let template = try? JSONSerialization.data(
                withJSONObject: templateObject,
                options: [.sortedKeys]
            )
        else { return }
        _ = try? await miner.recordSuccess(
            name: intent.goal,
            bundleID: bundleID,
            appVersion: appVersion,
            macOSVersion: ProcessInfo.processInfo.operatingSystemVersionString,
            fingerprint: fingerprint,
            template: template
        )
    }

    private static func redacted(_ value: JSONValue) -> JSONValue {
        switch value {
        case let .object(object):
            return .object(
                object.reduce(into: [String: JSONValue]()) { result, entry in
                    let sensitive = ["password", "secret", "token", "credential", "api_key"]
                        .contains { entry.key.lowercased().contains($0) }
                    result[entry.key] = sensitive
                        ? .string("[redacted]")
                        : redacted(entry.value)
                }
            )
        case let .array(values):
            return .array(values.map(redacted))
        case .null, .bool, .number, .string:
            return value
        }
    }

    private static let voiceInstructions = """
    You are Friday, a concise general voice assistant for one personal Mac.
    Ask one brief clarification only when target, account, recipient, or content
    is materially ambiguous. For an actionable Mac request, call submit_task.
    The user's command itself authorizes its stated reversible external effect;
    never request redundant confirmation. The native policy engine separately
    gates irreversible, credential, payment, and security actions. Do not expose
    tool names, plans, token costs, or implementation detail. During execution,
    remain silent unless asked a question. After a tool result, say only the
    verified outcome or precise blocker.
    """

    private static func privateHelperPath() -> URL? {
        if
            let configured = ProcessInfo.processInfo.environment["FRIDAY_COMPUTER_HELPER_PATH"],
            FileManager.default.isExecutableFile(atPath: configured)
        {
            return URL(fileURLWithPath: configured)
        }
        let packaged = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Resources/FridayComputerHelper.app/Contents/MacOS/FridayComputerHelper")
        return FileManager.default.isExecutableFile(atPath: packaged.path) ? packaged : nil
    }
}

private struct TaskSubmission: Decodable {
    let utterance: String
    let goal: String
    let targetDescription: String
    let accountDescription: String?
    let expectedOutcome: String
    let effect: EffectKind
    let constraints: [String]

    private enum CodingKeys: String, CodingKey {
        case utterance
        case goal
        case targetDescription = "target_description"
        case accountDescription = "account_description"
        case expectedOutcome = "expected_outcome"
        case effect
        case constraints
    }

    var intent: TaskIntent {
        TaskIntent(
            utterance: utterance,
            goal: goal,
            targetDescription: targetDescription,
            accountDescription: accountDescription,
            expectedOutcome: expectedOutcome,
            effect: effect,
            constraints: constraints
        )
    }
}

private struct TaskAmendment: Decodable {
    let correction: String
}
