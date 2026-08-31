import Foundation
import Darwin
import CoreGraphics
import FridayCore
import FridayVoice

@main
struct FridayVoiceProbe {
    static func main() async {
        let voice = VoiceSession()
        let synthetic = CommandLine.arguments.contains("--synthetic")
        let pttSynthetic = CommandLine.arguments.contains("--ptt-synthetic")
        let expectedSource: ActivationSource = pttSynthetic ? .pushToTalk : .wakeWord
        let events = await voice.events()

        let passed = await withTaskGroup(of: Bool.self) { group in
            group.addTask {
                var activatedTurn: TurnID?
                for await event in events {
                    if Task.isCancelled { return false }
                    switch event {
                    case .wakeWordReady:
                        print("{\"event\":\"wake_word_ready\"}")
                        fflush(stdout)
                        if synthetic {
                            let process = Process()
                            process.executableURL = URL(fileURLWithPath: "/usr/bin/say")
                            process.arguments = ["Friday"]
                            try? process.run()
                            process.waitUntilExit()
                        } else if pttSynthetic {
                            postRightOption()
                        }
                    case let .activated(turnID, source) where source == expectedSource:
                        activatedTurn = turnID
                        print("{\"event\":\"activated\",\"source\":\"\(source.rawValue)\"}")
                        fflush(stdout)
                    case let .sealed(turnID):
                        if turnID == activatedTurn {
                            print("{\"event\":\"turn_sealed\",\"ok\":true}")
                            fflush(stdout)
                            return true
                        }
                    case let .failed(message):
                        let safe = message
                            .replacingOccurrences(of: "\\", with: "\\\\")
                            .replacingOccurrences(of: "\"", with: "\\\"")
                        print("{\"event\":\"failed\",\"error\":\"\(safe)\"}")
                        fflush(stdout)
                        return false
                    default:
                        break
                    }
                }
                return false
            }
            group.addTask {
                try? await Task.sleep(for: .seconds(45))
                return false
            }
            await voice.start()
            let value = await group.next() ?? false
            group.cancelAll()
            return value
        }
        await voice.stop()
        if !passed {
            FileHandle.standardError.write(Data("{\"ok\":false,\"error\":\"voice probe timed out\"}\n".utf8))
            exit(1)
        }
    }

    private static func postRightOption() {
        let source = CGEventSource(stateID: .hidSystemState)
        guard
            let down = CGEvent(keyboardEventSource: source, virtualKey: 61, keyDown: true),
            let up = CGEvent(keyboardEventSource: source, virtualKey: 61, keyDown: false)
        else { return }
        down.type = .flagsChanged
        down.flags = .maskAlternate
        up.type = .flagsChanged
        up.flags = []
        down.post(tap: .cghidEventTap)
        Thread.sleep(forTimeInterval: 0.2)
        up.post(tap: .cghidEventTap)
    }
}
