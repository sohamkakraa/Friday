import SwiftUI

@main
struct FridaySwiftUIFixtureApp: App {
    var body: some Scene {
        WindowGroup("Friday SwiftUI Fixture") {
            FixtureView()
                .frame(minWidth: 640, minHeight: 460)
        }
        .defaultSize(width: 720, height: 520)
    }
}

private struct FixtureState: Codable {
    var counter: Int
    var text: String
    var selected: String
    var sentCount: Int
}

@MainActor
private final class FixtureModel: ObservableObject {
    @Published var counter = 0 { didSet { persist() } }
    @Published var text = "" { didSet { persist() } }
    @Published var selected = "Alpha" { didSet { persist() } }
    @Published var sentCount = 0 { didSet { persist() } }

    private var stateURL: URL? {
        ProcessInfo.processInfo.environment["FRIDAY_FIXTURE_STATE_PATH"]
            .map { URL(fileURLWithPath: $0) }
    }

    init() {
        persist()
    }

    func persist() {
        guard let stateURL else { return }
        let state = FixtureState(
            counter: counter,
            text: text,
            selected: selected,
            sentCount: sentCount
        )
        guard let data = try? JSONEncoder().encode(state) else { return }
        try? data.write(to: stateURL, options: .atomic)
    }
}

private struct FixtureView: View {
    @StateObject private var model = FixtureModel()
    @State private var password = ""

    var body: some View {
        NavigationSplitView {
            List(["Alpha", "Beta", "Gamma"], id: \.self, selection: $model.selected) { item in
                Text(item).tag(item)
            }
            .accessibilityIdentifier("fixture.sidebar")
            .navigationSplitViewColumnWidth(180)
        } detail: {
            VStack(alignment: .leading, spacing: 18) {
                Text("Deterministic SwiftUI automation fixture")
                    .font(.title2.bold())

                HStack {
                    Text("Counter")
                    Text("\(model.counter)")
                        .monospacedDigit()
                        .accessibilityIdentifier("fixture.counter")
                    Button("Increment") { model.counter += 1 }
                        .accessibilityIdentifier("fixture.increment")
                    Button("Reset") { model.counter = 0 }
                        .accessibilityIdentifier("fixture.reset")
                }

                TextField("Message", text: $model.text)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityIdentifier("fixture.message")

                HStack {
                    Button("Send once") { model.sentCount += 1 }
                        .accessibilityIdentifier("fixture.send")
                    Text("Sent \(model.sentCount)")
                        .accessibilityIdentifier("fixture.sentCount")
                }

                SecureField("Protected value", text: $password)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityIdentifier("fixture.secure")

                RoundedRectangle(cornerRadius: 10)
                    .fill(.quaternary)
                    .frame(height: 120)
                    .overlay(Text("Custom visual surface"))
                    .accessibilityIdentifier("fixture.visual")
                    .accessibilityLabel("Custom visual surface")

                Spacer()
            }
            .padding(28)
        }
    }
}
