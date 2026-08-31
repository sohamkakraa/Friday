import AVFoundation
import CoreGraphics
import Foundation
import FridayCore
import SpeechWakeWord

public enum VoiceEvent: Sendable, Equatable {
    case wakeWordReady
    case activated(TurnID, ActivationSource)
    case audio(TurnID, Data)
    case level(TurnID, Double)
    case sealed(TurnID)
    case pushToTalkUnavailable(String)
    case failed(String)
}

public enum VoiceSessionError: Error, LocalizedError {
    case noInputFormat
    case conversionFailed
    case wakeWordUnavailable

    public var errorDescription: String? {
        switch self {
        case .noInputFormat: "No microphone input format is available."
        case .conversionFailed: "Microphone audio conversion failed."
        case .wakeWordUnavailable: "The local wake-word model is unavailable."
        }
    }
}

public actor VoiceSession {
    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private var wakeWord: WakeWordStreamingAdapter?
    private var ptt: RightOptionMonitor?
    private var continuations: [UUID: AsyncStream<VoiceEvent>.Continuation] = [:]

    private var activeTurn: TurnID?
    private var activationSource: ActivationSource?
    private var hasSpeech = false
    private var trailingSilentFrames = 0
    private var lastLevel: Double = 0

    private let targetRate = 24_000.0
    private let wakeWordRate = 16_000.0
    private let silenceThreshold = 0.012
    private let silenceDurationSeconds = 0.8

    public init() {}

    public func events() -> AsyncStream<VoiceEvent> {
        let id = UUID()
        return AsyncStream { continuation in
            continuations[id] = continuation
            continuation.onTermination = { [weak self] _ in
                Task { await self?.removeContinuation(id) }
            }
        }
    }

    public func start() async {
        do {
            try configureAudioEngine()
            try engine.start()
        } catch {
            emit(.failed("Microphone start failed: \(error.localizedDescription)"))
            return
        }

        ptt = RightOptionMonitor(
            onPress: { [weak self] in Task { await self?.begin(.pushToTalk) } },
            onRelease: { [weak self] in Task { await self?.sealCurrentTurn() } }
        )
        if ptt?.start() != true {
            emit(.pushToTalkUnavailable("Right Option events are not arriving. Verify Input Monitoring."))
        }

        do {
            let detector = try await WakeWordDetector.fromPretrained(
                keywords: [
                    KeywordSpec(phrase: "friday", acThreshold: 0.16, boost: 0.8),
                    KeywordSpec(phrase: "hey friday", acThreshold: 0.15, boost: 0.8),
                ]
            )
            try detector.warmUp()
            wakeWord = try WakeWordStreamingAdapter(detector: detector)
            emit(.wakeWordReady)
        } catch {
            emit(.failed("Local wake-word setup failed: \(error.localizedDescription). Right Option remains available."))
        }
    }

    public func stop() {
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
        ptt?.stop()
        ptt = nil
        activeTurn = nil
        activationSource = nil
        hasSpeech = false
        trailingSilentFrames = 0
    }

    public func begin(_ source: ActivationSource) {
        guard activeTurn == nil else { return }
        let turnID = TurnID()
        activeTurn = turnID
        activationSource = source
        hasSpeech = false
        trailingSilentFrames = 0
        emit(.activated(turnID, source))
    }

    public func sealCurrentTurn() {
        guard let turnID = activeTurn else { return }
        activeTurn = nil
        activationSource = nil
        hasSpeech = false
        trailingSilentFrames = 0
        emit(.sealed(turnID))
    }

    public func cancelCurrentTurn() {
        activeTurn = nil
        activationSource = nil
        hasSpeech = false
        trailingSilentFrames = 0
    }

    public func playPCM24k(_ data: Data) throws {
        if !engine.attachedNodes.contains(player) {
            engine.attach(player)
            let format = AVAudioFormat(
                commonFormat: .pcmFormatInt16,
                sampleRate: targetRate,
                channels: 1,
                interleaved: true
            )!
            engine.connect(player, to: engine.mainMixerNode, format: format)
        }
        let frameCount = AVAudioFrameCount(data.count / MemoryLayout<Int16>.size)
        guard
            let format = AVAudioFormat(
                commonFormat: .pcmFormatInt16,
                sampleRate: targetRate,
                channels: 1,
                interleaved: true
            ),
            let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frameCount)
        else {
            throw VoiceSessionError.conversionFailed
        }
        buffer.frameLength = frameCount
        data.withUnsafeBytes { raw in
            guard let source = raw.baseAddress, let destination = buffer.int16ChannelData?[0] else { return }
            destination.update(from: source.assumingMemoryBound(to: Int16.self), count: Int(frameCount))
        }
        player.scheduleBuffer(buffer)
        if !player.isPlaying { player.play() }
    }

    public func stopPlayback() {
        player.stop()
    }

    private func configureAudioEngine() throws {
        let input = engine.inputNode
        let format = input.inputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            throw VoiceSessionError.noInputFormat
        }
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1_024, format: format) { [weak self] buffer, _ in
            guard let samples = Self.monoFloatSamples(buffer) else { return }
            let sampleRate = buffer.format.sampleRate
            Task { await self?.consume(samples: samples, sampleRate: sampleRate) }
        }
        engine.prepare()
    }

    private func consume(samples: [Float], sampleRate: Double) {
        let level = Self.rms(samples)
        if abs(level - lastLevel) > 0.015 {
            lastLevel = level
            if let turnID = activeTurn {
                emit(.level(turnID, level))
            }
        }

        let wakeSamples = Self.resample(samples, from: sampleRate, to: wakeWordRate)
        if let wakeWord {
            do {
                let detections = try wakeWord.processAudio(wakeSamples)
                if activeTurn == nil, !detections.isEmpty {
                    begin(.wakeWord)
                }
            } catch {
                emit(.failed("Wake-word inference failed: \(error.localizedDescription)"))
                self.wakeWord = nil
            }
        }

        guard let turnID = activeTurn else { return }
        let realtimeSamples = Self.resample(samples, from: sampleRate, to: targetRate)
        let data = Self.pcm16(realtimeSamples)
        emit(.audio(turnID, data))

        if level >= silenceThreshold {
            hasSpeech = true
            trailingSilentFrames = 0
        } else if hasSpeech {
            trailingSilentFrames += realtimeSamples.count
            let threshold = Int(targetRate * silenceDurationSeconds)
            if trailingSilentFrames >= threshold, activationSource == .wakeWord {
                sealCurrentTurn()
            }
        }
    }

    private func emit(_ event: VoiceEvent) {
        for continuation in continuations.values {
            continuation.yield(event)
        }
    }

    private func removeContinuation(_ id: UUID) {
        continuations.removeValue(forKey: id)
    }

    private static func monoFloatSamples(_ buffer: AVAudioPCMBuffer) -> [Float]? {
        let frames = Int(buffer.frameLength)
        guard frames > 0 else { return [] }
        switch buffer.format.commonFormat {
        case .pcmFormatFloat32:
            guard let channels = buffer.floatChannelData else { return nil }
            let channelCount = Int(buffer.format.channelCount)
            var output = [Float](repeating: 0, count: frames)
            for channel in 0..<channelCount {
                for frame in 0..<frames {
                    output[frame] += channels[channel][frame] / Float(channelCount)
                }
            }
            return output
        case .pcmFormatInt16:
            guard let channels = buffer.int16ChannelData else { return nil }
            let channelCount = Int(buffer.format.channelCount)
            var output = [Float](repeating: 0, count: frames)
            for channel in 0..<channelCount {
                for frame in 0..<frames {
                    output[frame] += Float(channels[channel][frame]) / 32_768 / Float(channelCount)
                }
            }
            return output
        default:
            return nil
        }
    }

    static func rms(_ samples: [Float]) -> Double {
        guard !samples.isEmpty else { return 0 }
        let sum = samples.reduce(0.0) { $0 + Double($1 * $1) }
        return min(sqrt(sum / Double(samples.count)) * 4, 1)
    }

    static func resample(_ samples: [Float], from sourceRate: Double, to targetRate: Double) -> [Float] {
        guard !samples.isEmpty, sourceRate > 0, targetRate > 0, sourceRate != targetRate else {
            return samples
        }
        let count = max(1, Int((Double(samples.count) * targetRate / sourceRate).rounded()))
        var output = [Float](repeating: 0, count: count)
        let scale = sourceRate / targetRate
        for index in 0..<count {
            let position = Double(index) * scale
            let lower = min(Int(position), samples.count - 1)
            let upper = min(lower + 1, samples.count - 1)
            let fraction = Float(position - Double(lower))
            output[index] = samples[lower] + (samples[upper] - samples[lower]) * fraction
        }
        return output
    }

    static func pcm16(_ samples: [Float]) -> Data {
        var values = samples.map { sample -> Int16 in
            let clipped = max(-1, min(sample, 1))
            return Int16(clipped * Float(Int16.max))
        }
        return values.withUnsafeMutableBytes { Data($0) }
    }
}

public final class RightOptionMonitor: @unchecked Sendable {
    private let onPress: @Sendable () -> Void
    private let onRelease: @Sendable () -> Void
    private var eventTap: CFMachPort?
    private var runLoopSource: CFRunLoopSource?
    private var thread: Thread?
    private let lock = NSLock()
    private var pressed = false

    public init(
        onPress: @escaping @Sendable () -> Void,
        onRelease: @escaping @Sendable () -> Void
    ) {
        self.onPress = onPress
        self.onRelease = onRelease
    }

    @discardableResult
    public func start() -> Bool {
        guard CGPreflightListenEventAccess() else { return false }
        let mask = CGEventMask(1 << CGEventType.flagsChanged.rawValue)
        let callback: CGEventTapCallBack = { _, type, event, userInfo in
            guard
                type == .flagsChanged,
                let userInfo
            else { return Unmanaged.passUnretained(event) }
            let monitor = Unmanaged<RightOptionMonitor>.fromOpaque(userInfo).takeUnretainedValue()
            monitor.handle(event)
            return Unmanaged.passUnretained(event)
        }
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .listenOnly,
            eventsOfInterest: mask,
            callback: callback,
            userInfo: Unmanaged.passUnretained(self).toOpaque()
        ) else {
            return false
        }
        let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
        eventTap = tap
        runLoopSource = source
        thread = Thread { [weak self] in
            guard let self, let source = self.runLoopSource, let tap = self.eventTap else { return }
            CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
            CGEvent.tapEnable(tap: tap, enable: true)
            CFRunLoopRun()
        }
        thread?.name = "Friday.RightOptionMonitor"
        thread?.qualityOfService = .userInteractive
        thread?.start()
        return true
    }

    public func stop() {
        if let eventTap { CGEvent.tapEnable(tap: eventTap, enable: false) }
        if let source = runLoopSource {
            CFRunLoopSourceInvalidate(source)
        }
        eventTap = nil
        runLoopSource = nil
        thread = nil
    }

    private func handle(_ event: CGEvent) {
        let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
        guard keyCode == 61 else { return }
        let isPressed = event.flags.contains(.maskAlternate)
        lock.lock()
        defer { lock.unlock() }
        guard isPressed != pressed else { return }
        pressed = isPressed
        if isPressed { onPress() } else { onRelease() }
    }
}
