import AppKit
import Darwin
import FridayAutomation
import FridayCore
import Foundation

@main
struct FridayNativeAcceptance {
    static func main() async {
        do {
            let options = try Options(arguments: Array(CommandLine.arguments.dropFirst()))
            var process: Process?
            var application: NSRunningApplication?
            if !options.attach {
                if options.direct {
                    process = try launch(options)
                } else {
                    let configuration = NSWorkspace.OpenConfiguration()
                    configuration.arguments = options.appArguments
                    configuration.createsNewApplicationInstance = true
                    application = try await NSWorkspace.shared.openApplication(
                        at: URL(fileURLWithPath: options.appPath),
                        configuration: configuration
                    )
                }
            }
            defer {
                if process?.isRunning == true { process?.terminate() }
                application?.terminate()
            }
            try await Task.sleep(for: .milliseconds(700))
            if options.foreground {
                let match = NSWorkspace.shared.runningApplications.first {
                    $0.bundleIdentifier == options.appIdentifier
                        || $0.localizedName == options.appIdentifier
                }
                guard let match, match.activate(options: [.activateAllWindows]) else {
                    throw AcceptanceError.unverified("Could not foreground the exact fixture process.")
                }
                try await Task.sleep(for: .milliseconds(250))
            }

            let broker = ControlBroker()
            let observation = try await retryObservation(
                broker: broker,
                application: options.appIdentifier,
                windowTitle: options.windowTitle,
                foreground: options.foreground
            )
            if
                let recipient = options.recipient,
                let message = options.message
            {
                let result = try await runMessageScenario(
                    broker: broker,
                    observation: observation,
                    options: options,
                    recipient: recipient,
                    message: message
                )
                printJSON(result)
                return
            }
            let matches = observation.elements.filter {
                (!options.actionTitle.isEmpty
                    && $0.title.localizedCaseInsensitiveContains(options.actionTitle))
                    || (!options.actionIdentifier.isEmpty
                        && $0.identifier == options.actionIdentifier)
            }
            guard matches.count == 1 else {
                let sample = observation.elements.prefix(40)
                    .map { "\($0.role):\($0.title):\($0.description):\($0.identifier)" }
                    .joined(separator: " | ")
                throw AcceptanceError.elementCount(options.actionTitle, matches.count, sample)
            }

            let intent = TaskIntent(
                utterance: "Run deterministic fixture action",
                goal: "Exercise native AX and exact verification",
                targetDescription: options.appIdentifier,
                expectedOutcome: options.expectedText,
                effect: .localMutation
            )
            let context = ExecutionContext(
                runID: RunID(),
                taskID: intent.taskID,
                authorization: PolicyEngine.scope(for: intent),
                cancellation: RunCancellation()
            )
            let action = ActionIntent(
                capability: "ax_press",
                targetDescription: options.appIdentifier,
                arguments: [
                    "app": .string(options.appIdentifier),
                    "window_title": .string(options.windowTitle),
                    "element_title": .string(options.actionTitle),
                    "element_identifier": .string(options.actionIdentifier),
                ],
                effect: .localMutation,
                risk: .reversible,
                resources: [.app(options.appIdentifier)],
                verification: VerificationSpec(
                    predicate: "text_visible",
                    expected: .string(options.expectedText)
                ),
                idempotencyKey: "fixture:\(options.appIdentifier):\(options.actionTitle)",
                deadline: Date().addingTimeInterval(10)
            )
            let receipt = try await broker.execute(action, context: context)
            let outcome = try await broker.verify(
                action: action,
                dispatch: receipt,
                context: context
            )
            guard outcome.verified else {
                throw AcceptanceError.unverified(
                    "\(action.idempotencyKey): \(outcome.evidence)"
                )
            }
            printJSON([
                "ok": true,
                "app": options.appIdentifier,
                "window": options.windowTitle,
                "route": receipt.route,
                "observation_id": outcome.observationID?.rawValue ?? "",
                "evidence": outcome.evidence,
            ])
        } catch {
            let output: [String: Any] = [
                "ok": false,
                "error": error.localizedDescription,
            ]
            let data = (try? JSONSerialization.data(
                withJSONObject: output,
                options: [.sortedKeys]
            )) ?? Data("{\"ok\":false}".utf8)
            FileHandle.standardError.write(data)
            FileHandle.standardError.write(Data([0x0A]))
            exit(1)
        }
    }

    private static func retryObservation(
        broker: ControlBroker,
        application: String,
        windowTitle: String,
        foreground: Bool
    ) async throws -> TargetObservation {
        let deadline = ContinuousClock.now + .seconds(12)
        var lastError: Error = AcceptanceError.unverified("Target did not appear.")
        while ContinuousClock.now < deadline {
            do {
                if foreground {
                    let match = NSWorkspace.shared.runningApplications.first {
                        $0.bundleIdentifier == application || $0.localizedName == application
                    }
                    _ = match?.activate(options: [.activateAllWindows])
                    try await Task.sleep(for: .milliseconds(120))
                }
                return try await broker.observe(
                    application: application,
                    windowTitle: windowTitle
                )
            } catch {
                lastError = error
                try await Task.sleep(for: .milliseconds(300))
            }
        }
        throw lastError
    }

    private static func launch(_ options: Options) throws -> Process {
        let appURL = URL(fileURLWithPath: options.appPath)
        let plistURL = appURL.appendingPathComponent("Contents/Info.plist")
        guard
            let plistData = try? Data(contentsOf: plistURL),
            let plist = try? PropertyListSerialization.propertyList(
                from: plistData,
                options: [],
                format: nil
            ) as? [String: Any],
            let executableName = plist["CFBundleExecutable"] as? String
        else {
            throw AcceptanceError.invalidAppBundle(options.appPath)
        }
        let process = Process()
        process.executableURL = appURL
            .appendingPathComponent("Contents/MacOS")
            .appendingPathComponent(executableName)
        process.arguments = options.appArguments
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "ELECTRON_RUN_AS_NODE")
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        return process
    }

    private static func runMessageScenario(
        broker: ControlBroker,
        observation: TargetObservation,
        options: Options,
        recipient: String,
        message: String
    ) async throws -> [String: Any] {
        let recipientMatches = observation.elements.filter {
            $0.title.localizedCaseInsensitiveContains(recipient)
                || $0.description.localizedCaseInsensitiveContains(recipient)
                || $0.value.localizedCaseInsensitiveContains(recipient)
        }
        guard recipientMatches.count == 1 else {
            let sample = observation.elements.prefix(50)
                .map { "\($0.role):\($0.title):\($0.description):\($0.value)" }
                .joined(separator: " | ")
            throw AcceptanceError.elementCount(recipient, recipientMatches.count, sample)
        }
        let intent = TaskIntent(
            utterance: "Message \(recipient) saying \(message)",
            goal: "Send one message",
            targetDescription: options.appIdentifier,
            expectedOutcome: options.expectedText,
            effect: .externalCommunication,
            constraints: ["recipient=\(recipient)", "text=\(message)", "count=1"]
        )
        let context = ExecutionContext(
            runID: RunID(),
            taskID: intent.taskID,
            authorization: PolicyEngine.scope(for: intent),
            cancellation: RunCancellation()
        )
        let deadline = Date().addingTimeInterval(15)
        let actions = [
            ActionIntent(
                capability: "ax_press",
                targetDescription: options.appIdentifier,
                arguments: [
                    "app": .string(options.appIdentifier),
                    "window_title": .string(options.windowTitle),
                    "element_title": .string(recipient),
                    "element_role": .string("AXMenuItem"),
                ],
                effect: .externalCommunication,
                risk: .external,
                resources: [.app(options.appIdentifier)],
                verification: VerificationSpec(
                    predicate: "text_visible",
                    expected: .string("Selected \(recipient)")
                ),
                idempotencyKey: "fixture:recipient:\(recipient)",
                deadline: deadline
            ),
            ActionIntent(
                capability: "foreground_type",
                targetDescription: options.appIdentifier,
                arguments: [
                    "app": .string(options.appIdentifier),
                    "window_title": .string(options.windowTitle),
                    "text": .string(message),
                    "element_title": .string("Message"),
                    "element_role": .string("AXTextArea"),
                    "verify_title": .string("Message"),
                ],
                effect: .externalCommunication,
                risk: .external,
                resources: [.app(options.appIdentifier), .globalInput],
                verification: VerificationSpec(
                    predicate: "element_value",
                    expected: .string(message)
                ),
                idempotencyKey: "fixture:text:\(message)",
                deadline: deadline
            ),
            ActionIntent(
                capability: "foreground_key",
                targetDescription: options.appIdentifier,
                arguments: [
                    "app": .string(options.appIdentifier),
                    "window_title": .string(options.windowTitle),
                    "element_title": .string("Send once"),
                    "element_role": .string("AXButton"),
                    "key": .string("return"),
                ],
                effect: .externalCommunication,
                risk: .external,
                resources: [.app(options.appIdentifier), .globalInput],
                verification: VerificationSpec(
                    predicate: "text_visible",
                    expected: .string(options.expectedText)
                ),
                idempotencyKey: "fixture:send:\(recipient):\(message)",
                deadline: deadline
            ),
        ]

        var lastOutcome: VerificationOutcome?
        for action in actions {
            let receipt = try await broker.execute(action, context: context)
            let outcome = try await broker.verify(
                action: action,
                dispatch: receipt,
                context: context
            )
            guard outcome.verified else {
                throw AcceptanceError.unverified(
                    "\(action.idempotencyKey): \(outcome.evidence)"
                )
            }
            lastOutcome = outcome
        }
        return [
            "ok": true,
            "app": options.appIdentifier,
            "window": options.windowTitle,
            "route": "accessibility",
            "observation_id": lastOutcome?.observationID?.rawValue ?? "",
            "evidence": "Exact recipient, text value, single send, and final receipt were independently verified.",
            "authorization_prompted": false,
            "action_count": actions.count,
            "initial_element_count": observation.elements.count,
        ]
    }

    private static func printJSON(_ object: [String: Any]) {
        guard let data = try? JSONSerialization.data(
            withJSONObject: object,
            options: [.sortedKeys]
        ) else { return }
        print(String(decoding: data, as: UTF8.self))
    }
}

private struct Options {
    let appPath: String
    let appIdentifier: String
    let windowTitle: String
    let actionTitle: String
    let actionIdentifier: String
    let expectedText: String
    let appArguments: [String]
    let recipient: String?
    let message: String?
    let attach: Bool
    let direct: Bool
    let foreground: Bool

    init(arguments: [String]) throws {
        func value(_ name: String) throws -> String {
            guard
                let index = arguments.firstIndex(of: name),
                arguments.indices.contains(index + 1)
            else {
                throw AcceptanceError.missingOption(name)
            }
            return arguments[index + 1]
        }
        appPath = try value("--app-path")
        appIdentifier = try value("--app")
        windowTitle = try value("--window")
        actionTitle = try value("--action")
        if
            let index = arguments.firstIndex(of: "--action-identifier"),
            arguments.indices.contains(index + 1)
        {
            actionIdentifier = arguments[index + 1]
        } else {
            actionIdentifier = ""
        }
        expectedText = try value("--expected")
        func optional(_ name: String) -> String? {
            guard
                let index = arguments.firstIndex(of: name),
                arguments.indices.contains(index + 1)
            else { return nil }
            return arguments[index + 1]
        }
        recipient = optional("--recipient")
        message = optional("--message")
        attach = arguments.contains("--attach")
        direct = arguments.contains("--direct")
        foreground = arguments.contains("--foreground")
        appArguments = arguments.enumerated().compactMap { index, argument in
            guard
                argument == "--app-arg",
                arguments.indices.contains(index + 1)
            else { return nil }
            return arguments[index + 1]
        }
    }
}

private enum AcceptanceError: Error, LocalizedError {
    case missingOption(String)
    case invalidAppBundle(String)
    case elementCount(String, Int, String)
    case unverified(String)

    var errorDescription: String? {
        switch self {
        case let .missingOption(value): "Missing acceptance option \(value)."
        case let .invalidAppBundle(path): "Invalid app bundle at \(path)."
        case let .elementCount(title, count, sample):
            "Expected one element matching \(title), found \(count). AX sample: \(sample)"
        case let .unverified(value): value
        }
    }
}
