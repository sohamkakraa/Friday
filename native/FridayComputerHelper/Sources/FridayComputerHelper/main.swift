import AppKit
import ApplicationServices
import BackgroundComputerUse
import Carbon.HIToolbox
import CoreGraphics
import Foundation
import ScreenCaptureKit

private let protocolVersion = 1
private let maximumIPCMessageBytes = 8 * 1024 * 1024

enum JSONValue: Codable, Sendable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() { self = .null }
        else if let value = try? container.decode(Bool.self) { self = .bool(value) }
        else if let value = try? container.decode(Double.self) { self = .number(value) }
        else if let value = try? container.decode(String.self) { self = .string(value) }
        else if let value = try? container.decode([JSONValue].self) { self = .array(value) }
        else { self = .object(try container.decode([String: JSONValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case let .string(value): try container.encode(value)
        case let .number(value): try container.encode(value)
        case let .bool(value): try container.encode(value)
        case let .array(value): try container.encode(value)
        case let .object(value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    var string: String? {
        if case let .string(value) = self { return value }
        return nil
    }

    var int: Int? {
        if case let .number(value) = self { return Int(value) }
        return nil
    }

    var double: Double? {
        if case let .number(value) = self { return value }
        return nil
    }

    var ints: [Int]? {
        guard case let .array(values) = self else { return nil }
        return values.compactMap(\.int)
    }

    var strings: [String]? {
        guard case let .array(values) = self else { return nil }
        return values.compactMap(\.string)
    }

    var array: [JSONValue]? {
        if case let .array(values) = self { return values }
        return nil
    }

    var object: [String: JSONValue]? {
        if case let .object(value) = self { return value }
        return nil
    }
}

struct Request: Codable, Sendable {
    let id: String
    let method: String
    let params: [String: JSONValue]?
}

struct Response: Codable, Sendable {
    let id: String
    let ok: Bool
    let result: JSONValue?
    let error: String?

    static func success(_ id: String, _ result: JSONValue) -> Response {
        Response(id: id, ok: true, result: result, error: nil)
    }

    static func failure(_ id: String, _ error: String) -> Response {
        Response(id: id, ok: false, result: nil, error: error)
    }
}

enum HelperError: LocalizedError {
    case invalid(String)
    case notFound(String)
    case operatingSystem(String)

    var errorDescription: String? {
        switch self {
        case let .invalid(message), let .notFound(message), let .operatingSystem(message):
            return message
        }
    }
}

struct FridayComputerHelper {
    func handle(_ request: Request) async -> Response {
        do {
            let result: JSONValue
            switch request.method {
            case "health":
                result = .object([
                    "service": .string("FridayComputerHelper"),
                    "version": .string("0.2.0"),
                    "protocolVersion": .number(Double(protocolVersion)),
                    "transport": .string("parent-process stdio"),
                    "backgroundDriver": .string(
                        "BackgroundComputerUseKit@52116acf"
                    ),
                ])
            case "permissions":
                result = permissions()
            case "secureInput":
                result = .object([
                    "enabled": .bool(IsSecureEventInputEnabled()),
                ])
            case "listDisplays":
                result = listDisplays()
            case "listWindows":
                result = listWindows()
            case "frontmostApp":
                result = frontmostApp()
            case "activateApp":
                result = try activateApp(params: request.params ?? [:])
            case "userActivity":
                result = userActivity()
            case "snapshotAX":
                result = try snapshotAX(params: request.params ?? [:])
            case "captureWindow":
                result = try await captureWindow(params: request.params ?? [:])
            case "performAXAction":
                result = try performAXAction(params: request.params ?? [:])
            case "setAXValue":
                result = try setAXValue(params: request.params ?? [:])
            case "backgroundState":
                result = try backgroundState(params: request.params ?? [:])
            case "backgroundClick":
                result = try backgroundClick(params: request.params ?? [:])
            case "backgroundTypeText":
                result = try backgroundTypeText(params: request.params ?? [:])
            case "backgroundPressKey":
                result = try backgroundPressKey(params: request.params ?? [:])
            case "backgroundScroll":
                result = try backgroundScroll(params: request.params ?? [:])
            case "click":
                result = try click(params: request.params ?? [:])
            case "doubleClick":
                result = try click(params: request.params ?? [:], clickCount: 2)
            case "scroll":
                result = try scroll(params: request.params ?? [:])
            case "drag":
                result = try drag(params: request.params ?? [:])
            case "key":
                result = try key(params: request.params ?? [:])
            case "typeText":
                result = try typeText(params: request.params ?? [:])
            default:
                throw HelperError.invalid("Unknown method \(request.method)")
            }
            return .success(request.id, result)
        } catch {
            return .failure(request.id, error.localizedDescription)
        }
    }

    private func permissions() -> JSONValue {
        .object([
            "screenRecording": .bool(CGPreflightScreenCaptureAccess()),
            "accessibility": .bool(AXIsProcessTrusted()),
            "postEvents": .bool(CGPreflightPostEventAccess()),
        ])
    }

    private func backgroundDriverWindow(
        params: [String: JSONValue],
        runtime: BackgroundComputerUseRuntime
    ) throws -> WindowDTO {
        guard let owner = params["owner"]?.string, !owner.isEmpty,
              let pid = params["pid"]?.int,
              let windowID = params["windowId"]?.int
        else {
            throw HelperError.invalid(
                "Background driver requires owner, pid, and windowId"
            )
        }
        let response = try runtime.listWindows(
            ListWindowsRequest(app: owner)
        )
        let matches = response.windows.filter {
            Int($0.pid) == pid && $0.windowNumber == windowID
        }
        guard matches.count == 1, let window = matches.first else {
            throw HelperError.notFound(
                "Background driver could not uniquely bind the target window"
            )
        }
        return window
    }

    private func backgroundState(
        params: [String: JSONValue]
    ) throws -> JSONValue {
        let runtime = BackgroundComputerUseRuntime()
        let window = try backgroundDriverWindow(
            params: params, runtime: runtime
        )
        let response = try runtime.getWindowState(
            GetWindowStateRequest(
                window: window.windowID,
                maxNodes: 1_000,
                imageMode: .path
            )
        )
        guard let image = response.screenshot.image,
              let path = image.imagePath,
              !path.isEmpty
        else {
            throw HelperError.operatingSystem(
                response.screenshot.captureError
                    ?? "Background driver did not produce a screenshot"
            )
        }
        var result: [String: JSONValue] = [
            "driver": .string("BackgroundComputerUseKit"),
            "driverWindowId": .string(window.windowID),
            "stateToken": .string(response.stateToken),
            "path": .string(path),
            "widthPixels": .number(Double(image.pixelWidth)),
            "heightPixels": .number(Double(image.pixelHeight)),
        ]
        if let focusedIndex = response.focusedElement.index {
            result["focusedIndex"] = .number(Double(focusedIndex))
        }
        return .object(result)
    }

    private func backgroundClick(
        params: [String: JSONValue]
    ) throws -> JSONValue {
        guard let window = params["driverWindowId"]?.string,
              let x = params["x"]?.double,
              let y = params["y"]?.double
        else {
            throw HelperError.invalid(
                "backgroundClick requires driverWindowId, x, and y"
            )
        }
        let runtime = BackgroundComputerUseRuntime()
        let response = try runtime.click(
            ClickRequest(
                window: window,
                stateToken: params["stateToken"]?.string,
                x: x,
                y: y,
                clickCount: params["clickCount"]?.int ?? 1,
                imageMode: .omit
            )
        )
        return .object([
            "driver": .string("BackgroundComputerUseKit"),
            "deliveryVerified": .bool(
                response.ok && response.classification == .success
            ),
            "classification": .string(response.classification.rawValue),
            "summary": .string(response.summary),
            "frontmostPreserved": .bool(
                response.frontmostBundleBefore == response.frontmostBundleAfter
            ),
        ])
    }

    private func backgroundTypeText(
        params: [String: JSONValue]
    ) throws -> JSONValue {
        guard let window = params["driverWindowId"]?.string,
              let text = params["text"]?.string
        else {
            throw HelperError.invalid(
                "backgroundTypeText requires driverWindowId and text"
            )
        }
        let target: ActionTargetRequestDTO?
        if let index = params["targetIndex"]?.int {
            target = try ActionTargetRequestDTO.displayIndex(index)
        } else {
            target = nil
        }
        let runtime = BackgroundComputerUseRuntime()
        let response = try runtime.typeText(
            TypeTextRequest(
                window: window,
                stateToken: params["stateToken"]?.string,
                target: target,
                text: text,
                focusAssistMode: .focusAndCaretEnd,
                imageMode: .omit
            )
        )
        return .object([
            "driver": .string("BackgroundComputerUseKit"),
            "deliveryVerified": .bool(
                response.ok && response.classification == .success
            ),
            "classification": .string(response.classification.rawValue),
            "summary": .string(response.summary),
        ])
    }

    private func backgroundPressKey(
        params: [String: JSONValue]
    ) throws -> JSONValue {
        guard let window = params["driverWindowId"]?.string,
              let key = params["key"]?.string,
              !key.isEmpty
        else {
            throw HelperError.invalid(
                "backgroundPressKey requires driverWindowId and key"
            )
        }
        let runtime = BackgroundComputerUseRuntime()
        let response = try runtime.pressKey(
            PressKeyRequest(
                window: window,
                stateToken: params["stateToken"]?.string,
                key: key,
                imageMode: .omit
            )
        )
        return .object([
            "driver": .string("BackgroundComputerUseKit"),
            "deliveryVerified": .bool(
                response.ok && response.classification == .success
            ),
            "classification": .string(response.classification.rawValue),
            "summary": .string(response.summary),
        ])
    }

    private func backgroundScroll(
        params: [String: JSONValue]
    ) throws -> JSONValue {
        guard let window = params["driverWindowId"]?.string,
              let index = params["targetIndex"]?.int,
              let rawDirection = params["direction"]?.string,
              let direction = ScrollDirectionDTO(rawValue: rawDirection)
        else {
            throw HelperError.invalid(
                "backgroundScroll requires driverWindowId, targetIndex, and direction"
            )
        }
        let target = try ActionTargetRequestDTO.displayIndex(index)
        let runtime = BackgroundComputerUseRuntime()
        let response = try runtime.scroll(
            ScrollRequest(
                window: window,
                stateToken: params["stateToken"]?.string,
                target: target,
                direction: direction,
                pages: max(1, min(params["pages"]?.int ?? 1, 5)),
                imageMode: .omit
            )
        )
        return .object([
            "driver": .string("BackgroundComputerUseKit"),
            "deliveryVerified": .bool(
                response.ok && response.classification == .success
            ),
            "classification": .string(response.classification.rawValue),
            "summary": .string(response.summary),
        ])
    }

    private func listDisplays() -> JSONValue {
        var count: UInt32 = 0
        CGGetActiveDisplayList(0, nil, &count)
        var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
        CGGetActiveDisplayList(count, &ids, &count)
        let main = CGMainDisplayID()
        return .array(ids.map { id in
            let bounds = CGDisplayBounds(id)
            return .object([
                "displayId": .number(Double(id)),
                "x": .number(bounds.origin.x),
                "y": .number(bounds.origin.y),
                "widthPoints": .number(bounds.width),
                "heightPoints": .number(bounds.height),
                "widthPixels": .number(Double(CGDisplayPixelsWide(id))),
                "heightPixels": .number(Double(CGDisplayPixelsHigh(id))),
                "isMain": .bool(id == main),
            ])
        })
    }

    private func listWindows() -> JSONValue {
        let options: CGWindowListOption = [.optionAll, .excludeDesktopElements]
        guard let raw = CGWindowListCopyWindowInfo(options, kCGNullWindowID)
            as? [[String: Any]]
        else { return .array([]) }
        let windows: [JSONValue] = raw.compactMap { item in
            guard
                let number = item[kCGWindowNumber as String] as? NSNumber,
                let ownerPID = item[kCGWindowOwnerPID as String] as? NSNumber
            else { return nil }
            let bounds = item[kCGWindowBounds as String] as? [String: Any] ?? [:]
            return .object([
                "windowId": .number(number.doubleValue),
                "pid": .number(ownerPID.doubleValue),
                "owner": .string(item[kCGWindowOwnerName as String] as? String ?? ""),
                "title": .string(item[kCGWindowName as String] as? String ?? ""),
                "x": .number((bounds["X"] as? NSNumber)?.doubleValue ?? 0),
                "y": .number((bounds["Y"] as? NSNumber)?.doubleValue ?? 0),
                "width": .number((bounds["Width"] as? NSNumber)?.doubleValue ?? 0),
                "height": .number((bounds["Height"] as? NSNumber)?.doubleValue ?? 0),
                "onScreen": .bool(item[kCGWindowIsOnscreen as String] as? Bool ?? false),
                "targetId": .string("\(ownerPID.intValue):\(number.intValue)"),
            ])
        }
        return .array(windows)
    }

    private func frontmostApp() -> JSONValue {
        guard let app = NSWorkspace.shared.frontmostApplication else {
            return .object([:])
        }
        var result: [String: JSONValue] = [
            "pid": .number(Double(app.processIdentifier)),
            "bundleId": .string(app.bundleIdentifier ?? ""),
            "name": .string(app.localizedName ?? ""),
            "active": .bool(app.isActive),
            "hidden": .bool(app.isHidden),
            "terminated": .bool(app.isTerminated),
        ]
        if AXIsProcessTrusted() {
            let application = AXUIElementCreateApplication(app.processIdentifier)
            if let rawWindow = copyAttribute(
                application, kAXFocusedWindowAttribute as CFString
            ), CFGetTypeID(rawWindow) == AXUIElementGetTypeID() {
                let window = unsafeDowncast(rawWindow, to: AXUIElement.self)
                result["focusedWindowTitle"] = .string(
                    stringAttribute(window, kAXTitleAttribute as CFString)
                )
                result["focusedWindowRole"] = .string(
                    stringAttribute(window, kAXRoleAttribute as CFString)
                )
            }
            if let rawElement = copyAttribute(
                application, kAXFocusedUIElementAttribute as CFString
            ), CFGetTypeID(rawElement) == AXUIElementGetTypeID() {
                let element = unsafeDowncast(rawElement, to: AXUIElement.self)
                result["focusedElementIdentifier"] = .string(
                    stringAttribute(element, kAXIdentifierAttribute as CFString)
                )
                result["focusedElementRole"] = .string(
                    stringAttribute(element, kAXRoleAttribute as CFString)
                )
                result["focusedElementTitle"] = .string(
                    stringAttribute(element, kAXTitleAttribute as CFString)
                )
            }
        }
        return .object(result)
    }

    private func userActivity() -> JSONValue {
        let eventTypes: [CGEventType] = [
            .keyDown, .leftMouseDown, .rightMouseDown, .mouseMoved, .scrollWheel,
        ]
        let idle = eventTypes.map {
            CGEventSource.secondsSinceLastEventType(
                .combinedSessionState, eventType: $0
            )
        }.min() ?? .infinity
        return .object(["idleSeconds": .number(idle)])
    }

    private func activateApp(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int,
              let app = NSRunningApplication(processIdentifier: pid_t(pid))
        else {
            throw HelperError.notFound("activateApp requires a running pid")
        }
        let activated = app.activate(options: [])
        return .object([
            "pid": .number(Double(pid)),
            "activated": .bool(activated),
        ])
    }

    private func copyAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute, &value) == .success
        else { return nil }
        return value
    }

    private func stringAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> String {
        if let value = copyAttribute(element, attribute) as? String {
            return value
        }
        if let value = copyAttribute(element, attribute) as? NSNumber {
            return value.stringValue
        }
        return ""
    }

    private func boolAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> Bool? {
        guard let value = copyAttribute(element, attribute) as? NSNumber else {
            return nil
        }
        return value.boolValue
    }

    private func pointAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> CGPoint? {
        guard let raw = copyAttribute(element, attribute),
              CFGetTypeID(raw) == AXValueGetTypeID()
        else { return nil }
        let value = unsafeDowncast(raw, to: AXValue.self)
        guard AXValueGetType(value) == .cgPoint else { return nil }
        var point = CGPoint.zero
        return AXValueGetValue(value, .cgPoint, &point) ? point : nil
    }

    private func sizeAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> CGSize? {
        guard let raw = copyAttribute(element, attribute),
              CFGetTypeID(raw) == AXValueGetTypeID()
        else { return nil }
        let value = unsafeDowncast(raw, to: AXValue.self)
        guard AXValueGetType(value) == .cgSize else { return nil }
        var size = CGSize.zero
        return AXValueGetValue(value, .cgSize, &size) ? size : nil
    }

    private func actionNames(_ element: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(element, &names) == .success,
              let values = names as? [String]
        else { return [] }
        return values
    }

    private func elementArrayAttribute(
        _ element: AXUIElement, _ attribute: CFString
    ) -> [AXUIElement] {
        guard let raw = copyAttribute(element, attribute),
              CFGetTypeID(raw) == CFArrayGetTypeID()
        else { return [] }
        let array = unsafeDowncast(raw, to: NSArray.self)
        return array.compactMap { item in
            let object = item as AnyObject
            guard CFGetTypeID(object) == AXUIElementGetTypeID() else {
                return nil
            }
            return unsafeDowncast(object, to: AXUIElement.self)
        }
    }

    private func rootElement(
        pid: pid_t,
        rootMode: String,
        windowTitle: String?,
        windowFrame: CGRect? = nil
    ) throws -> AXUIElement {
        let app = AXUIElementCreateApplication(pid)
        if let windowTitle, !windowTitle.isEmpty {
            var windows = elementArrayAttribute(
                app, kAXWindowsAttribute as CFString
            )
            if windows.isEmpty {
                windows = elementArrayAttribute(
                    app, kAXChildrenAttribute as CFString
                ).filter {
                    stringAttribute(
                        $0, kAXRoleAttribute as CFString
                    ) == (kAXWindowRole as String)
                }
            }
            let matches = windows.filter {
                stringAttribute($0, kAXTitleAttribute as CFString) == windowTitle
            }
            if matches.count == 1, let match = matches.first {
                return match
            }
            if matches.count > 1 {
                throw HelperError.invalid(
                    "Multiple AX windows share title \(windowTitle) for pid \(pid)"
                )
            }
            if let windowFrame {
                let frameMatches = windows.filter { window in
                    guard
                        let position = pointAttribute(
                            window, kAXPositionAttribute as CFString
                        ),
                        let size = sizeAttribute(
                            window, kAXSizeAttribute as CFString
                        )
                    else { return false }
                    return abs(position.x - windowFrame.origin.x) <= 2
                        && abs(position.y - windowFrame.origin.y) <= 2
                        && abs(size.width - windowFrame.size.width) <= 2
                        && abs(size.height - windowFrame.size.height) <= 2
                }
                if frameMatches.count == 1, let match = frameMatches.first {
                    return match
                }
                if frameMatches.count > 1 {
                    throw HelperError.invalid(
                        "Multiple AX windows matched the selected window frame"
                    )
                }
            }
            throw HelperError.notFound(
                "AX window titled \(windowTitle) was not found for pid \(pid)"
            )
        }
        if rootMode == "focusedWindow",
           let raw = copyAttribute(app, kAXFocusedWindowAttribute as CFString),
           CFGetTypeID(raw) == AXUIElementGetTypeID()
        {
            return unsafeDowncast(raw, to: AXUIElement.self)
        }
        return app
    }

    private func requestedWindowFrame(
        _ params: [String: JSONValue]
    ) -> CGRect? {
        guard let x = params["windowX"]?.double,
              let y = params["windowY"]?.double,
              let width = params["windowWidth"]?.double,
              let height = params["windowHeight"]?.double,
              width > 0,
              height > 0
        else { return nil }
        return CGRect(x: x, y: y, width: width, height: height)
    }

    private func snapshotAX(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int else {
            throw HelperError.invalid("snapshotAX requires pid")
        }
        let maxDepth = max(1, min(params["maxDepth"]?.int ?? 8, 20))
        let maxElements = max(1, min(params["maxElements"]?.int ?? 500, 5_000))
        let rootMode = params["root"]?.string ?? "focusedWindow"
        let windowTitle = params["windowTitle"]?.string
        let windowFrame = requestedWindowFrame(params)
        let root = try rootElement(
            pid: pid_t(pid),
            rootMode: rootMode,
            windowTitle: windowTitle,
            windowFrame: windowFrame
        )
        var output: [JSONValue] = []
        var visited = Set<String>()

        func walk(_ current: AXUIElement, path: [Int], depth: Int) {
            guard output.count < maxElements, depth <= maxDepth else { return }
            let pathKey = path.map(String.init).joined(separator: ".")
            guard visited.insert(pathKey).inserted else { return }
            let position = pointAttribute(current, kAXPositionAttribute as CFString)
            let size = sizeAttribute(current, kAXSizeAttribute as CFString)
            let role = stringAttribute(current, kAXRoleAttribute as CFString)
            let subrole = stringAttribute(
                current, kAXSubroleAttribute as CFString
            )
            let roleDescription = stringAttribute(
                current, kAXRoleDescriptionAttribute as CFString
            )
            let title = stringAttribute(current, kAXTitleAttribute as CFString)
            let description = stringAttribute(
                current, kAXDescriptionAttribute as CFString
            )
            let help = stringAttribute(current, kAXHelpAttribute as CFString)
            let identifier = stringAttribute(
                current, kAXIdentifierAttribute as CFString
            )
            let value = stringAttribute(current, kAXValueAttribute as CFString)
            var item: [String: JSONValue] = [
                "path": .array(path.map { .number(Double($0)) }),
                "role": .string(role),
                "subrole": .string(subrole),
                "roleDescription": .string(roleDescription),
                "title": .string(title),
                "description": .string(description),
                "help": .string(help),
                "identifier": .string(identifier),
                "value": .string(String(value.prefix(1_000))),
                "actions": .array(actionNames(current).map(JSONValue.string)),
            ]
            if let enabled = boolAttribute(
                current, kAXEnabledAttribute as CFString
            ) {
                item["enabled"] = .bool(enabled)
            }
            if let focused = boolAttribute(
                current, kAXFocusedAttribute as CFString
            ) {
                item["focused"] = .bool(focused)
            }
            if let selected = boolAttribute(
                current, kAXSelectedAttribute as CFString
            ) {
                item["selected"] = .bool(selected)
            }
            if let position {
                item["x"] = .number(position.x)
                item["y"] = .number(position.y)
            }
            if let size {
                item["width"] = .number(size.width)
                item["height"] = .number(size.height)
            }
            output.append(.object(item))
            guard depth < maxDepth else { return }
            var children = elementArrayAttribute(
                current, kAXChildrenAttribute as CFString
            )
            if role == (kAXApplicationRole as String) {
                children += elementArrayAttribute(
                    current, kAXWindowsAttribute as CFString
                )
            }
            for (index, child) in children.enumerated() {
                guard output.count < maxElements else { return }
                walk(child, path: path + [index], depth: depth + 1)
            }
        }

        walk(root, path: [], depth: 0)
        return .object([
            "pid": .number(Double(pid)),
            "root": .string(rootMode),
            "rootTitle": .string(
                stringAttribute(root, kAXTitleAttribute as CFString)
            ),
            "rootRole": .string(
                stringAttribute(root, kAXRoleAttribute as CFString)
            ),
            "rootIdentifier": .string(
                stringAttribute(root, kAXIdentifierAttribute as CFString)
            ),
            "rootMatchedWindowTitle": .bool(
                windowTitle?.isEmpty != false
                    || stringAttribute(root, kAXTitleAttribute as CFString)
                        == windowTitle
            ),
            "elements": .array(output),
            "truncated": .bool(output.count >= maxElements),
        ])
    }

    private func captureWindow(params: [String: JSONValue]) async throws -> JSONValue {
        guard let windowID = params["windowId"]?.int else {
            throw HelperError.invalid("captureWindow requires windowId")
        }
        guard let path = params["path"]?.string, !path.isEmpty else {
            throw HelperError.invalid("captureWindow requires path")
        }
        let content = try await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: false
        )
        guard let window = content.windows.first(where: {
            Int($0.windowID) == windowID
        }) else {
            throw HelperError.notFound("Window \(windowID) not found")
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let configuration = SCStreamConfiguration()
        configuration.width = max(1, Int(window.frame.width * 2))
        configuration.height = max(1, Int(window.frame.height * 2))
        configuration.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(
            contentFilter: filter, configuration: configuration
        )
        let representation = NSBitmapImageRep(cgImage: image)
        guard let data = representation.representation(
            using: .png, properties: [:]
        ) else {
            throw HelperError.operatingSystem("Could not encode PNG")
        }
        try data.write(to: URL(fileURLWithPath: path), options: .atomic)
        return .object([
            "path": .string(path),
            "widthPixels": .number(Double(image.width)),
            "heightPixels": .number(Double(image.height)),
            "windowId": .number(Double(windowID)),
        ])
    }

    private func element(
        pid: pid_t,
        path: [Int],
        rootMode: String = "focusedWindow",
        windowTitle: String? = nil,
        windowFrame: CGRect? = nil
    ) throws -> AXUIElement {
        var current = try rootElement(
            pid: pid,
            rootMode: rootMode,
            windowTitle: windowTitle,
            windowFrame: windowFrame
        )
        for index in path {
            var raw: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(
                current, kAXChildrenAttribute as CFString, &raw
            )
            guard error == .success, let raw else {
                throw HelperError.notFound("AX element path is no longer valid")
            }
            let children: [AXUIElement]
            if CFGetTypeID(raw) == CFArrayGetTypeID() {
                let array = unsafeDowncast(raw, to: NSArray.self)
                children = array.compactMap { item in
                    let object = item as AnyObject
                    guard CFGetTypeID(object) == AXUIElementGetTypeID() else {
                        return nil
                    }
                    return unsafeDowncast(object, to: AXUIElement.self)
                }
            } else {
                children = []
            }
            guard children.indices.contains(index) else {
                throw HelperError.notFound("AX element path is no longer valid")
            }
            current = children[index]
        }
        return current
    }

    private func queriedElements(
        pid: pid_t,
        rootMode: String,
        windowTitle: String?,
        windowFrame: CGRect?,
        identifier: String,
        title: String,
        role: String
    ) throws -> [AXUIElement] {
        let root = try rootElement(
            pid: pid,
            rootMode: rootMode,
            windowTitle: windowTitle,
            windowFrame: windowFrame
        )
        var queue: [(AXUIElement, Int)] = [(root, 0)]
        var matches: [AXUIElement] = []
        var index = 0
        while index < queue.count && index < 5_000 {
            let (current, depth) = queue[index]
            index += 1
            let currentIdentifier = stringAttribute(
                current, kAXIdentifierAttribute as CFString
            )
            let currentTitle = stringAttribute(
                current, kAXTitleAttribute as CFString
            )
            let currentRole = stringAttribute(
                current, kAXRoleAttribute as CFString
            )
            if (identifier.isEmpty || currentIdentifier == identifier),
               (title.isEmpty || currentTitle == title),
               (role.isEmpty || currentRole == role)
            {
                matches.append(current)
                if matches.count > 1 {
                    return matches
                }
            }
            if depth < 20 {
                var children = elementArrayAttribute(
                    current, kAXChildrenAttribute as CFString
                )
                if currentRole == (kAXApplicationRole as String) {
                    children += elementArrayAttribute(
                        current, kAXWindowsAttribute as CFString
                    )
                }
                for child in children {
                    queue.append((child, depth + 1))
                }
            }
        }
        return matches
    }

    private func resolvedElement(
        pid: pid_t, params: [String: JSONValue]
    ) throws -> AXUIElement {
        let rootMode = params["root"]?.string ?? "focusedWindow"
        let windowTitle = params["windowTitle"]?.string
        let windowFrame = requestedWindowFrame(params)
        let identifier = params["identifier"]?.string ?? ""
        let title = params["title"]?.string ?? ""
        let role = params["role"]?.string ?? ""
        if let path = params["path"]?.ints {
            if let candidate = try? element(
                pid: pid,
                path: path,
                rootMode: rootMode,
                windowTitle: windowTitle,
                windowFrame: windowFrame
            ) {
                let candidateIdentifier = stringAttribute(
                    candidate, kAXIdentifierAttribute as CFString
                )
                let candidateTitle = stringAttribute(
                    candidate, kAXTitleAttribute as CFString
                )
                let candidateRole = stringAttribute(
                    candidate, kAXRoleAttribute as CFString
                )
                if (identifier.isEmpty || candidateIdentifier == identifier),
                   (title.isEmpty || candidateTitle == title),
                   (role.isEmpty || candidateRole == role)
                {
                    return candidate
                }
            }
        }
        if !identifier.isEmpty || !title.isEmpty || !role.isEmpty {
            let matches = try queriedElements(
                pid: pid,
                rootMode: rootMode,
                windowTitle: windowTitle,
                windowFrame: windowFrame,
                identifier: identifier,
                title: title,
                role: role
            )
            guard matches.count == 1, let match = matches.first else {
                if matches.count > 1 {
                    throw HelperError.invalid(
                        "AX query matched multiple elements"
                    )
                }
                throw HelperError.notFound("AX query did not match an element")
            }
            return match
        }
        guard let path = params["path"]?.ints else {
            throw HelperError.invalid("AX action requires path or element query")
        }
        return try element(
            pid: pid,
            path: path,
            rootMode: rootMode,
            windowTitle: windowTitle,
            windowFrame: windowFrame
        )
    }

    private func performAXAction(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int else {
            throw HelperError.invalid("performAXAction requires pid")
        }
        let action = params["action"]?.string ?? (kAXPressAction as String)
        let target = try resolvedElement(pid: pid_t(pid), params: params)
        let error = AXUIElementPerformAction(target, action as CFString)
        guard error == .success else {
            throw HelperError.operatingSystem("AX action failed with code \(error.rawValue)")
        }
        return .object([
            "performed": .string(action),
            "role": .string(stringAttribute(target, kAXRoleAttribute as CFString)),
            "title": .string(stringAttribute(target, kAXTitleAttribute as CFString)),
            "value": .string(stringAttribute(target, kAXValueAttribute as CFString)),
        ])
    }

    private func setAXValue(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int else {
            throw HelperError.invalid("setAXValue requires pid")
        }
        guard let requested = params["value"] else {
            throw HelperError.invalid("setAXValue requires value")
        }
        let attribute = params["attribute"]?.string ?? (kAXValueAttribute as String)
        let value: CFTypeRef
        switch requested {
        case let .string(raw): value = raw as CFString
        case let .number(raw): value = NSNumber(value: raw)
        case let .bool(raw): value = NSNumber(value: raw)
        default:
            throw HelperError.invalid("setAXValue supports string, number, or boolean values")
        }
        let target = try resolvedElement(pid: pid_t(pid), params: params)
        let subrole = stringAttribute(
            target, kAXSubroleAttribute as CFString
        )
        if IsSecureEventInputEnabled()
            || subrole == (kAXSecureTextFieldSubrole as String)
        {
            throw HelperError.invalid(
                "Secure text entry requires user takeover"
            )
        }
        let error = AXUIElementSetAttributeValue(
            target, attribute as CFString, value
        )
        guard error == .success else {
            throw HelperError.operatingSystem(
                "AX value update failed with code \(error.rawValue)"
            )
        }
        return .object([
            "attribute": .string(attribute),
            "value": .string(stringAttribute(target, attribute as CFString)),
        ])
    }

    private func click(
        params: [String: JSONValue], clickCount: Int = 1
    ) throws -> JSONValue {
        guard let pid = params["pid"]?.int,
              let x = params["x"]?.double,
              let y = params["y"]?.double
        else {
            throw HelperError.invalid("click requires pid, x, and y")
        }
        let point = CGPoint(x: x, y: y)
        guard
            let down = CGEvent(
                mouseEventSource: nil,
                mouseType: .leftMouseDown,
                mouseCursorPosition: point,
                mouseButton: .left
            ),
            let up = CGEvent(
                mouseEventSource: nil,
                mouseType: .leftMouseUp,
                mouseCursorPosition: point,
                mouseButton: .left
            )
        else {
            throw HelperError.operatingSystem("Could not construct mouse events")
        }
        down.setIntegerValueField(
            .mouseEventClickState, value: Int64(clickCount)
        )
        up.setIntegerValueField(
            .mouseEventClickState, value: Int64(clickCount)
        )
        down.postToPid(pid_t(pid))
        up.postToPid(pid_t(pid))
        return .object([
            "pid": .number(Double(pid)),
            "x": .number(x),
            "y": .number(y),
            "clickCount": .number(Double(clickCount)),
            "delivery": .string("cg_event_post_to_pid"),
            "deliveryVerified": .bool(false),
            "verification": .string(
                "CGEvent.postToPid confirms posting, not delivery or UI state change"
            ),
        ])
    }

    private func scroll(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int else {
            throw HelperError.invalid("scroll requires pid")
        }
        let dx = Int32(params["deltaX"]?.int ?? 0)
        let dy = Int32(params["deltaY"]?.int ?? 0)
        guard let event = CGEvent(
            scrollWheelEvent2Source: nil,
            units: .pixel,
            wheelCount: 2,
            wheel1: dy,
            wheel2: dx,
            wheel3: 0
        ) else {
            throw HelperError.operatingSystem("Could not construct scroll event")
        }
        if let x = params["x"]?.double, let y = params["y"]?.double {
            event.location = CGPoint(x: x, y: y)
        }
        event.postToPid(pid_t(pid))
        return .object([
            "pid": .number(Double(pid)),
            "deltaX": .number(Double(dx)),
            "deltaY": .number(Double(dy)),
            "delivery": .string("cg_event_post_to_pid"),
            "deliveryVerified": .bool(false),
            "verification": .string(
                "CGEvent.postToPid confirms posting, not delivery or UI state change"
            ),
        ])
    }

    private func drag(params: [String: JSONValue]) throws -> JSONValue {
        guard let pid = params["pid"]?.int,
              let points = params["points"]?.array
        else {
            throw HelperError.invalid("drag requires pid and points")
        }
        let coordinates: [CGPoint] = points.compactMap { value in
            guard let item = value.object,
                  let x = item["x"]?.double,
                  let y = item["y"]?.double
            else { return nil }
            return CGPoint(x: x, y: y)
        }
        guard coordinates.count >= 2 else {
            throw HelperError.invalid("drag requires at least two valid points")
        }
        let source = CGEventSource(stateID: .hidSystemState)
        guard let down = CGEvent(
            mouseEventSource: source,
            mouseType: .leftMouseDown,
            mouseCursorPosition: coordinates[0],
            mouseButton: .left
        ) else {
            throw HelperError.operatingSystem("Could not construct drag start")
        }
        down.postToPid(pid_t(pid))
        for point in coordinates.dropFirst() {
            guard let moved = CGEvent(
                mouseEventSource: source,
                mouseType: .leftMouseDragged,
                mouseCursorPosition: point,
                mouseButton: .left
            ) else { continue }
            moved.postToPid(pid_t(pid))
            usleep(16_000)
        }
        guard let last = coordinates.last,
              let up = CGEvent(
                  mouseEventSource: source,
                  mouseType: .leftMouseUp,
                  mouseCursorPosition: last,
                  mouseButton: .left
              )
        else {
            throw HelperError.operatingSystem("Could not construct drag end")
        }
        up.postToPid(pid_t(pid))
        return .object([
            "pid": .number(Double(pid)),
            "points": .number(Double(coordinates.count)),
            "delivery": .string("cg_event_post_to_pid"),
            "deliveryVerified": .bool(false),
            "verification": .string(
                "CGEvent.postToPid confirms posting, not delivery or UI state change"
            ),
        ])
    }

    private func key(params: [String: JSONValue]) throws -> JSONValue {
        if IsSecureEventInputEnabled() {
            throw HelperError.invalid(
                "Secure Event Input is enabled; refusing synthetic keys"
            )
        }
        guard let pid = params["pid"]?.int,
              let names = params["keys"]?.strings,
              !names.isEmpty
        else {
            throw HelperError.invalid("key requires pid and keys")
        }
        let keyCodes: [String: CGKeyCode] = [
            "return": 36, "enter": 36, "tab": 48, "space": 49,
            "delete": 51, "escape": 53, "left": 123, "right": 124,
            "down": 125, "up": 126, "home": 115, "end": 119,
            "pageup": 116, "pagedown": 121,
        ]
        let modifierFlags: [String: CGEventFlags] = [
            "cmd": .maskCommand, "command": .maskCommand,
            "shift": .maskShift, "alt": .maskAlternate,
            "option": .maskAlternate, "ctrl": .maskControl,
            "control": .maskControl,
        ]
        var flags: CGEventFlags = []
        var main = ""
        for raw in names {
            let normalized = raw.lowercased()
            if let flag = modifierFlags[normalized] {
                flags.insert(flag)
            } else {
                main = normalized
            }
        }
        guard !main.isEmpty else {
            throw HelperError.invalid("key requires one non-modifier key")
        }
        let code: CGKeyCode
        if let known = keyCodes[main] {
            code = known
        } else if let scalar = main.unicodeScalars.first,
                  scalar.value >= 97, scalar.value <= 122
        {
            let ansiCodes: [CGKeyCode] = [
                0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
                45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
            ]
            code = ansiCodes[Int(scalar.value - 97)]
        } else {
            throw HelperError.invalid("Unsupported key \(main)")
        }
        guard let down = CGEvent(
            keyboardEventSource: nil, virtualKey: code, keyDown: true
        ), let up = CGEvent(
            keyboardEventSource: nil, virtualKey: code, keyDown: false
        ) else {
            throw HelperError.operatingSystem("Could not construct key events")
        }
        down.flags = flags
        up.flags = flags
        down.postToPid(pid_t(pid))
        up.postToPid(pid_t(pid))
        return .object([
            "pid": .number(Double(pid)),
            "keys": .array(names.map(JSONValue.string)),
            "keyCode": .number(Double(code)),
            "delivery": .string("cg_event_post_to_pid"),
            "deliveryVerified": .bool(false),
            "verification": .string(
                "CGEvent.postToPid confirms posting, not delivery or UI state change"
            ),
        ])
    }

    private func typeText(params: [String: JSONValue]) throws -> JSONValue {
        if IsSecureEventInputEnabled() {
            throw HelperError.invalid(
                "Secure Event Input is enabled; refusing synthetic text"
            )
        }
        guard let pid = params["pid"]?.int,
              let text = params["text"]?.string
        else {
            throw HelperError.invalid("typeText requires pid and text")
        }
        guard
            let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
            let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false)
        else {
            throw HelperError.operatingSystem("Could not construct keyboard events")
        }
        let units = Array(text.utf16)
        units.withUnsafeBufferPointer { pointer in
            down.keyboardSetUnicodeString(
                stringLength: units.count, unicodeString: pointer.baseAddress
            )
            up.keyboardSetUnicodeString(
                stringLength: units.count, unicodeString: pointer.baseAddress
            )
        }
        down.postToPid(pid_t(pid))
        up.postToPid(pid_t(pid))
        return .object([
            "pid": .number(Double(pid)),
            "characters": .number(Double(text.count)),
            "delivery": .string("cg_event_post_to_pid"),
            "deliveryVerified": .bool(false),
            "verification": .string(
                "CGEvent.postToPid confirms posting, not delivery or UI state change"
            ),
        ])
    }
}

@main
struct Main {
    private static func write(
        _ response: Response, encoder: JSONEncoder, output: FileHandle
    ) {
        let encoded: Data
        do {
            let candidate = try encoder.encode(response)
            if candidate.count <= maximumIPCMessageBytes {
                encoded = candidate
            } else {
                encoded = try encoder.encode(
                    Response.failure(
                        response.id,
                        "Response exceeded the \(maximumIPCMessageBytes)-byte IPC cap"
                    )
                )
            }
        } catch {
            return
        }
        var framed = encoded
        framed.append(0x0A)
        output.write(framed)
    }

    private static func process(
        _ data: Data,
        helper: FridayComputerHelper,
        decoder: JSONDecoder,
        encoder: JSONEncoder,
        output: FileHandle
    ) async {
        let response: Response
        do {
            let request = try decoder.decode(Request.self, from: data)
            response = await helper.handle(request)
        } catch {
            response = .failure("", "Invalid request: \(error.localizedDescription)")
        }
        write(response, encoder: encoder, output: output)
    }

    static func main() async {
        let decoder = JSONDecoder()
        let encoder = JSONEncoder()
        let helper = FridayComputerHelper()
        let input = FileHandle.standardInput
        let output = FileHandle.standardOutput
        var buffer = Data()
        while true {
            let chunk = input.availableData
            if chunk.isEmpty {
                break
            }
            buffer.append(chunk)
            while let newline = buffer.firstIndex(of: 0x0A) {
                let line = Data(buffer[..<newline])
                buffer.removeSubrange(buffer.startIndex...newline)
                if line.count > maximumIPCMessageBytes {
                    write(
                        .failure(
                            "",
                            "Request exceeded the \(maximumIPCMessageBytes)-byte IPC cap"
                        ),
                        encoder: encoder,
                        output: output
                    )
                    continue
                }
                await process(
                    line,
                    helper: helper,
                    decoder: decoder,
                    encoder: encoder,
                    output: output
                )
            }
            if buffer.count > maximumIPCMessageBytes {
                write(
                    .failure(
                        "",
                        "Unterminated request exceeded the "
                            + "\(maximumIPCMessageBytes)-byte IPC cap"
                    ),
                    encoder: encoder,
                    output: output
                )
                return
            }
        }
        if !buffer.isEmpty {
            write(
                .failure("", "IPC request was not newline-terminated"),
                encoder: encoder,
                output: output
            )
        }
    }
}
