import Foundation
import Photos
import UIKit

/// Native iOS/iPadOS Photo Analysis Engine supporting:
/// - Apple Photos Library (PHPhotoLibrary)
/// - External Folders / USB-C SSD / Flash Drives / iCloud Drive (via Security-Scoped URL)
/// - Task 1: Laplacian Blur Detection
/// - Task 2: 64-bit Perceptual dHash Duplicate Detection
/// - Task 3: Timestamp + 80-dim HSV/Spatial Burst Set Grouping & Best Pick
@MainActor
final class PhotoAnalyzer: ObservableObject {

    enum RunState: String {
        case idle = "พร้อม"
        case running = "กำลังสแกน..."
        case paused = "หยุดชั่วคราว"
        case stopping = "กำลังหยุด..."
    }

    @Published var runState: RunState = .idle
    @Published var progress: Double = 0.0
    @Published var statusMessage: String = "พร้อมใช้งาน — เลือกคลังรูปหรือโฟลเดอร์ USB-C SSD แล้วกดเริ่มสแกน"

    @Published var sourceKind: ScanSourceKind = .applePhotos
    @Published var selectedFolderURL: URL?
    @Published var tasks = TaskSelection()
    @Published var blurThreshold: Double = 100.0

    @Published var galleryItems: [PhotoCategory: [PhotoItem]] = [
        .blurry: [], .duplicate: [], .reviewSet: [], .bestPick: []
    ]
    @Published var checkedIDs: [PhotoCategory: Set<String>] = [
        .blurry: [], .duplicate: [], .reviewSet: [], .bestPick: []
    ]
    @Published var sessions: [ScanSessionRecord] = []

    private var pauseFlag = false
    private var stopFlag = false
    private var scanTask: Task<Void, Never>?

    private let supportedExt: Set<String> = ["jpg", "jpeg", "png", "webp", "heic"]
    private let phashMaxDistance = 5
    private let similarityThreshold = 0.90
    private let maxTimeGapSeconds: TimeInterval = 10.0

    init() {
        sessions = CacheStore.shared.listSessions()
    }

    var cachedCount: Int { CacheStore.shared.cachedCount() }

    func count(for category: PhotoCategory) -> Int {
        galleryItems[category]?.count ?? 0
    }

    func checkedCount(for category: PhotoCategory) -> Int {
        checkedIDs[category]?.count ?? 0
    }

    func checkedBytes(for category: PhotoCategory) -> Int64 {
        let ids = checkedIDs[category] ?? []
        let items = galleryItems[category] ?? []
        return items.filter { ids.contains($0.id) }.reduce(0) { $0 + $1.fileSize }
    }

    func toggleCheck(category: PhotoCategory, id: String) {
        var set = checkedIDs[category] ?? []
        if set.contains(id) { set.remove(id) } else { set.insert(id) }
        checkedIDs[category] = set
    }

    func selectAll(category: PhotoCategory, select: Bool) {
        if select {
            checkedIDs[category] = Set((galleryItems[category] ?? []).map { $0.id })
        } else {
            checkedIDs[category] = []
        }
    }

    func pause() {
        guard runState == .running else { return }
        pauseFlag = true
        runState = .paused
        statusMessage = "หยุดชั่วคราว — บันทึกความคืบหน้าลงแคชแล้ว"
        CacheStore.shared.flush()
    }

    func resume() {
        if runState == .paused {
            pauseFlag = false
            runState = .running
            statusMessage = "กำลังสแกนต่อ..."
        } else if runState == .idle {
            startScan(clearCacheFirst: false)
        }
    }

    func stop() {
        guard runState == .running || runState == .paused else { return }
        stopFlag = true
        pauseFlag = false
        runState = .stopping
        statusMessage = "กำลังหยุดและบันทึกแคช..."
    }

    func clearCache() {
        guard runState == .idle else { return }
        let removed = CacheStore.shared.clearCache()
        resetGallery()
        statusMessage = "ล้างแคชเรียบร้อย (\(removed) รายการ)"
    }

    func loadSession(_ session: ScanSessionRecord) {
        guard runState == .idle else { return }
        resetGallery()
        for item in session.items {
            if let cat = item.category {
                galleryItems[cat, default: []].append(item)
                if cat.defaultChecked {
                    checkedIDs[cat, default: []].insert(item.id)
                }
            }
        }
        sourceKind = session.sourceKind
        progress = session.status == "Completed" ? 1.0 : 0.0
        statusMessage = "โหลดประวัติ (\(session.sourceLabel)) กลับมาแล้ว \(session.items.count) รูป"
    }

    private func resetGallery() {
        for cat in PhotoCategory.allCases {
            galleryItems[cat] = []
            checkedIDs[cat] = []
        }
        progress = 0.0
    }

    func startScan(clearCacheFirst: Bool = false) {
        guard runState == .idle else { return }
        guard tasks.anySelected else {
            statusMessage = "กรุณาเลือกอย่างน้อย 1 ขั้นตอนการทำงาน"
            return
        }
        if clearCacheFirst {
            CacheStore.shared.clearCache()
        }
        resetGallery()
        pauseFlag = false
        stopFlag = false
        runState = .running
        statusMessage = "กำลังเตรียมข้อมูล..."

        let activeTasks = tasks
        let threshold = blurThreshold
        let srcKind = sourceKind
        let folderURL = selectedFolderURL

        scanTask = Task {
            if srcKind == .applePhotos {
                let auth = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
                guard auth == .authorized || auth == .limited else {
                    self.runState = .idle
                    self.statusMessage = "ไม่ได้รับสิทธิ์เข้าถึงคลังรูปภาพ (เปิดได้ที่ Settings → PhotoOrganizerAI → Photos)"
                    return
                }
            } else if folderURL == nil {
                self.runState = .idle
                self.statusMessage = "กรุณาเลือกโฟลเดอร์จาก Files หรือ USB-C SSD ก่อนครับ"
                return
            }

            await runPipeline(sourceKind: srcKind, folderURL: folderURL, tasks: activeTasks, threshold: threshold)
        }
    }

    private func checkPauseOrStop() async -> Bool {
        if stopFlag { return true }
        while pauseFlag && !stopFlag {
            try? await Task.sleep(nanoseconds: 100_000_000)
        }
        return stopFlag
    }

    private func runPipeline(sourceKind: ScanSourceKind, folderURL: URL?, tasks: TaskSelection, threshold: Double) async {
        var didAccessSecurityScope = false
        if let url = folderURL, sourceKind == .externalFolder {
            didAccessSecurityScope = url.startAccessingSecurityScopedResource()
        }
        defer {
            if didAccessSecurityScope, let url = folderURL {
                url.stopAccessingSecurityScopedResource()
            }
            CacheStore.shared.flush()
        }

        // 1. Collect photo items
        var items: [PhotoItem] = []
        let sourceLabel: String
        if sourceKind == .applePhotos {
            sourceLabel = "Apple Photos Library"
            let fetchOpts = PHFetchOptions()
            fetchOpts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: true)]
            let result = PHAsset.fetchAssets(with: .image, options: fetchOpts)
            result.enumerateObjects { asset, _, _ in
                let resources = PHAssetResource.assetResources(for: asset)
                let fname = resources.first?.originalFilename ?? "IMG_\(asset.localIdentifier.prefix(8)).jpg"
                let size = (resources.first?.value(forKey: "fileSize") as? Int64) ?? 0
                items.append(PhotoItem(
                    id: asset.localIdentifier,
                    filename: fname,
                    sourceKind: .applePhotos,
                    filePath: nil,
                    assetIdentifier: asset.localIdentifier,
                    capturedAt: asset.creationDate ?? asset.modificationDate ?? Date(),
                    fileSize: size
                ))
            }
        } else {
            let root = folderURL!
            sourceLabel = root.lastPathComponent
            if let enumerator = FileManager.default.enumerator(
                at: root,
                includingPropertiesForKeys: [.fileSizeKey, .contentModificationDateKey, .isRegularFileKey],
                options: [.skipsHiddenFiles]
            ) {
                while let obj = enumerator.nextObject() as? URL {
                    guard supportedExt.contains(obj.pathExtension.lowercased()) else { continue }
                    let vals = try? obj.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey, .isRegularFileKey])
                    guard vals?.isRegularFile == true else { continue }
                    let sz = Int64(vals?.fileSize ?? 0)
                    let dt = vals?.contentModificationDate ?? Date()
                    items.append(PhotoItem(
                        id: obj.path,
                        filename: obj.lastPathComponent,
                        sourceKind: .externalFolder,
                        filePath: obj.path,
                        assetIdentifier: nil,
                        capturedAt: dt,
                        fileSize: sz
                    ))
                }
            }
        }

        let total = items.count
        guard total > 0 else {
            runState = .idle
            progress = 1.0
            statusMessage = "ไม่พบไฟล์รูปภาพในแหล่งที่เลือก"
            return
        }

        // Hydrate cache
        var blurHits = 0, phashHits = 0, embHits = 0
        for i in 0..<total {
            if let cached = CacheStore.shared.get(key: items[i].id, fileSize: items[i].fileSize, mtime: items[i].capturedAt.timeIntervalSince1970) {
                items[i].sharpness = cached.sharpness
                items[i].exposureScore = cached.exposureScore
                items[i].contrastScore = cached.contrastScore
                items[i].phash = cached.phash
                items[i].embedding = cached.embedding
            }
        }

        // Stage 1: Blur Detection
        var survivorIndices: [Int] = []
        if tasks.runBlur {
            for i in 0..<total {
                if await checkPauseOrStop() {
                    finishSession(sourceLabel: sourceLabel, sourceKind: sourceKind, tasks: tasks, items: items, status: "Stopped")
                    return
                }
                let cached = CacheStore.shared.get(key: items[i].id, fileSize: items[i].fileSize, mtime: items[i].capturedAt.timeIntervalSince1970)
                if cached?.blurDone == true {
                    blurHits += 1
                } else if let cg = await loadCGImage(for: items[i], targetSize: 256) {
                    let metrics = Self.computeSharpnessMetrics(cgImage: cg)
                    items[i].sharpness = metrics.sharpness
                    items[i].exposureScore = metrics.exposure
                    items[i].contrastScore = metrics.contrast
                    saveItemCache(items[i], blurDone: true)
                }
                if items[i].sharpness < threshold {
                    items[i].category = .blurry
                    items[i].rejectReason = String(format: "ภาพเบลอ (ความคม %.1f < %.0f)", items[i].sharpness, threshold)
                    appendGalleryItem(items[i], category: .blurry)
                } else {
                    survivorIndices.append(i)
                }
                if i % 4 == 0 || i == total - 1 {
                    progress = 0.35 * Double(i + 1) / Double(total)
                    statusMessage = "ตรวจความคมชัด (\(i + 1)/\(total)): \(items[i].filename)"
                }
            }
        } else {
            survivorIndices = Array(0..<total)
        }

        // Stage 2: Duplicate Detection (64-bit dHash)
        var nonDupIndices: [Int] = []
        if tasks.runDuplicates {
            let nSurv = max(1, survivorIndices.count)
            for (step, idx) in survivorIndices.enumerated() {
                if await checkPauseOrStop() {
                    finishSession(sourceLabel: sourceLabel, sourceKind: sourceKind, tasks: tasks, items: items, status: "Stopped")
                    return
                }
                if !items[idx].phash.isEmpty {
                    phashHits += 1
                } else if let cg = await loadCGImage(for: items[idx], targetSize: 64) {
                    items[idx].phash = Self.computeDHashHex(cgImage: cg)
                    saveItemCache(items[idx], blurDone: tasks.runBlur)
                }
                if step % 4 == 0 || step == nSurv - 1 {
                    progress = 0.35 + 0.30 * Double(step + 1) / Double(nSurv)
                    statusMessage = "ค้นหารูปซ้ำ (\(step + 1)/\(nSurv)): \(items[idx].filename)"
                }
            }
            let ordered = survivorIndices.sorted {
                if items[$0].sharpness != items[$1].sharpness { return items[$0].sharpness > items[$1].sharpness }
                return items[$0].fileSize > items[$1].fileSize
            }
            var keptHashes: [UInt64] = []
            for idx in ordered {
                guard let h = UInt64(items[idx].phash, radix: 16), !items[idx].phash.isEmpty else {
                    nonDupIndices.append(idx)
                    continue
                }
                let isDup = keptHashes.contains { ($0 ^ h).nonzeroBitCount <= phashMaxDistance }
                if isDup {
                    items[idx].category = .duplicate
                    items[idx].rejectReason = "ภาพซ้ำ (Perceptual Hash)"
                    appendGalleryItem(items[idx], category: .duplicate)
                } else {
                    keptHashes.append(h)
                    nonDupIndices.append(idx)
                }
            }
        } else {
            nonDupIndices = survivorIndices
        }

        // Stage 3: Burst / Set Grouping & Best Pick
        if tasks.runGrouping {
            let nGrp = max(1, nonDupIndices.count)
            for (step, idx) in nonDupIndices.enumerated() {
                if await checkPauseOrStop() {
                    finishSession(sourceLabel: sourceLabel, sourceKind: sourceKind, tasks: tasks, items: items, status: "Stopped")
                    return
                }
                if !items[idx].embedding.isEmpty {
                    embHits += 1
                } else if let cg = await loadCGImage(for: items[idx], targetSize: 128) {
                    if items[idx].sharpness == 0 {
                        let m = Self.computeSharpnessMetrics(cgImage: cg)
                        items[idx].sharpness = m.sharpness
                        items[idx].exposureScore = m.exposure
                        items[idx].contrastScore = m.contrast
                    }
                    items[idx].embedding = Self.computeVisualEmbedding(cgImage: cg)
                    saveItemCache(items[idx], blurDone: true)
                }
                if step % 4 == 0 || step == nGrp - 1 {
                    progress = 0.65 + 0.35 * Double(step + 1) / Double(nGrp)
                    statusMessage = "จัดกลุ่มภาพชุด (\(step + 1)/\(nGrp)): \(items[idx].filename)"
                }
            }

            let chrono = nonDupIndices.sorted { items[$0].capturedAt < items[$1].capturedAt }
            var sets: [[Int]] = []
            for idx in chrono {
                if let last = sets.last, let prevIdx = last.last {
                    let gap = abs(items[idx].capturedAt.timeIntervalSince(items[prevIdx].capturedAt))
                    let sim = Self.cosineSim(items[prevIdx].embedding, items[idx].embedding)
                    if gap <= maxTimeGapSeconds && sim >= similarityThreshold {
                        sets[sets.count - 1].append(idx)
                        continue
                    }
                }
                sets.append([idx])
            }
            for (sIdx, group) in sets.enumerated() {
                let setId = sIdx + 1
                var bestIdx = group[0]
                var bestScore = -1.0
                for idx in group {
                    items[idx].setId = setId
                    let q = items[idx].sharpness * 0.7 + items[idx].contrastScore * 0.2 + items[idx].exposureScore * 0.1
                    items[idx].qualityScore = q
                    if q > bestScore {
                        bestScore = q
                        bestIdx = idx
                    }
                }
                items[bestIdx].category = .bestPick
                appendGalleryItem(items[bestIdx], category: .bestPick)
                for idx in group where idx != bestIdx {
                    items[idx].category = .reviewSet
                    appendGalleryItem(items[idx], category: .reviewSet)
                }
            }
        }

        let cacheNote = (blurHits + phashHits + embHits) > 0
            ? " (แคช Blur \(blurHits), pHash \(phashHits), Group \(embHits))"
            : ""
        finishSession(sourceLabel: sourceLabel, sourceKind: sourceKind, tasks: tasks, items: items, status: "Completed", extraNote: cacheNote)
    }

    private func finishSession(sourceLabel: String, sourceKind: ScanSourceKind, tasks: TaskSelection, items: [PhotoItem], status: String, extraNote: String = "") {
        let categorized = items.filter { $0.category != nil }
        let sess = ScanSessionRecord(
            id: UUID(),
            timestamp: Date(),
            sourceLabel: sourceLabel,
            sourceKind: sourceKind,
            tasksRun: tasks.summaryLabel,
            totalFiles: items.count,
            bestCount: count(for: .bestPick),
            setCount: count(for: .reviewSet),
            duplicateCount: count(for: .duplicate),
            blurryCount: count(for: .blurry),
            status: status,
            items: categorized
        )
        CacheStore.shared.saveSession(sess)
        CacheStore.shared.flush()
        sessions = CacheStore.shared.listSessions()
        runState = .idle
        if status == "Completed" {
            progress = 1.0
            statusMessage = "เสร็จสิ้น! สแกนทั้งหมด \(items.count) รูป\(extraNote)"
        } else {
            statusMessage = "หยุดการสแกนแล้ว (บันทึกแคชเรียบร้อย)"
        }
    }

    private func appendGalleryItem(_ item: PhotoItem, category: PhotoCategory) {
        galleryItems[category, default: []].append(item)
        if category.defaultChecked {
            checkedIDs[category, default: []].insert(item.id)
        }
    }

    private func saveItemCache(_ item: PhotoItem, blurDone: Bool) {
        CacheStore.shared.upsert(CachedAnalysis(
            key: item.id,
            fileSize: item.fileSize,
            mtime: item.capturedAt.timeIntervalSince1970,
            blurDone: blurDone,
            sharpness: item.sharpness,
            exposureScore: item.exposureScore,
            contrastScore: item.contrastScore,
            phash: item.phash,
            embedding: item.embedding
        ))
    }

    /// Move selected items to iOS Recently Deleted (30-day native trash) or delete external files.
    func deleteSelected(in category: PhotoCategory) async -> String {
        let ids = checkedIDs[category] ?? []
        let targets = (galleryItems[category] ?? []).filter { ids.contains($0.id) }
        guard !targets.isEmpty else { return "ยังไม่ได้เลือกรูปภาพ" }

        let assetIDs = targets.compactMap { $0.assetIdentifier }
        var removedCount = 0

        if !assetIDs.isEmpty {
            let assets = PHAsset.fetchAssets(withLocalIdentifiers: assetIDs, options: nil)
            do {
                try await PHPhotoLibrary.shared().performChanges {
                    PHAssetChangeRequest.deleteAssets(assets)
                }
                removedCount += assets.count
            } catch {
                return "ไม่สามารถย้ายลงถังขยะ iOS ได้: \(error.localizedDescription)"
            }
        }

        for item in targets where item.filePath != nil {
            if let p = item.filePath {
                do {
                    try FileManager.default.removeItem(atPath: p)
                    removedCount += 1
                } catch {}
            }
        }

        galleryItems[category]?.removeAll { ids.contains($0.id) }
        checkedIDs[category] = []
        return "ย้ายลงถังขยะ 30 วัน / ลบเรียบร้อย \(removedCount) รูป"
    }

    // MARK: - Image Loading & Native Analysis
    func loadUIImage(for item: PhotoItem, targetSize: CGFloat) async -> UIImage? {
        if let cg = await loadCGImage(for: item, targetSize: Int(targetSize)) {
            return UIImage(cgImage: cg)
        }
        return nil
    }

    private func loadCGImage(for item: PhotoItem, targetSize: Int) async -> CGImage? {
        if let assetID = item.assetIdentifier {
            let fetch = PHAsset.fetchAssets(withLocalIdentifiers: [assetID], options: nil)
            guard let asset = fetch.firstObject else { return nil }
            return await withCheckedContinuation { cont in
                let opts = PHImageRequestOptions()
                opts.deliveryMode = .fastFormat
                opts.resizeMode = .fast
                opts.isNetworkAccessAllowed = true
                opts.isSynchronous = false
                var resumed = false
                PHImageManager.default().requestImage(
                    for: asset,
                    targetSize: CGSize(width: targetSize, height: targetSize),
                    contentMode: .aspectFit,
                    options: opts
                ) { img, _ in
                    guard !resumed else { return }
                    resumed = true
                    cont.resume(returning: img?.cgImage)
                }
            }
        }
        if let path = item.filePath {
            let url = URL(fileURLWithPath: path)
            guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
            let opts: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceThumbnailMaxPixelSize: targetSize,
                kCGImageSourceCreateThumbnailWithTransform: true
            ]
            return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
        }
        return nil
    }

    private static func renderRGBA(cgImage: CGImage, width: Int, height: Int) -> [UInt8]? {
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        guard let ctx = CGContext(
            data: &bytes,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width * 4,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return nil }
        ctx.interpolationQuality = .low
        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: width, height: height))
        return bytes
    }

    private static func computeSharpnessMetrics(cgImage: CGImage) -> (sharpness: Double, exposure: Double, contrast: Double) {
        let w = min(256, max(16, cgImage.width))
        let h = min(256, max(16, cgImage.height))
        guard let rgba = renderRGBA(cgImage: cgImage, width: w, height: h) else { return (0, 0, 0) }
        var gray = [Double](repeating: 0, count: w * h)
        var sumG = 0.0, sumG2 = 0.0
        for i in 0..<(w * h) {
            let b = i * 4
            let g = 0.299 * Double(rgba[b]) + 0.587 * Double(rgba[b + 1]) + 0.114 * Double(rgba[b + 2])
            gray[i] = g
            sumG += g
            sumG2 += g * g
        }
        let n = Double(w * h)
        let meanG = sumG / n
        let stdG = sqrt(max(0, (sumG2 / n) - meanG * meanG))
        let exposure = max(0, 100.0 - abs(meanG - 128.0) * 0.8)
        let contrast = min(100.0, stdG * 1.4)

        var sumL = 0.0, sumL2 = 0.0, cnt = 0
        for y in 1..<(h - 1) {
            let row = y * w
            for x in 1..<(w - 1) {
                let idx = row + x
                let lap = 4.0 * gray[idx] - gray[idx - 1] - gray[idx + 1] - gray[idx - w] - gray[idx + w]
                sumL += lap
                sumL2 += lap * lap
                cnt += 1
            }
        }
        guard cnt > 0 else { return (0, exposure, contrast) }
        let meanL = sumL / Double(cnt)
        let variance = max(0, (sumL2 / Double(cnt)) - meanL * meanL)
        return (variance, exposure, contrast)
    }

    private static func computeDHashHex(cgImage: CGImage) -> String {
        guard let rgba = renderRGBA(cgImage: cgImage, width: 9, height: 8) else { return "" }
        var hash: UInt64 = 0
        var bit = 0
        for y in 0..<8 {
            for x in 0..<8 {
                let i1 = (y * 9 + x) * 4
                let i2 = (y * 9 + x + 1) * 4
                let g1 = Int(rgba[i1]) * 30 + Int(rgba[i1 + 1]) * 59 + Int(rgba[i1 + 2]) * 11
                let g2 = Int(rgba[i2]) * 30 + Int(rgba[i2 + 1]) * 59 + Int(rgba[i2 + 2]) * 11
                if g1 > g2 { hash |= (1 << UInt64(bit)) }
                bit += 1
            }
        }
        return String(format: "%016llx", hash)
    }

    private static func computeVisualEmbedding(cgImage: CGImage) -> [Float] {
        guard let rgba = renderRGBA(cgImage: cgImage, width: 64, height: 64) else { return [] }
        var hist = [Float](repeating: 0, count: 32)
        for i in 0..<(64 * 64) {
            let b = i * 4
            let r = Float(rgba[b]) / 255.0
            let g = Float(rgba[b + 1]) / 255.0
            let bl = Float(rgba[b + 2]) / 255.0
            let mx = max(r, max(g, bl))
            let mn = min(r, min(g, bl))
            let d = mx - mn
            var h: Float = 0
            if d > 1e-5 {
                if mx == r { h = ((g - bl) / d).truncatingRemainder(dividingBy: 6) }
                else if mx == g { h = ((bl - r) / d) + 2 }
                else { h = ((r - g) / d) + 4 }
                h *= 60
                if h < 0 { h += 360 }
            }
            let s: Float = mx > 1e-5 ? (d / mx) : 0
            let v: Float = mx
            hist[min(15, max(0, Int(h / 360.0 * 16.0)))] += 1
            hist[16 + min(7, max(0, Int(s * 8.0)))] += 1
            hist[24 + min(7, max(0, Int(v * 8.0)))] += 1
        }
        normalize(&hist)

        var spatial = [Float](repeating: 0, count: 48)
        if let sRgba = renderRGBA(cgImage: cgImage, width: 4, height: 4) {
            var k = 0
            for i in 0..<16 {
                spatial[k] = Float(sRgba[i * 4]) / 255.0; k += 1
                spatial[k] = Float(sRgba[i * 4 + 1]) / 255.0; k += 1
                spatial[k] = Float(sRgba[i * 4 + 2]) / 255.0; k += 1
            }
            normalize(&spatial)
        }
        var vec = hist.map { $0 * 0.65 } + spatial.map { $0 * 0.75 }
        normalize(&vec)
        return vec
    }

    private static func normalize(_ v: inout [Float]) {
        let sum = v.reduce(Float(0)) { $0 + $1 * $1 }
        let norm = sqrt(sum)
        if norm > 1e-8 {
            for i in v.indices { v[i] /= norm }
        }
    }

    private static func cosineSim(_ a: [Float], _ b: [Float]) -> Double {
        guard !a.isEmpty, a.count == b.count else { return 0 }
        var dot: Float = 0
        for i in a.indices { dot += a[i] * b[i] }
        return Double(dot)
    }
}
