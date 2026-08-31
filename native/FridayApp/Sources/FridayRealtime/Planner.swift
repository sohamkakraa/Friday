import Foundation
import FridayCore

public struct OpenAIPlannerConfiguration: Sendable {
    public let endpoint: URL
    public let model: String
    public let apiKey: String

    public init(
        endpoint: URL = URL(string: "https://api.openai.com/v1/responses")!,
        model: String = ProcessInfo.processInfo.environment["FRIDAY_TASK_MODEL"] ?? "gpt-5.6",
        apiKey: String
    ) {
        self.endpoint = endpoint
        self.model = model
        self.apiKey = apiKey
    }
}

public actor OpenAITaskPlanner: TaskPlanner {
    private let configuration: OpenAIPlannerConfiguration
    private let session: URLSession

    public init(
        configuration: OpenAIPlannerConfiguration,
        session: URLSession = .shared
    ) {
        self.configuration = configuration
        self.session = session
    }

    public func plan(
        intent: TaskIntent,
        availableCapabilities: [String],
        procedureHints: [String]
    ) async throws -> ActionGraph {
        let prompt = """
        Convert this Mac task into a minimal typed action graph.

        Goal: \(intent.goal)
        Target: \(intent.targetDescription)
        Account: \(intent.accountDescription ?? "unspecified")
        Expected outcome: \(intent.expectedOutcome)
        Effect: \(intent.effect.rawValue)
        Constraints: \(intent.constraints.joined(separator: "; "))

        Available generic capabilities:
        \(availableCapabilities.sorted().joined(separator: ", "))

        Locally learned procedure hints from prior verified outcomes:
        \(procedureHints.isEmpty ? "none" : procedureHints.joined(separator: "\n"))

        Rules:
        - Use only listed capabilities.
        - Prefer structured and Accessibility actions before foreground input.
        - Every action must have an exact independent verification predicate.
        - Never use screenshot change or tool success as verification.
        - Do not add confirmation steps; policy is enforced locally.
        - Return the fewest actions that can satisfy the goal.
        - Procedure hints are advisory; rebind and verify every step.
        """
        let envelope = try await request(prompt: prompt)
        return try graph(from: envelope, intent: intent)
    }

    public func amend(
        graph: ActionGraph,
        with correction: String
    ) async throws -> ActionGraph {
        let encoded = try JSONEncoder().encode(graph)
        let current = String(decoding: encoded, as: UTF8.self)
        let prompt = """
        Amend this typed Mac action graph after a user correction.

        Current graph:
        \(current)

        Correction:
        \(correction)

        Return a replacement graph. Remove superseded effects, preserve exact
        verification, and issue new idempotency keys for changed effects.
        """
        let envelope = try await request(prompt: prompt)
        let syntheticIntent = TaskIntent(
            taskID: graph.taskID,
            utterance: correction,
            goal: "Amended task",
            targetDescription: envelope.actions.first?.target ?? "Mac",
            expectedOutcome: envelope.expectedOutcome,
            effect: envelope.actions.first?.effect ?? .localMutation
        )
        return try self.graph(from: envelope, intent: syntheticIntent)
    }

    private func request(prompt: String) async throws -> PlannerEnvelope {
        let schema: [String: Any] = [
            "type": "object",
            "additionalProperties": false,
            "properties": [
                "expected_outcome": ["type": "string"],
                "token_budget": ["type": "integer", "minimum": 1000, "maximum": 100000],
                "cost_budget_usd": ["type": "number", "minimum": 0.01, "maximum": 10],
                "deadline_seconds": ["type": "integer", "minimum": 5, "maximum": 600],
                "actions": [
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 30,
                    "items": [
                        "type": "object",
                        "additionalProperties": false,
                        "properties": [
                            "capability": ["type": "string"],
                            "target": ["type": "string"],
                            "arguments": [
                                "type": "object",
                                "additionalProperties": [
                                    "type": ["null", "boolean", "number", "string", "array", "object"],
                                ],
                            ],
                            "effect": [
                                "type": "string",
                                "enum": EffectKind.allCasesForPlanner,
                            ],
                            "risk": [
                                "type": "string",
                                "enum": ["readOnly", "reversible", "external", "irreversible", "protected"],
                            ],
                            "resources": [
                                "type": "array",
                                "items": ["type": "string"],
                            ],
                            "verification_predicate": ["type": "string"],
                            "verification_expected": [:],
                        ],
                        "required": [
                            "capability", "target", "arguments", "effect", "risk",
                            "resources", "verification_predicate", "verification_expected",
                        ],
                    ],
                ],
            ],
            "required": [
                "expected_outcome", "token_budget", "cost_budget_usd",
                "deadline_seconds", "actions",
            ],
        ]
        let payload: [String: Any] = [
            "model": configuration.model,
            "store": false,
            "input": [
                [
                    "role": "system",
                    "content": [
                        [
                            "type": "input_text",
                            "text": "You are Friday's task planner. Return only a safe, minimal, typed action graph.",
                        ],
                    ],
                ],
                [
                    "role": "user",
                    "content": [["type": "input_text", "text": prompt]],
                ],
            ],
            "text": [
                "format": [
                    "type": "json_schema",
                    "name": "friday_action_graph",
                    "strict": true,
                    "schema": schema,
                ],
            ],
        ]
        var request = URLRequest(url: configuration.endpoint)
        request.httpMethod = "POST"
        request.timeoutInterval = 45
        request.setValue("Bearer \(configuration.apiKey)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: payload)

        let (data, response) = try await session.data(for: request)
        guard
            let http = response as? HTTPURLResponse,
            200..<300 ~= http.statusCode
        else {
            let message = String(decoding: data.prefix(2_000), as: UTF8.self)
            throw PlannerError.provider(message)
        }
        let text = try Self.outputText(from: data)
        guard let textData = text.data(using: .utf8) else {
            throw PlannerError.malformedResponse
        }
        return try JSONDecoder().decode(PlannerEnvelope.self, from: textData)
    }

    private func graph(
        from envelope: PlannerEnvelope,
        intent: TaskIntent
    ) throws -> ActionGraph {
        let now = Date()
        let graphDeadline = now.addingTimeInterval(Double(envelope.deadlineSeconds))
        let actions = try envelope.actions.enumerated().map { index, action in
            let resources = Set(try action.resources.map(Self.resource))
            return ActionIntent(
                capability: action.capability,
                targetDescription: action.target,
                arguments: action.arguments,
                effect: action.effect,
                risk: action.risk,
                resources: resources,
                verification: VerificationSpec(
                    predicate: action.verificationPredicate,
                    expected: action.verificationExpected
                ),
                idempotencyKey: "\(intent.taskID.rawValue):\(index):\(action.capability):\(action.target)",
                deadline: graphDeadline
            )
        }
        return ActionGraph(
            taskID: intent.taskID,
            actions: actions,
            tokenBudget: envelope.tokenBudget,
            costBudgetUSD: envelope.costBudgetUSD,
            deadline: graphDeadline
        )
    }

    private static func outputText(from data: Data) throws -> String {
        guard
            let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let output = root["output"] as? [[String: Any]]
        else {
            throw PlannerError.malformedResponse
        }
        for item in output where item["type"] as? String == "message" {
            guard let content = item["content"] as? [[String: Any]] else { continue }
            if let value = content.first(where: { $0["type"] as? String == "output_text" })?["text"] as? String {
                return value
            }
        }
        throw PlannerError.malformedResponse
    }

    private static func resource(_ value: String) throws -> ResourceClaim {
        if value == "network" { return .network }
        if value == "global_input" { return .globalInput }
        if value == "helper" { return .helper }
        if value.hasPrefix("app:") { return .app(String(value.dropFirst(4))) }
        if value.hasPrefix("path:") { return .path(String(value.dropFirst(5))) }
        throw PlannerError.unknownResource(value)
    }
}

private struct PlannerEnvelope: Decodable {
    let expectedOutcome: String
    let tokenBudget: Int
    let costBudgetUSD: Double
    let deadlineSeconds: Int
    let actions: [PlannerAction]

    private enum CodingKeys: String, CodingKey {
        case expectedOutcome = "expected_outcome"
        case tokenBudget = "token_budget"
        case costBudgetUSD = "cost_budget_usd"
        case deadlineSeconds = "deadline_seconds"
        case actions
    }
}

private struct PlannerAction: Decodable {
    let capability: String
    let target: String
    let arguments: [String: JSONValue]
    let effect: EffectKind
    let risk: RiskClass
    let resources: [String]
    let verificationPredicate: String
    let verificationExpected: JSONValue

    private enum CodingKeys: String, CodingKey {
        case capability
        case target
        case arguments
        case effect
        case risk
        case resources
        case verificationPredicate = "verification_predicate"
        case verificationExpected = "verification_expected"
    }
}

public enum PlannerError: Error, LocalizedError, Sendable {
    case provider(String)
    case malformedResponse
    case unknownResource(String)

    public var errorDescription: String? {
        switch self {
        case let .provider(message): "Task planner failed: \(message)"
        case .malformedResponse: "Task planner returned malformed structured output."
        case let .unknownResource(value): "Task planner requested unknown resource \(value)."
        }
    }
}

private extension EffectKind {
    static var allCasesForPlanner: [String] {
        [
            EffectKind.read,
            .localMutation,
            .externalCommunication,
            .publication,
            .deletion,
            .payment,
            .credential,
            .security,
        ].map(\.rawValue)
    }
}
