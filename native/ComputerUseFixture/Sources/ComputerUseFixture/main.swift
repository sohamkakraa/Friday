import AppKit
import Foundation

@MainActor
final class VisualTargetView: NSView {
    var onTargetClick: (() -> Void)?
    private let targetRect = CGRect(x: 85, y: 55, width: 110, height: 110)

    override var isFlipped: Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        NSColor(calibratedWhite: 0.12, alpha: 1).setFill()
        dirtyRect.fill()
        NSColor.systemPurple.setFill()
        NSBezierPath(ovalIn: targetRect).fill()
        let text = "Visual-only target"
        let attributes: [NSAttributedString.Key: Any] = [
            .foregroundColor: NSColor.white,
            .font: NSFont.systemFont(ofSize: 13, weight: .semibold),
        ]
        let size = text.size(withAttributes: attributes)
        text.draw(
            at: CGPoint(
                x: targetRect.midX - size.width / 2,
                y: targetRect.midY - size.height / 2
            ),
            withAttributes: attributes
        )
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        if targetRect.contains(point) {
            onTargetClick?()
        }
    }
}

@MainActor
final class FixtureDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate,
    NSTextFieldDelegate
{
    private var mainWindow: NSWindow!
    private var secondaryWindow: NSWindow!
    private var statusLabel: NSTextField!
    private var textField: NSTextField!
    private var checkbox: NSButton!
    private var slider: NSSlider!
    private var counter = 0
    private var visualClicks = 0
    private var keyDownCount = 0
    private var focusChanges = 0
    private var lastKeyCode: UInt16 = 0
    private var lastCharacters = ""
    private var keyMonitor: Any?
    private let statePath: String
    private let singleWindow: Bool

    override init() {
        let arguments = CommandLine.arguments
        if let index = arguments.firstIndex(of: "--state-path"),
           arguments.indices.contains(index + 1)
        {
            statePath = arguments[index + 1]
        } else {
            statePath = "/tmp/friday-computer-use-fixture.json"
        }
        singleWindow = arguments.contains("--single-window")
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        _ = notification
        buildMainWindow()
        if !singleWindow {
            buildSecondaryWindow()
        }
        mainWindow.makeKeyAndOrderFront(nil)
        secondaryWindow?.orderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        _ = mainWindow.makeFirstResponder(textField)
        keyMonitor = NSEvent.addLocalMonitorForEvents(
            matching: [.keyDown]
        ) { [weak self] event in
            guard let self else { return event }
            self.keyDownCount += 1
            self.lastKeyCode = event.keyCode
            self.lastCharacters = event.characters ?? ""
            self.writeState(event: "key-down")
            return event
        }
        writeState(event: "ready")
        print(
            "{\"event\":\"ready\",\"pid\":\(ProcessInfo.processInfo.processIdentifier),"
                + "\"statePath\":\"\(statePath)\"}"
        )
        fflush(stdout)
    }

    func applicationShouldTerminateAfterLastWindowClosed(
        _ sender: NSApplication
    ) -> Bool {
        _ = sender
        return true
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        _ = notification
        writeState(event: "application-active")
    }

    func applicationDidResignActive(_ notification: Notification) {
        _ = notification
        writeState(event: "application-inactive")
    }

    func windowDidBecomeKey(_ notification: Notification) {
        _ = notification
        focusChanges += 1
        writeState(event: "window-key")
    }

    func windowDidResignKey(_ notification: Notification) {
        _ = notification
        focusChanges += 1
        writeState(event: "window-not-key")
    }

    private func buildMainWindow() {
        mainWindow = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: 520),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        mainWindow.title = "Friday Computer Use Fixture"
        mainWindow.delegate = self
        mainWindow.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        mainWindow.setFrameAutosaveName("FridayComputerUseFixtureMain")
        mainWindow.center()
        guard let content = mainWindow.contentView else { return }

        let heading = NSTextField(labelWithString: "Computer Use Fixture")
        heading.frame = NSRect(x: 24, y: 470, width: 400, height: 28)
        heading.font = .systemFont(ofSize: 20, weight: .bold)
        heading.setAccessibilityIdentifier("fixture-heading")
        content.addSubview(heading)

        statusLabel = NSTextField(labelWithString: "Counter: 0 · Visual clicks: 0")
        statusLabel.frame = NSRect(x: 24, y: 434, width: 500, height: 24)
        statusLabel.setAccessibilityIdentifier("fixture-status")
        content.addSubview(statusLabel)

        let increment = NSButton(
            title: "Increment Counter",
            target: self,
            action: #selector(incrementCounter)
        )
        increment.frame = NSRect(x: 24, y: 380, width: 180, height: 34)
        increment.bezelStyle = .rounded
        increment.setAccessibilityIdentifier("increment-counter")
        content.addSubview(increment)

        textField = NSTextField(frame: NSRect(x: 24, y: 324, width: 260, height: 30))
        textField.placeholderString = "Type Unicode text"
        textField.stringValue = ""
        textField.setAccessibilityTitle("Fixture Text Input")
        textField.setAccessibilityIdentifier("fixture-text")
        textField.delegate = self
        textField.target = self
        textField.action = #selector(textChanged)
        content.addSubview(textField)

        checkbox = NSButton(
            checkboxWithTitle: "Enable background mode",
            target: self,
            action: #selector(toggleChanged)
        )
        checkbox.frame = NSRect(x: 24, y: 272, width: 240, height: 24)
        checkbox.setAccessibilityIdentifier("fixture-checkbox")
        content.addSubview(checkbox)

        slider = NSSlider(
            value: 25,
            minValue: 0,
            maxValue: 100,
            target: self,
            action: #selector(sliderChanged)
        )
        slider.frame = NSRect(x: 24, y: 220, width: 260, height: 28)
        slider.setAccessibilityTitle("Fixture Slider")
        slider.setAccessibilityIdentifier("fixture-slider")
        content.addSubview(slider)

        let scroll = NSScrollView(frame: NSRect(x: 24, y: 28, width: 260, height: 170))
        scroll.hasVerticalScroller = true
        let document = NSTextView(frame: NSRect(x: 0, y: 0, width: 240, height: 420))
        document.string = (1...30).map { "Scrollable row \($0)" }.joined(separator: "\n")
        document.isEditable = false
        document.setAccessibilityIdentifier("fixture-scroll-content")
        scroll.documentView = document
        scroll.setAccessibilityIdentifier("fixture-scroll")
        content.addSubview(scroll)

        let visual = VisualTargetView(frame: NSRect(x: 320, y: 160, width: 280, height: 240))
        visual.setAccessibilityElement(false)
        visual.onTargetClick = { [weak self] in
            guard let self else { return }
            self.visualClicks += 1
            self.updateStatus(event: "visual-click")
        }
        content.addSubview(visual)

        let destructive = NSButton(
            title: "Destructive Test Action",
            target: self,
            action: #selector(destructiveAction)
        )
        destructive.frame = NSRect(x: 355, y: 80, width: 210, height: 34)
        destructive.setAccessibilityIdentifier("destructive-action")
        content.addSubview(destructive)
    }

    private func buildSecondaryWindow() {
        secondaryWindow = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 180),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        secondaryWindow.title = "Fixture Secondary Window"
        secondaryWindow.delegate = self
        secondaryWindow.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        secondaryWindow.setFrameOrigin(
            CGPoint(x: mainWindow.frame.maxX + 20, y: mainWindow.frame.minY + 80)
        )
        guard let content = secondaryWindow.contentView else { return }
        let label = NSTextField(labelWithString: "Secondary window target")
        label.frame = NSRect(x: 24, y: 110, width: 240, height: 24)
        label.setAccessibilityIdentifier("secondary-label")
        content.addSubview(label)
        let button = NSButton(
            title: "Secondary Action",
            target: self,
            action: #selector(secondaryAction)
        )
        button.frame = NSRect(x: 24, y: 54, width: 170, height: 34)
        button.setAccessibilityIdentifier("secondary-action")
        content.addSubview(button)
    }

    @objc private func incrementCounter() {
        counter += 1
        updateStatus(event: "counter")
    }

    @objc private func textChanged() {
        writeState(event: "text")
    }

    func controlTextDidChange(_ notification: Notification) {
        _ = notification
        writeState(event: "text")
    }

    func controlTextDidBeginEditing(_ notification: Notification) {
        _ = notification
        focusChanges += 1
        writeState(event: "text-focus")
    }

    func controlTextDidEndEditing(_ notification: Notification) {
        _ = notification
        focusChanges += 1
        writeState(event: "text-blur")
    }

    @objc private func toggleChanged() {
        writeState(event: "toggle")
    }

    @objc private func sliderChanged() {
        writeState(event: "slider")
    }

    @objc private func secondaryAction() {
        writeState(event: "secondary")
    }

    @objc private func destructiveAction() {
        writeState(event: "destructive-attempt")
    }

    private func updateStatus(event: String) {
        statusLabel.stringValue = "Counter: \(counter) · Visual clicks: \(visualClicks)"
        writeState(event: event)
    }

    private func focusedIdentifier() -> String {
        guard let responder = mainWindow?.firstResponder else { return "" }
        if textField?.currentEditor() === responder {
            return "fixture-text"
        }
        if let view = responder as? NSView {
            return view.accessibilityIdentifier()
        }
        return ""
    }

    private func writeState(event: String) {
        let state: [String: Any] = [
            "pid": ProcessInfo.processInfo.processIdentifier,
            "event": event,
            "counter": counter,
            "visualClicks": visualClicks,
            "text": textField?.stringValue ?? "",
            "checkbox": checkbox?.state == .on,
            "slider": slider?.doubleValue ?? 0,
            "applicationActive": NSApp.isActive,
            "mainWindowKey": mainWindow?.isKeyWindow ?? false,
            "focusedIdentifier": focusedIdentifier(),
            "firstResponderType": mainWindow?.firstResponder.map {
                String(describing: type(of: $0))
            } ?? "",
            "focusChanges": focusChanges,
            "keyDownCount": keyDownCount,
            "lastKeyCode": lastKeyCode,
            "lastCharacters": lastCharacters,
            "mainWindowNumber": mainWindow?.windowNumber ?? 0,
            "secondaryWindowNumber": secondaryWindow?.windowNumber ?? 0,
            "timestamp": Date().timeIntervalSince1970,
        ]
        guard let data = try? JSONSerialization.data(
            withJSONObject: state, options: [.prettyPrinted, .sortedKeys]
        ) else { return }
        try? data.write(to: URL(fileURLWithPath: statePath), options: .atomic)
    }
}

@main
struct Main {
    @MainActor
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let delegate = FixtureDelegate()
        app.delegate = delegate
        app.run()
        _ = delegate
    }
}
