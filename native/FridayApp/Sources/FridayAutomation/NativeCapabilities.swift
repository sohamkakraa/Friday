import AppKit
import Foundation
import FridayCore

public actor NativeProcessSupervisor {
    private var processes: [ActionID: Process] = [:]

    public init() {}

    public func run(
        actionID: ActionID,
        command: String,
        timeout: Duration = .seconds(30),
        maxOutputBytes: Int = 128_000
    ) async throws -> (exitCode: Int32, stdout: Data, stderr: Data) {
        let process = Process()
        let stdout = Pipe()
        let stderr = Pipe()
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = ["-lc", command]
        process.standardOutput = stdout
        process.standardError = stderr
        process.environment = Self.sanitizedEnvironment()
        processes[actionID] = process

        return try await withTaskCancellationHandler {
            try process.run()
            return try await withThrowingTaskGroup(
                of: (Int32, Data, Data).self
            ) { group in
                group.addTask {
                    await withCheckedContinuation { continuation in
                        process.terminationHandler = { value in
                            continuation.resume(
                                returning: (
                                    value.terminationStatus,
                                    stdout.fileHandleForReading.readDataToEndOfFile(),
                                    stderr.fileHandleForReading.readDataToEndOfFile()
                                )
                            )
                        }
                    }
                }
                group.addTask {
                    try await Task.sleep(for: timeout)
                    throw ProcessError.timedOut
                }
                guard let result = try await group.next() else {
                    throw ProcessError.failedToStart
                }
                group.cancelAll()
                if process.isRunning { process.terminate() }
                processes.removeValue(forKey: actionID)
                return (
                    result.0,
                    Data(result.1.prefix(maxOutputBytes)),
                    Data(result.2.prefix(maxOutputBytes))
                )
            }
        } onCancel: {
            Task { await self.cancel(actionID) }
        }
    }

    public func cancel(_ actionID: ActionID) {
        if let process = processes.removeValue(forKey: actionID), process.isRunning {
            process.interrupt()
            process.terminate()
        }
    }

    public func cancelAll() {
        let active = processes.values
        processes.removeAll()
        for process in active where process.isRunning {
            process.interrupt()
            process.terminate()
        }
    }

    private static func sanitizedEnvironment() -> [String: String] {
        let source = ProcessInfo.processInfo.environment
        let allowed = ["HOME", "LANG", "LC_ALL", "SHELL", "TMPDIR", "USER"]
        var result = source.filter { allowed.contains($0.key) }
        result["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
        return result
    }
}

public enum ProcessError: Error, LocalizedError, Sendable {
    case timedOut
    case failedToStart

    public var errorDescription: String? {
        switch self {
        case .timedOut: "The command exceeded its deadline and was terminated."
        case .failedToStart: "The command could not be started."
        }
    }
}

private struct NativeReceipt: Sendable {
    let actionID: ActionID
    let capability: String
    let value: JSONValue
    let target: String
}

public actor NativeCapabilityBroker: ActionExecutor, ActionVerifier {
    private let control: ControlBroker
    private let processes: NativeProcessSupervisor
    private var receipts: [ActionID: NativeReceipt] = [:]

    public init(
        control: ControlBroker = ControlBroker(),
        processes: NativeProcessSupervisor = NativeProcessSupervisor()
    ) {
        self.control = control
        self.processes = processes
    }

    public func availableCapabilities() async -> [String] {
        await control.availableCapabilities() + [
            "get_current_datetime",
            "read_file",
            "write_file",
            "list_files",
            "run_shell_command",
            "get_clipboard",
            "set_clipboard",
            "open_url",
            "fetch_url",
        ]
    }

    public func execute(
        _ action: ActionIntent,
        context: ExecutionContext
    ) async throws -> ActionDispatchResult {
        try await context.cancellation.check()
        if await control.availableCapabilities().contains(action.capability) {
            return try await control.execute(action, context: context)
        }

        let value: JSONValue
        switch action.capability {
        case "get_current_datetime":
            value = .string(ISO8601DateFormatter().string(from: Date()))

        case "read_file":
            let url = try scopedFileURL(action.arguments.requiredString("path"), mutation: false)
            let data = try Data(contentsOf: url, options: [.mappedIfSafe])
            guard data.count <= 2_000_000 else {
                throw NativeCapabilityError.outputTooLarge
            }
            value = .string(String(decoding: data, as: UTF8.self))

        case "write_file":
            let url = try scopedFileURL(action.arguments.requiredString("path"), mutation: true)
            let content = try action.arguments.requiredString("content")
            guard content.utf8.count <= 2_000_000 else {
                throw NativeCapabilityError.outputTooLarge
            }
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            let temporary = url.deletingLastPathComponent()
                .appendingPathComponent(".friday-\(UUID().uuidString).tmp")
            try Data(content.utf8).write(to: temporary, options: [.atomic])
            if FileManager.default.fileExists(atPath: url.path) {
                _ = try FileManager.default.replaceItemAt(url, withItemAt: temporary)
            } else {
                try FileManager.default.moveItem(at: temporary, to: url)
            }
            value = .string(url.path)

        case "list_files":
            let url = try scopedFileURL(action.arguments.requiredString("path"), mutation: false)
            let names = try FileManager.default.contentsOfDirectory(
                at: url,
                includingPropertiesForKeys: [.isDirectoryKey],
                options: [.skipsHiddenFiles]
            )
            value = .array(names.prefix(2_000).map { .string($0.lastPathComponent) })

        case "run_shell_command":
            let command = try action.arguments.requiredString("command")
            let result = try await processes.run(
                actionID: action.actionID,
                command: command,
                timeout: .seconds(action.arguments.number("timeout_seconds") ?? 30)
            )
            value = .object([
                "exit_code": .number(Double(result.exitCode)),
                "stdout": .string(String(decoding: result.stdout, as: UTF8.self)),
                "stderr": .string(String(decoding: result.stderr, as: UTF8.self)),
            ])

        case "get_clipboard":
            value = .string(NSPasteboard.general.string(forType: .string) ?? "")

        case "set_clipboard":
            let text = try action.arguments.requiredString("text")
            NSPasteboard.general.clearContents()
            let wrote = NSPasteboard.general.setString(text, forType: .string)
            guard wrote else {
                throw NativeCapabilityError.dispatchFailed("Clipboard write failed.")
            }
            value = .string(text)

        case "open_url":
            let url = try safeURL(action.arguments.requiredString("url"))
            guard NSWorkspace.shared.open(url) else {
                throw NativeCapabilityError.dispatchFailed("The URL could not be opened.")
            }
            value = .string(url.absoluteString)

        case "fetch_url":
            let url = try safeURL(action.arguments.requiredString("url"))
            var request = URLRequest(url: url)
            request.timeoutInterval = 20
            request.setValue("text/html,application/json,text/plain", forHTTPHeaderField: "Accept")
            let (data, response) = try await URLSession.shared.data(for: request)
            guard
                let http = response as? HTTPURLResponse,
                200..<300 ~= http.statusCode
            else {
                throw NativeCapabilityError.dispatchFailed("The URL returned a non-success response.")
            }
            guard data.count <= 2_000_000 else {
                throw NativeCapabilityError.outputTooLarge
            }
            value = .string(String(decoding: data, as: UTF8.self))

        default:
            throw NativeCapabilityError.unsupported(action.capability)
        }

        receipts[action.actionID] = NativeReceipt(
            actionID: action.actionID,
            capability: action.capability,
            value: value,
            target: action.targetDescription
        )
        return ActionDispatchResult(actionID: action.actionID, route: "native", receipt: value)
    }

    public func verify(
        action: ActionIntent,
        dispatch: ActionDispatchResult,
        context: ExecutionContext
    ) async throws -> VerificationOutcome {
        if await control.availableCapabilities().contains(action.capability) {
            return try await control.verify(action: action, dispatch: dispatch, context: context)
        }
        try await context.cancellation.check()
        guard let receipt = receipts[action.actionID] else {
            throw NativeCapabilityError.unverified
        }

        let verified: Bool
        switch action.verification.predicate {
        case "result_equals":
            verified = receipt.value == action.verification.expected

        case "file_content":
            let url = try scopedFileURL(action.arguments.requiredString("path"), mutation: false)
            let value = try String(contentsOf: url, encoding: .utf8)
            if case let .string(expected) = action.verification.expected {
                verified = value == expected
            } else {
                verified = false
            }

        case "file_exists":
            let url = try scopedFileURL(action.arguments.requiredString("path"), mutation: false)
            verified = FileManager.default.fileExists(atPath: url.path)

        case "shell_exit_zero":
            if
                case let .object(object) = receipt.value,
                case let .number(code)? = object["exit_code"]
            {
                verified = code == 0
            } else {
                verified = false
            }

        case "clipboard_value":
            if case let .string(expected) = action.verification.expected {
                verified = NSPasteboard.general.string(forType: .string) == expected
            } else {
                verified = false
            }

        default:
            throw NativeCapabilityError.unsupported(
                "Verifier \(action.verification.predicate)"
            )
        }
        return VerificationOutcome(
            verified: verified,
            evidence: verified
                ? "Independent native readback satisfied \(action.verification.predicate)."
                : "Independent native readback did not satisfy \(action.verification.predicate)."
        )
    }

    public func cancelAll() async {
        await processes.cancelAll()
    }

    private func scopedFileURL(_ raw: String, mutation: Bool) throws -> URL {
        let expanded = NSString(string: raw).expandingTildeInPath
        let url = URL(fileURLWithPath: expanded).standardizedFileURL
        let home = FileManager.default.homeDirectoryForCurrentUser.standardizedFileURL.path
        guard url.path == home || url.path.hasPrefix(home + "/") else {
            throw NativeCapabilityError.pathOutsideHome
        }
        let protected = [
            "\(home)/.ssh",
            "\(home)/.gnupg",
            "\(home)/Library/Keychains",
            "\(home)/Library/Cookies",
        ]
        if protected.contains(where: { url.path == $0 || url.path.hasPrefix($0 + "/") }) {
            throw NativeCapabilityError.protectedPath
        }
        if mutation, url.path == home {
            throw NativeCapabilityError.protectedPath
        }
        return url
    }

    private func safeURL(_ raw: String) throws -> URL {
        guard
            let url = URL(string: raw),
            ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
            url.user == nil,
            url.password == nil,
            let host = url.host?.lowercased(),
            !host.isEmpty
        else {
            throw NativeCapabilityError.unsafeURL
        }
        let blocked = ["localhost", "0.0.0.0", "::1"]
        if blocked.contains(host) || host.hasSuffix(".local") || isPrivateIPv4(host) {
            throw NativeCapabilityError.unsafeURL
        }
        return url
    }

    private func isPrivateIPv4(_ host: String) -> Bool {
        let parts = host.split(separator: ".").compactMap { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ 0...255 ~= $0 }) else { return false }
        return parts[0] == 10
            || parts[0] == 127
            || (parts[0] == 169 && parts[1] == 254)
            || (parts[0] == 172 && 16...31 ~= parts[1])
            || (parts[0] == 192 && parts[1] == 168)
    }
}

public enum NativeCapabilityError: Error, LocalizedError, Sendable {
    case unsupported(String)
    case dispatchFailed(String)
    case outputTooLarge
    case pathOutsideHome
    case protectedPath
    case unsafeURL
    case unverified

    public var errorDescription: String? {
        switch self {
        case let .unsupported(value): "Unsupported native capability: \(value)"
        case let .dispatchFailed(value): value
        case .outputTooLarge: "The bounded output limit was exceeded."
        case .pathOutsideHome: "File access is restricted to the user home directory."
        case .protectedPath: "Friday will not access this protected path."
        case .unsafeURL: "The URL is not safe for local retrieval."
        case .unverified: "No independent receipt exists for this action."
        }
    }
}

private extension Dictionary where Key == String, Value == JSONValue {
    func requiredString(_ key: String) throws -> String {
        guard case let .string(value)? = self[key], !value.isEmpty else {
            throw NativeCapabilityError.unsupported("Missing string argument \(key).")
        }
        return value
    }

    func number(_ key: String) -> Double? {
        guard case let .number(value)? = self[key] else { return nil }
        return value
    }
}
