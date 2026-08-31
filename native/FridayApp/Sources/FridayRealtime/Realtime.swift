import Foundation
import FridayCore

public struct RealtimeConfiguration: Sendable {
    public let endpoint: URL
    public let model: String
    public let apiKey: String
    public let instructions: String

    public init(
        endpoint: URL = URL(string: "wss://api.openai.com/v1/realtime")!,
        model: String = "gpt-realtime",
        apiKey: String,
        instructions: String
    ) {
        self.endpoint = endpoint
        self.model = model
        self.apiKey = apiKey
        self.instructions = instructions
    }
}

public struct RealtimeEvent: Sendable, Equatable {
    public let type: String
    public let responseID: String?
    public let itemID: String?
    public let callID: String?
    public let functionName: String?
    public let functionArguments: String?
    public let turnID: TurnID?
    public let transcriptDelta: String?
    public let audioBase64: String?
    public let rawJSON: Data

    public init(
        type: String,
        responseID: String? = nil,
        itemID: String? = nil,
        callID: String? = nil,
        functionName: String? = nil,
        functionArguments: String? = nil,
        turnID: TurnID? = nil,
        transcriptDelta: String? = nil,
        audioBase64: String? = nil,
        rawJSON: Data
    ) {
        self.type = type
        self.responseID = responseID
        self.itemID = itemID
        self.callID = callID
        self.functionName = functionName
        self.functionArguments = functionArguments
        self.turnID = turnID
        self.transcriptDelta = transcriptDelta
        self.audioBase64 = audioBase64
        self.rawJSON = rawJSON
    }
}

public enum RealtimeTransportError: Error, LocalizedError, Sendable {
    case notConnected
    case malformedEvent
    case server(String)

    public var errorDescription: String? {
        switch self {
        case .notConnected: "Realtime transport is not connected."
        case .malformedEvent: "Realtime returned a malformed event."
        case let .server(message): message
        }
    }
}

public actor RealtimeWriter {
    private var task: URLSessionWebSocketTask?

    public init() {}

    func attach(_ task: URLSessionWebSocketTask) {
        self.task = task
    }

    func detach() {
        task = nil
    }

    public func send(_ object: [String: AnySendable]) async throws {
        guard let task else { throw RealtimeTransportError.notConnected }
        let json = object.mapValues(\.value)
        let data = try JSONSerialization.data(withJSONObject: json)
        guard let text = String(data: data, encoding: .utf8) else {
            throw RealtimeTransportError.malformedEvent
        }
        try await task.send(.string(text))
    }

    public func sendRaw(_ data: Data) async throws {
        guard let task else { throw RealtimeTransportError.notConnected }
        guard let text = String(data: data, encoding: .utf8) else {
            throw RealtimeTransportError.malformedEvent
        }
        try await task.send(.string(text))
    }
}

public struct AnySendable: @unchecked Sendable {
    public let value: Any
    public init(_ value: Any) { self.value = value }
}

public actor RealtimeReader {
    private var task: URLSessionWebSocketTask?

    public init() {}

    func attach(_ task: URLSessionWebSocketTask) {
        self.task = task
    }

    func detach() {
        task = nil
    }

    public func events() -> AsyncThrowingStream<RealtimeEvent, Error> {
        AsyncThrowingStream { continuation in
            Task {
                do {
                    guard let task else {
                        throw RealtimeTransportError.notConnected
                    }
                    while !Task.isCancelled {
                        let message = try await task.receive()
                        let data: Data
                        switch message {
                        case let .string(text):
                            guard let encoded = text.data(using: .utf8) else {
                                throw RealtimeTransportError.malformedEvent
                            }
                            data = encoded
                        case let .data(value):
                            data = value
                        @unknown default:
                            throw RealtimeTransportError.malformedEvent
                        }
                        let event = try Self.decode(data)
                        continuation.yield(event)
                    }
                    continuation.finish()
                } catch is CancellationError {
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
        }
    }

    static func decode(_ data: Data) throws -> RealtimeEvent {
        guard
            let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let type = object["type"] as? String
        else {
            throw RealtimeTransportError.malformedEvent
        }
        if type == "error" {
            let detail = object["error"] as? [String: Any]
            let message = detail?["message"] as? String ?? "Realtime server error."
            throw RealtimeTransportError.server(message)
        }
        let response = object["response"] as? [String: Any]
        let item = object["item"] as? [String: Any]
        let metadata = response?["metadata"] as? [String: Any]
        return RealtimeEvent(
            type: type,
            responseID: object["response_id"] as? String ?? response?["id"] as? String,
            itemID: object["item_id"] as? String ?? item?["id"] as? String,
            callID: object["call_id"] as? String ?? item?["call_id"] as? String,
            functionName: object["name"] as? String ?? item?["name"] as? String,
            functionArguments: object["arguments"] as? String ?? item?["arguments"] as? String,
            turnID: (metadata?["turn_id"] as? String).map { TurnID(rawValue: $0) },
            transcriptDelta: object["delta"] as? String ?? object["transcript"] as? String,
            audioBase64: type.contains("audio.delta") ? object["delta"] as? String : nil,
            rawJSON: data
        )
    }
}

public actor RealtimeTransport {
    public let reader: RealtimeReader
    public let writer: RealtimeWriter

    private var webSocket: URLSessionWebSocketTask?
    private var session: URLSession?
    private(set) public var connected = false

    public init(reader: RealtimeReader = RealtimeReader(), writer: RealtimeWriter = RealtimeWriter()) {
        self.reader = reader
        self.writer = writer
    }

    public func connect(_ configuration: RealtimeConfiguration) async throws {
        await disconnect()
        var components = URLComponents(url: configuration.endpoint, resolvingAgainstBaseURL: false)
        var query = components?.queryItems ?? []
        query.removeAll { $0.name == "model" }
        query.append(URLQueryItem(name: "model", value: configuration.model))
        components?.queryItems = query
        guard let url = components?.url else { throw RealtimeTransportError.notConnected }

        var request = URLRequest(url: url)
        request.timeoutInterval = 30
        request.setValue("Bearer \(configuration.apiKey)", forHTTPHeaderField: "Authorization")
        request.setValue("realtime=v1", forHTTPHeaderField: "OpenAI-Beta")

        let session = URLSession(configuration: .ephemeral)
        let socket = session.webSocketTask(with: request)
        self.session = session
        webSocket = socket
        await reader.attach(socket)
        await writer.attach(socket)
        socket.resume()
        connected = true

        try await sendSessionUpdate(instructions: configuration.instructions)
    }

    public func disconnect() async {
        connected = false
        webSocket?.cancel(with: .goingAway, reason: nil)
        session?.invalidateAndCancel()
        webSocket = nil
        session = nil
        await reader.detach()
        await writer.detach()
    }

    public func appendAudio(_ pcm16: Data) async throws {
        try await writer.send([
            "type": AnySendable("input_audio_buffer.append"),
            "audio": AnySendable(pcm16.base64EncodedString()),
        ])
    }

    public func commitAudio() async throws {
        try await writer.send([
            "type": AnySendable("input_audio_buffer.commit"),
        ])
    }

    public func cancelResponse() async throws {
        try await writer.send([
            "type": AnySendable("response.cancel"),
        ])
    }

    public func createResponse(turnID: TurnID, instructions: String? = nil) async throws {
        var response: [String: Any] = [
            "metadata": ["turn_id": turnID.rawValue],
        ]
        if let instructions {
            response["instructions"] = instructions
        }
        try await writer.send([
            "type": AnySendable("response.create"),
            "response": AnySendable(response),
        ])
    }

    public func sendFunctionResult(
        callID: String,
        output: String
    ) async throws {
        try await writer.send([
            "type": AnySendable("conversation.item.create"),
            "item": AnySendable([
                "type": "function_call_output",
                "call_id": callID,
                "output": output,
            ]),
        ])
    }

    private func sendSessionUpdate(instructions: String) async throws {
        try await writer.send([
            "type": AnySendable("session.update"),
            "session": AnySendable([
                "type": "realtime",
                "instructions": instructions,
                "audio": [
                    "input": [
                        "format": ["type": "audio/pcm", "rate": 24_000],
                        "turn_detection": ["type": "semantic_vad", "create_response": false],
                    ],
                    "output": [
                        "format": ["type": "audio/pcm", "rate": 24_000],
                    ],
                ],
                "tools": [
                    [
                        "type": "function",
                        "name": "submit_task",
                        "description": "Submit a general Mac task after resolving only material ambiguity. The user's direct command authorizes its stated reversible external effect.",
                        "parameters": [
                            "type": "object",
                            "additionalProperties": false,
                            "properties": [
                                "utterance": ["type": "string"],
                                "goal": ["type": "string"],
                                "target_description": ["type": "string"],
                                "account_description": ["type": ["string", "null"]],
                                "expected_outcome": ["type": "string"],
                                "effect": [
                                    "type": "string",
                                    "enum": [
                                        "read", "localMutation", "externalCommunication",
                                        "publication", "deletion", "payment", "credential", "security",
                                    ],
                                ],
                                "constraints": [
                                    "type": "array",
                                    "items": ["type": "string"],
                                ],
                            ],
                            "required": [
                                "utterance", "goal", "target_description",
                                "account_description", "expected_outcome", "effect", "constraints",
                            ],
                        ],
                    ],
                    [
                        "type": "function",
                        "name": "amend_task",
                        "description": "Amend the active Mac task after a correction. Do not use for questions or stop.",
                        "parameters": [
                            "type": "object",
                            "additionalProperties": false,
                            "properties": [
                                "correction": ["type": "string"],
                            ],
                            "required": ["correction"],
                        ],
                    ],
                ],
                "tool_choice": "auto",
            ]),
        ])
    }
}

public actor TurnBindingRegistry {
    private var responseToTurn: [String: TurnID] = [:]
    private var activeTurns: Set<TurnID> = []

    public init() {}

    public func start(_ turnID: TurnID) {
        activeTurns.insert(turnID)
    }

    public func bind(responseID: String, to turnID: TurnID) -> Bool {
        guard activeTurns.contains(turnID), responseToTurn[responseID] == nil else {
            return false
        }
        responseToTurn[responseID] = turnID
        return true
    }

    public func accepts(responseID: String, turnID: TurnID) -> Bool {
        activeTurns.contains(turnID) && responseToTurn[responseID] == turnID
    }

    public func turn(for responseID: String) -> TurnID? {
        guard let turnID = responseToTurn[responseID], activeTurns.contains(turnID) else {
            return nil
        }
        return turnID
    }

    public func invalidate(_ turnID: TurnID) {
        activeTurns.remove(turnID)
        responseToTurn = responseToTurn.filter { $0.value != turnID }
    }
}
