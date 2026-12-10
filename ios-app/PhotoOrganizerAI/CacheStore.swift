import Foundation

/// Thread-safe persistent JSON cache & scan history store in Application Support.
final class CacheStore {
    static let shared = CacheStore()

    private let queue = DispatchQueue(label: "com.kaew957.photoorganizerai.cache", qos: .utility)
    private let cacheURL: URL
    private let sessionsURL: URL
    private var analysisMap: [String: CachedAnalysis] = [:]
    private var sessions: [ScanSessionRecord] = []

    private init() {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = appSupport.appendingPathComponent("PhotoOrganizerAI", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        self.cacheURL = dir.appendingPathComponent("photo_cache.json")
        self.sessionsURL = dir.appendingPathComponent("scan_sessions.json")
        loadFromDisk()
    }

    private func loadFromDisk() {
        if let data = try? Data(contentsOf: cacheURL),
           let decoded = try? JSONDecoder().decode([String: CachedAnalysis].self, from: data) {
            analysisMap = decoded
        }
        if let data = try? Data(contentsOf: sessionsURL),
           let decoded = try? JSONDecoder().decode([ScanSessionRecord].self, from: data) {
            sessions = decoded
        }
    }

    func get(key: String, fileSize: Int64, mtime: TimeInterval) -> CachedAnalysis? {
        queue.sync {
            guard let item = analysisMap[key] else { return nil }
            if item.fileSize == fileSize && abs(item.mtime - mtime) < 2.0 {
                return item
            }
            return nil
        }
    }

    func upsert(_ entry: CachedAnalysis) {
        queue.sync {
            analysisMap[entry.key] = entry
        }
    }

    func flush() {
        queue.sync {
            if let data = try? JSONEncoder().encode(analysisMap) {
                try? data.write(to: cacheURL, options: .atomic)
            }
        }
    }

    func cachedCount() -> Int {
        queue.sync { analysisMap.count }
    }

    @discardableResult
    func clearCache() -> Int {
        queue.sync {
            let n = analysisMap.count
            analysisMap.removeAll()
            try? FileManager.default.removeItem(at: cacheURL)
            return n
        }
    }

    func saveSession(_ session: ScanSessionRecord) {
        queue.sync {
            sessions.removeAll { $0.id == session.id }
            sessions.insert(session, at: 0)
            if sessions.count > 40 {
                sessions = Array(sessions.prefix(40))
            }
            if let data = try? JSONEncoder().encode(sessions) {
                try? data.write(to: sessionsURL, options: .atomic)
            }
        }
    }

    func listSessions() -> [ScanSessionRecord] {
        queue.sync { sessions }
    }
}
