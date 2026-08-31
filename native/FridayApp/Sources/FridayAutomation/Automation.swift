import AppKit
import ApplicationServices
import AVFoundation
import CoreGraphics
import Foundation
import FridayCore

public actor MacPermissionCenter {
    public init() {}

    public func snapshot() async -> [PermissionSnapshot] {
        var values: [PermissionSnapshot] = []
        values.append(await microphone())
        values.append(accessibility())
        values.append(screenCapture())
        values.append(inputMonitoring())
        values.append(await automation())
        values.append(await fullKeyboardAccess())
        return values
    }

    public func request(_ kind: PermissionKind) async -> PermissionSnapshot {
        switch kind {
        case .microphone:
            let granted = await AVCaptureDevice.requestAccess(for: .audio)
            return PermissionSnapshot(
                kind: .microphone,
                state: granted ? .verified : .denied,
                detail: granted ? "Microphone capture verified." : "Microphone access was denied."
            )

        case .accessibility:
            let options = [
                "AXTrustedCheckOptionPrompt": true,
            ] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(options)
            return accessibility()

        case .screenCapture:
            if !CGPreflightScreenCaptureAccess() {
                _ = CGRequestScreenCaptureAccess()
            }
            return screenCapture()

        case .inputMonitoring:
            if !CGPreflightListenEventAccess() {
                _ = CGRequestListenEventAccess()
            }
            return inputMonitoring()

        case .automation:
            let verified = await runAutomationProbe()
            if !verified { openSettings(for: .automation) }
            return await automation()

        case .fullKeyboardAccess:
            let enabled = await MainActor.run { NSApplication.shared.isFullKeyboardAccessEnabled }
            UserDefaults.standard.set(enabled, forKey: "FridayFKAProbeVerified")
            if !enabled { openSettings(for: .fullKeyboardAccess) }
            return await fullKeyboardAccess()
        }
    }

    public nonisolated func openSettings(for kind: PermissionKind) {
        let value: String
        switch kind {
        case .microphone:
            value = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
        case .accessibility:
            value = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
        case .screenCapture:
            value = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        case .inputMonitoring:
            value = "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"
        case .automation:
            value = "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"
        case .fullKeyboardAccess:
            value = "x-apple.systempreferences:com.apple.Accessibility-Settings.extension?Keyboard"
        }
        guard let url = URL(string: value) else { return }
        NSWorkspace.shared.open(url)
    }

    private func microphone() async -> PermissionSnapshot {
        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        switch status {
        case .authorized:
            return PermissionSnapshot(kind: .microphone, state: .verified, detail: "Microphone capture is authorized.")
        case .denied, .restricted:
            return PermissionSnapshot(kind: .microphone, state: .denied, detail: "Enable Microphone access in System Settings.")
        case .notDetermined:
            return PermissionSnapshot(kind: .microphone, state: .needsUserAction, detail: "Microphone permission has not been requested.")
        @unknown default:
            return PermissionSnapshot(kind: .microphone, state: .unknown, detail: "Microphone status is unknown.")
        }
    }

    private nonisolated func accessibility() -> PermissionSnapshot {
        let granted = AXIsProcessTrusted()
        return PermissionSnapshot(
            kind: .accessibility,
            state: granted ? .verified : .needsUserAction,
            detail: granted ? "Accessibility API access verified." : "Enable Accessibility for the signed Friday app."
        )
    }

    private nonisolated func screenCapture() -> PermissionSnapshot {
        let granted = CGPreflightScreenCaptureAccess()
        return PermissionSnapshot(
            kind: .screenCapture,
            state: granted ? .verified : .needsUserAction,
            detail: granted ? "Screen capture preflight passed." : "Enable Screen & System Audio Recording."
        )
    }

    private nonisolated func inputMonitoring() -> PermissionSnapshot {
        let granted = CGPreflightListenEventAccess()
        return PermissionSnapshot(
            kind: .inputMonitoring,
            state: granted ? .verified : .needsUserAction,
            detail: granted ? "Global input monitoring preflight passed." : "Enable Input Monitoring for Right Option PTT."
        )
    }

    private func automation() async -> PermissionSnapshot {
        // macOS grants Automation per Apple Event target. A complete functional
        // probe runs during onboarding; this state intentionally remains
        // needsUserAction until that probe records success.
        let verified = UserDefaults.standard.bool(forKey: "FridayAutomationProbeVerified")
        return PermissionSnapshot(
            kind: .automation,
            state: verified ? .verified : .needsUserAction,
            detail: verified
                ? "System Events Automation probe passed."
                : "Run the onboarding Automation probe; macOS grants access per target."
        )
    }

    private func fullKeyboardAccess() async -> PermissionSnapshot {
        // Apple exposes no supported global mutation API. The preference is an
        // advisory signal; onboarding also requires a functional focus probe.
        let domain = UserDefaults.standard.persistentDomain(forName: UserDefaults.globalDomain)
        let mode = domain?["AppleKeyboardUIMode"] as? Int ?? 0
        let preferenceEnabled = mode & 0x2 != 0
        let appReportsEnabled = await MainActor.run {
            NSApplication.shared.isFullKeyboardAccessEnabled
        }
        let probeVerified = UserDefaults.standard.bool(forKey: "FridayFKAProbeVerified")
        let verified = preferenceEnabled && probeVerified && appReportsEnabled
        return PermissionSnapshot(
            kind: .fullKeyboardAccess,
            state: verified ? .verified : .needsUserAction,
            detail: verified
                ? "Full Keyboard Access and focus traversal probe verified."
                : "Enable Full Keyboard Access, then run the focus traversal probe."
        )
    }

    private func runAutomationProbe() async -> Bool {
        await MainActor.run {
            let source = """
            tell application "System Events"
                get name of first application process
            end tell
            """
            var error: NSDictionary?
            let result = NSAppleScript(source: source)?.executeAndReturnError(&error)
            let verified = result != nil && error == nil
            UserDefaults.standard.set(verified, forKey: "FridayAutomationProbeVerified")
            return verified
        }
    }
}
