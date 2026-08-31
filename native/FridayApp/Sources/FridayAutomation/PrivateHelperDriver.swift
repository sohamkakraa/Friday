import AppKit
import Foundation
import FridayCore

public struct PrivateDriverRule: Codable, Sendable {
    public let macOSPrefix: String
    public let bundleID: String
    public let capabilities: Set<String>

    public init(macOSPrefix: String, bundleID: String, capabilities: Set<String>) {
        self.macOSPrefix = macOSPrefix
        self.bundleID = bundleID
        self.capabilities = capabilities
    }
}

public actor AllowlistedPrivateBackgroundDriver: PrivateBackgroundDriver {
    private let executable: URL
    private let rules: [PrivateDriverRule]
    private let enabled: Bool

    public init(
        executable: URL,
        rules: [PrivateDriverRule],
        enabled: Bool = ProcessInfo.processInfo.environment[
            "FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER"
        ] == "1"
    ) {
        self.executable = executable
        self.rules = rules
        self.enabled = enabled
    }

    public func isAllowlisted(target: TargetToken, action: ActionIntent) -> Bool {
        guard enabled else { return false }
        let version = ProcessInfo.processInfo.operatingSystemVersionString
        return rules.contains {
            version.contains($0.macOSPrefix)
                && $0.bundleID == target.bundleID
                && $0.capabilities.contains(action.capability)
        }
    }

    public func execute(
        action: ActionIntent,
        target: TargetToken
    ) async throws -> ActionDispatchResult {
        guard isAllowlisted(target: target, action: action) else {
            throw ControlBrokerError.unsupported("Private driver route is not allowlisted.")
        }
        let owner = NSRunningApplication(processIdentifier: target.pid)?.localizedName ?? ""
        let state = try await call(
            method: "backgroundState",
            params: [
                "owner": .string(owner),
                "pid": .number(Double(target.pid)),
                "windowId": .number(Double(target.windowID)),
            ]
        )
        guard
            case let .object(stateObject) = state,
            case let .string(windowID)? = stateObject["driverWindowId"],
            case let .string(stateToken)? = stateObject["stateToken"]
        else {
            throw ControlBrokerError.dispatchFailed("Private helper returned an invalid state token.")
        }

        let result: JSONValue
        switch action.capability {
        case "background_click", "foreground_click":
            result = try await call(
                method: "backgroundClick",
                params: [
                    "driverWindowId": .string(windowID),
                    "stateToken": .string(stateToken),
                    "x": .number(try action.arguments.requiredNumber("x")),
                    "y": .number(try action.arguments.requiredNumber("y")),
                    "clickCount": .number(action.arguments.number("click_count") ?? 1),
                ]
            )
        case "background_type", "foreground_type":
            var params: [String: JSONValue] = [
                "driverWindowId": .string(windowID),
                "stateToken": .string(stateToken),
                "text": .string(try action.arguments.requiredStringValue("text")),
            ]
            if case let .number(index)? = stateObject["focusedIndex"] {
                params["targetIndex"] = .number(index)
            }
            result = try await call(method: "backgroundTypeText", params: params)
        case "background_key", "foreground_key":
            result = try await call(
                method: "backgroundPressKey",
                params: [
                    "driverWindowId": .string(windowID),
                    "stateToken": .string(stateToken),
                    "key": .string(try action.arguments.requiredStringValue("key")),
                ]
            )
        case "background_scroll":
            guard case let .number(index)? = stateObject["focusedIndex"] else {
                throw ControlBrokerError.unsupported("Private scroll requires a focused target index.")
            }
            result = try await call(
                method: "backgroundScroll",
                params: [
                    "driverWindowId": .string(windowID),
                    "stateToken": .string(stateToken),
                    "targetIndex": .number(index),
                    "direction": .string(
                        action.arguments.stringValue("direction") ?? "down"
                    ),
                    "pages": .number(action.arguments.number("pages") ?? 1),
                ]
            )
        default:
            throw ControlBrokerError.unsupported(action.capability)
        }

        guard
            case let .object(object) = result,
            case .bool(true)? = object["deliveryVerified"]
        else {
            throw ControlBrokerError.unverified("Private driver did not verify delivery.")
        }
        if case .bool(false)? = object["frontmostPreserved"] {
            throw ControlBrokerError.unverified("Private driver changed the user's foreground app.")
        }
        return ActionDispatchResult(
            actionID: action.actionID,
            route: ControlRoute.privateBackground.rawValue,
            receipt: result
        )
    }

    private func call(
        method: String,
        params: [String: JSONValue]
    ) async throws -> JSONValue {
        let executable = self.executable
        return try await Task.detached(priority: .userInitiated) {
            let process = Process()
            let input = Pipe()
            let output = Pipe()
            let error = Pipe()
            process.executableURL = executable
            process.standardInput = input
            process.standardOutput = output
            process.standardError = error
            process.environment = [
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "HOME": FileManager.default.homeDirectoryForCurrentUser.path,
                "LANG": "en_US.UTF-8",
            ]
            try process.run()
            defer {
                input.fileHandleForWriting.closeFile()
                if process.isRunning { process.terminate() }
            }

            let healthID = UUID().uuidString
            try writeRequest(
                id: healthID,
                method: "health",
                params: [:],
                handle: input.fileHandleForWriting
            )
            let health = try readResponse(
                expectedID: healthID,
                handle: output.fileHandleForReading
            )
            guard
                case let .object(healthObject) = health,
                case .string("FridayComputerHelper")? = healthObject["service"]
            else {
                throw ControlBrokerError.dispatchFailed("Unexpected helper identity.")
            }

            let requestID = UUID().uuidString
            try writeRequest(
                id: requestID,
                method: method,
                params: params,
                handle: input.fileHandleForWriting
            )
            return try readResponse(
                expectedID: requestID,
                handle: output.fileHandleForReading
            )
        }.value
    }
}

private struct HelperRequest: Codable {
    let id: String
    let method: String
    let params: [String: JSONValue]
}

private struct HelperResponse: Codable {
    let id: String
    let ok: Bool
    let result: JSONValue?
    let error: HelperFailure?
}

private struct HelperFailure: Codable {
    let code: String
    let message: String
}

private func writeRequest(
    id: String,
    method: String,
    params: [String: JSONValue],
    handle: FileHandle
) throws {
    var data = try JSONEncoder().encode(
        HelperRequest(id: id, method: method, params: params)
    )
    guard data.count < 8 * 1_024 * 1_024 else {
        throw ControlBrokerError.dispatchFailed("Helper request exceeded the size cap.")
    }
    data.append(0x0A)
    try handle.write(contentsOf: data)
}

private func readResponse(
    expectedID: String,
    handle: FileHandle
) throws -> JSONValue {
    var data = Data()
    while data.count < 8 * 1_024 * 1_024 {
        guard let byte = try handle.read(upToCount: 1), !byte.isEmpty else {
            throw ControlBrokerError.dispatchFailed("Helper closed its output.")
        }
        if byte[0] == 0x0A { break }
        data.append(byte)
    }
    guard data.count < 8 * 1_024 * 1_024 else {
        throw ControlBrokerError.dispatchFailed("Helper response exceeded the size cap.")
    }
    let response = try JSONDecoder().decode(HelperResponse.self, from: data)
    guard response.id == expectedID else {
        throw ControlBrokerError.dispatchFailed("Helper response ID mismatch.")
    }
    guard response.ok, let result = response.result else {
        throw ControlBrokerError.dispatchFailed(
            response.error?.message ?? "Helper returned an unknown error."
        )
    }
    return result
}

private extension Dictionary where Key == String, Value == JSONValue {
    func stringValue(_ key: String) -> String? {
        guard case let .string(value)? = self[key] else { return nil }
        return value
    }

    func requiredStringValue(_ key: String) throws -> String {
        guard let value = stringValue(key), !value.isEmpty else {
            throw ControlBrokerError.unsupported("Missing string argument \(key).")
        }
        return value
    }

    func requiredNumber(_ key: String) throws -> Double {
        guard case let .number(value)? = self[key] else {
            throw ControlBrokerError.unsupported("Missing number argument \(key).")
        }
        return value
    }

    func number(_ key: String) -> Double? {
        guard case let .number(value)? = self[key] else { return nil }
        return value
    }
}
