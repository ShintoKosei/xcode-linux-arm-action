import SwiftUI

struct ContentView: View {
    @State private var buildCheckCount = 0

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "checkmark.seal.fill")
                .imageScale(.large)
                .foregroundStyle(.tint)
            Text("SmokeSwiftUIApp")
                .font(.headline)
            Text("Checks: \(buildCheckCount)")
                .font(.subheadline)
            Button("Increment") {
                buildCheckCount += 1
            }
        }
        .padding()
    }
}
