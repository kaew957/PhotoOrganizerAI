import Foundation

enum PhotoCategory: String, CaseIterable, Identifiable, Codable {
    case blurry = "4_Blurry_or_ClosedEyes"
    case duplicate = "3_Duplicates"
    case reviewSet = "2_Review_Sets"
    case bestPick = "1_Best_Picks"

    var id: String { rawValue }

    var shortTitle: String {
        switch self {
        case .blurry: return "เบลอ"
        case .duplicate: return "รูปซ้ำ"
        case .reviewSet: return "จัดชุด"
        case .bestPick: return "Best Picks"
        }
    }

    var defaultChecked: Bool {
        self == .blurry || self == .duplicate
    }
}

enum ScanSourceKind: String, Codable, CaseIterable, Identifiable {
    case applePhotos = "Apple Photos"
    case externalFolder = "Files / USB-C SSD"

    var id: String { rawValue }
}

struct TaskSelection: Codable, Equatable {
    var runBlur: Bool = true
    var runDuplicates: Bool = true
    var runGrouping: Bool = true

    var anySelected: Bool { runBlur || runDuplicates || runGrouping }

    var summaryLabel: String {
        var parts: [String] = []
        if runBlur { parts.append("Blur") }
        if runDuplicates { parts.append("Duplicates") }
        if runGrouping { parts.append("Set/BestPick") }
        return parts.isEmpty ? "None" : parts.joined(separator: " + ")
    }
}

struct PhotoItem: Identifiable, Codable, Hashable {
    let id: String              // PHAsset.localIdentifier OR file absolute path
    let filename: String
    let sourceKind: ScanSourceKind
    let filePath: String?       // Non-nil for externalFolder / USB-C SSD
    let assetIdentifier: String? // Non-nil for Apple Photos
    let capturedAt: Date
    let fileSize: Int64
    var sharpness: Double = 0.0
    var exposureScore: Double = 0.0
    var contrastScore: Double = 0.0
    var phash: String = ""
    var embedding: [Float] = []
    var category: PhotoCategory?
    var rejectReason: String = ""
    var setId: Int?
    var qualityScore: Double = 0.0
}

struct CachedAnalysis: Codable {
    let key: String
    let fileSize: Int64
    let mtime: TimeInterval
    var blurDone: Bool
    var sharpness: Double
    var exposureScore: Double
    var contrastScore: Double
    var phash: String
    var embedding: [Float]
}

struct ScanSessionRecord: Identifiable, Codable {
    let id: UUID
    let timestamp: Date
    let sourceLabel: String
    let sourceKind: ScanSourceKind
    let tasksRun: String
    let totalFiles: Int
    let bestCount: Int
    let setCount: Int
    let duplicateCount: Int
    let blurryCount: Int
    let status: String
    let items: [PhotoItem]
}

enum ByteFormat {
    static func format(_ bytes: Int64) -> String {
        let formatter = ByteCountFormatter()
        formatter.allowedUnits = [.useBytes, .useKB, .useMB, .useGB]
        formatter.countStyle = .file
        return formatter.string(fromByteCount: max(0, bytes))
    }
}
