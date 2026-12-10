import SwiftUI

@main
struct PhotoOrganizerAIApp: App {
    @StateObject private var analyzer = PhotoAnalyzer()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(analyzer)
                .preferredColorScheme(.dark)
        }
    }
}
