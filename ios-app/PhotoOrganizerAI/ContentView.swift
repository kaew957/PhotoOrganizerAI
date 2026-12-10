import SwiftUI
import UniformTypeIdentifiers
import WebKit

struct ContentView: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    @AppStorage("photoai_lang") private var langRaw: String = AppLanguage.th.rawValue
    @State private var selectedTab: Int = 0
    @State private var activeCategory: PhotoCategory = .blurry
    @State private var showFolderPicker = false

    private var lang: AppLanguage { AppLanguage(rawValue: langRaw) ?? .th }

    var body: some View {
        TabView(selection: $selectedTab) {
            ScanTabView(
                langRaw: $langRaw,
                showFolderPicker: $showFolderPicker,
                onJumpGallery: { cat in
                    activeCategory = cat
                    selectedTab = 1
                }
            )
            .tabItem { Label(lang.tabScan, systemImage: "sparkles") }
            .tag(0)

            GalleryTabView(activeCategory: $activeCategory)
                .tabItem { Label(lang.tabGallery, systemImage: "photo.on.rectangle.angled") }
                .tag(1)

            ConnectTabView(showFolderPicker: $showFolderPicker, onSelectedExternal: { selectedTab = 0 })
                .tabItem { Label(lang.tabConnect, systemImage: "link.circle.fill") }
                .tag(2)

            HistoryTabView(onLoadSession: { sess, openGal in
                analyzer.loadSession(sess)
                selectedTab = openGal ? 1 : 0
            })
            .tabItem { Label(lang.tabHistory, systemImage: "clock.arrow.circlepath") }
            .tag(3)
        }
        .tint(Color(red: 0.23, green: 0.51, blue: 0.96))
        .fileImporter(
            isPresented: $showFolderPicker,
            allowedContentTypes: [.folder],
            allowsMultipleSelection: false
        ) { result in
            if case .success(let urls) = result, let url = urls.first {
                analyzer.sourceKind = .externalFolder
                analyzer.selectedFolderURL = url
                analyzer.statusMessage = "เลือกโฟลเดอร์แล้ว: \(url.lastPathComponent)"
            }
        }
    }
}

// MARK: - Tab 1: Scan
struct ScanTabView: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    @Binding var langRaw: String
    @Binding var showFolderPicker: Bool
    let onJumpGallery: (PhotoCategory) -> Void

    private var isActive: Bool {
        analyzer.runState == .running || analyzer.runState == .paused || analyzer.runState == .stopping
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 14) {
                    // Source Selection Card
                    VStack(alignment: .leading, spacing: 10) {
                        Text("แหล่งรูปภาพ (iPhone / iPad / USB-C SSD)")
                            .font(.subheadline.bold())
                            .foregroundStyle(.secondary)

                        Picker("แหล่งรูป", selection: $analyzer.sourceKind) {
                            ForEach(ScanSourceKind.allCases) { kind in
                                Text(kind.rawValue).tag(kind)
                            }
                        }
                        .pickerStyle(.segmented)

                        if analyzer.sourceKind == .externalFolder {
                            HStack {
                                Text(analyzer.selectedFolderURL?.lastPathComponent ?? "ยังไม่ได้เลือกโฟลเดอร์ / USB-C SSD")
                                    .font(.footnote)
                                    .foregroundStyle(analyzer.selectedFolderURL == nil ? .secondary : .primary)
                                    .lineLimit(1)
                                Spacer()
                                Button("🔌 เลือก USB/Files") { showFolderPicker = true }
                                    .buttonStyle(.borderedProminent)
                                    .controlSize(.small)
                            }
                        } else {
                            Text("สแกนตรงจากคลังรูป Apple Photos บน iPhone/iPad (รูปที่ลบจะเข้า Recently Deleted 30 วันอัตโนมัติ)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .padding()
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 16))

                    // Tasks & Blur Threshold Card
                    VStack(alignment: .leading, spacing: 12) {
                        Text("ขั้นตอนที่ต้องการสแกน")
                            .font(.subheadline.bold())
                            .foregroundStyle(.secondary)

                        Toggle("1. คัดแยกภาพเบลอ", isOn: $analyzer.tasks.runBlur)
                        Toggle("2. ค้นหารูปซ้ำ (Perceptual Hash)", isOn: $analyzer.tasks.runDuplicates)
                        Toggle("3. จัดกลุ่มภาพชุด & คัด Best Pick", isOn: $analyzer.tasks.runGrouping)

                        VStack(alignment: .leading, spacing: 4) {
                            HStack {
                                Text("เกณฑ์ความเบลอ")
                                    .font(.footnote)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Text("\(Int(analyzer.blurThreshold))")
                                    .font(.footnote.bold())
                                    .foregroundStyle(.blue)
                            }
                            Slider(value: $analyzer.blurThreshold, in: 20...500, step: 5)
                        }
                    }
                    .padding()
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 16))

                    // Controls & Progress Card
                    VStack(spacing: 10) {
                        if analyzer.cachedCount > 0 && !isActive {
                            HStack {
                                Image(systemName: "externaldrive.badge.checkmark")
                                    .foregroundStyle(.yellow)
                                Text("พบแคชเดิม \(analyzer.cachedCount) รูป — กด 'ทำต่อ' เพื่อใช้แคช หรือ 'สแกนใหม่' เพื่อเริ่มใหม่")
                                    .font(.caption)
                                Spacer()
                            }
                            .padding(10)
                            .background(Color.yellow.opacity(0.14))
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                        }

                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
                            Button {
                                analyzer.startScan(clearCacheFirst: false)
                            } label: {
                                Label("เริ่มสแกน", systemImage: "play.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(isActive)

                            Button {
                                analyzer.pause()
                            } label: {
                                Label("หยุดชั่วคราว", systemImage: "pause.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.orange)
                            .disabled(analyzer.runState != .running)

                            Button {
                                analyzer.resume()
                            } label: {
                                Label("ทำต่อ", systemImage: "arrow.clockwise.circle.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.green)
                            .disabled(!(analyzer.runState == .paused || (!isActive && analyzer.cachedCount > 0)))

                            Button {
                                analyzer.stop()
                            } label: {
                                Label("หยุด", systemImage: "stop.fill").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.red)
                            .disabled(!(analyzer.runState == .running || analyzer.runState == .paused))

                            Button {
                                analyzer.startScan(clearCacheFirst: true)
                            } label: {
                                Label("สแกนใหม่", systemImage: "arrow.triangle.2.circlepath").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(isActive)

                            Button(role: .destructive) {
                                analyzer.clearCache()
                            } label: {
                                Label("ล้างแคช", systemImage: "trash").frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(isActive)
                        }

                        ProgressView(value: analyzer.progress)
                            .tint(.blue)
                            .padding(.top, 4)

                        Text(analyzer.statusMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)

                        // 4 Live Stat Cards
                        HStack(spacing: 8) {
                            StatPill(title: "เบลอ", count: analyzer.count(for: .blurry), color: .red) { onJumpGallery(.blurry) }
                            StatPill(title: "รูปซ้ำ", count: analyzer.count(for: .duplicate), color: .orange) { onJumpGallery(.duplicate) }
                            StatPill(title: "จัดชุด", count: analyzer.count(for: .reviewSet), color: .blue) { onJumpGallery(.reviewSet) }
                            StatPill(title: "Best", count: analyzer.count(for: .bestPick), color: .green) { onJumpGallery(.bestPick) }
                        }
                    }
                    .padding()
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 16))
                }
                .padding()
            }
            .navigationTitle("PhotoOrganizerAI")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Menu {
                        ForEach(AppLanguage.allCases) { l in
                            Button(l.displayName) { langRaw = l.rawValue }
                        }
                    } label: {
                        Label("🌐", systemImage: "globe")
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Text(analyzer.runState.rawValue)
                        .font(.caption.bold())
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Color.blue.opacity(0.2))
                        .foregroundStyle(.blue)
                        .clipShape(Capsule())
                }
            }
        }
    }
}

struct StatPill: View {
    let title: String
    let count: Int
    let color: Color
    let onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            VStack(spacing: 2) {
                Text("\(count)").font(.title3.bold()).foregroundStyle(color)
                Text(title).font(.caption2).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 10)
            .background(Color(.tertiarySystemBackground))
            .clipShape(RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Tab 2: Gallery
struct GalleryTabView: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    @Binding var activeCategory: PhotoCategory
    @State private var zoomItem: PhotoItem?
    @State private var actionFeedback: String?

    private let columns = [GridItem(.adaptive(minimum: 110), spacing: 6)]

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // Category chips
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(PhotoCategory.allCases) { cat in
                            Button {
                                activeCategory = cat
                            } label: {
                                Text("\(cat.shortTitle) (\(analyzer.count(for: cat)))")
                                    .font(.caption.bold())
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 7)
                                    .background(activeCategory == cat ? Color.blue : Color(.secondarySystemBackground))
                                    .foregroundStyle(.white)
                                    .clipShape(Capsule())
                            }
                        }
                    }
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                }

                // Select All / Clear toolbar
                HStack {
                    Text("เลือกแล้ว \(analyzer.checkedCount(for: activeCategory)) รูป (\(ByteFormat.format(analyzer.checkedBytes(for: activeCategory))))")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("เลือกทั้งหมด") { analyzer.selectAll(category: activeCategory, select: true) }
                        .font(.caption.bold())
                    Button("ล้าง") { analyzer.selectAll(category: activeCategory, select: false) }
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .padding(.horizontal)
                .padding(.bottom, 6)

                let items = analyzer.galleryItems[activeCategory] ?? []
                if items.isEmpty {
                    Spacer()
                    Text("ยังไม่มีรูปในหมวดนี้\nกดเริ่มสแกนในแท็บ 'คัดแยก'")
                        .multilineTextAlignment(.center)
                        .foregroundStyle(.secondary)
                    Spacer()
                } else {
                    ScrollView {
                        LazyVGrid(columns: columns, spacing: 6) {
                            ForEach(items) { item in
                                let isChecked = analyzer.checkedIDs[activeCategory]?.contains(item.id) == true
                                PhotoGridCell(item: item, isChecked: isChecked) {
                                    analyzer.toggleCheck(category: activeCategory, id: item.id)
                                } onTapImage: {
                                    zoomItem = item
                                }
                            }
                        }
                        .padding(.horizontal, 8)
                        .padding(.bottom, 100)
                    }
                }

                if analyzer.checkedCount(for: activeCategory) > 0 {
                    HStack {
                        VStack(alignment: .leading) {
                            Text("เลือกไว้ \(analyzer.checkedCount(for: activeCategory)) รูป").font(.caption.bold())
                            Text("ประหยัดพื้นที่ \(ByteFormat.format(analyzer.checkedBytes(for: activeCategory)))").font(.caption2).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button(role: .destructive) {
                            Task {
                                actionFeedback = await analyzer.deleteSelected(in: activeCategory)
                            }
                        } label: {
                            Label("ลงถังขยะ 30 วัน", systemImage: "trash.fill")
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.red)
                    }
                    .padding()
                    .background(.ultraThinMaterial)
                }
            }
            .navigationTitle("แกลเลอรี")
            .sheet(item: $zoomItem) { item in
                PhotoZoomSheet(item: item)
            }
            .alert("ดำเนินการแล้ว", isPresented: Binding(get: { actionFeedback != nil }, set: { if !$0 { actionFeedback = nil } })) {
                Button("ตกลง", role: .cancel) {}
            } message: {
                Text(actionFeedback ?? "")
            }
        }
    }
}

struct PhotoGridCell: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    let item: PhotoItem
    let isChecked: Bool
    let onToggle: () -> Void
    let onTapImage: () -> Void

    @State private var thumb: UIImage?

    var body: some View {
        ZStack(alignment: .topLeading) {
            Group {
                if let img = thumb {
                    Image(uiImage: img)
                        .resizable()
                        .scaledToFill()
                } else {
                    Color(.tertiarySystemBackground)
                }
            }
            .frame(minWidth: 0, maxWidth: .infinity)
            .aspectRatio(1, contentMode: .fit)
            .clipped()
            .onTapGesture(perform: onTapImage)

            Button(action: onToggle) {
                Image(systemName: isChecked ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .foregroundStyle(isChecked ? .red : .white)
                    .padding(6)
                    .background(Color.black.opacity(0.45))
                    .clipShape(Circle())
            }
            .padding(4)

            VStack {
                Spacer()
                Text("\(item.filename) • \(String(format: "%.0f", item.sharpness))")
                    .font(.system(size: 10))
                    .lineLimit(1)
                    .padding(.horizontal, 4)
                    .padding(.vertical, 3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.black.opacity(0.65))
                    .foregroundStyle(.white)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(isChecked ? Color.red : Color.clear, lineWidth: 2)
        )
        .task(id: item.id) {
            thumb = await analyzer.loadUIImage(for: item, targetSize: 280)
        }
    }
}

struct PhotoZoomSheet: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    let item: PhotoItem
    @Environment(\.dismiss) var dismiss
    @State private var fullImage: UIImage?

    var body: some View {
        NavigationStack {
            ZStack {
                Color.black.ignoresSafeArea()
                if let img = fullImage {
                    Image(uiImage: img)
                        .resizable()
                        .scaledToFit()
                } else {
                    ProgressView()
                }
            }
            .navigationTitle(item.filename)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("ปิด") { dismiss() }
                }
            }
            .task {
                fullImage = await analyzer.loadUIImage(for: item, targetSize: 1600)
            }
        }
    }
}

// MARK: - Tab 3: Connect (USB-C SSD & Wi-Fi Remote Android/Mac/PC)
struct ConnectTabView: View {
    @Binding var showFolderPicker: Bool
    let onSelectedExternal: () -> Void
    @State private var remoteURLText: String = "http://192.168.1.50:18080"
    @State private var openRemoteWeb = false

    var body: some View {
        NavigationStack {
            List {
                Section("💾 USB-C SSD / Flash Drive / External HDD / Files") {
                    Button {
                        showFolderPicker = true
                        onSelectedExternal()
                    } label: {
                        Label("เลือกโฟลเดอร์จาก USB-C SSD / Files App", systemImage: "externaldrive.connected.to.line.below")
                    }
                    Text("เสียบ SSD หรือ Flash Drive ผ่านพอร์ต USB-C ของ iPhone / iPad แล้วแตะเลือกเพื่อสแกนตรงจากไดรฟ์ได้เลย")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Section("📡 เชื่อมต่อ Android / PC / Mac (Wi-Fi / Tailscale)") {
                    TextField("http://192.168.x.x:18080 หรือ 100.x.x.x:8080", text: $remoteURLText)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button {
                        openRemoteWeb = true
                    } label: {
                        Label("เปิดหน้าควบคุมเครื่อง Android / PC / Mac", systemImage: "wifi")
                    }
                    .disabled(URL(string: remoteURLText) == nil)
                }
            }
            .navigationTitle("เชื่อมต่อ")
            .sheet(isPresented: $openRemoteWeb) {
                if let url = URL(string: remoteURLText) {
                    NavigationStack {
                        RemoteWebView(url: url)
                            .navigationTitle(url.host ?? "Remote")
                            .navigationBarTitleDisplayMode(.inline)
                            .toolbar {
                                ToolbarItem(placement: .topBarTrailing) {
                                    Button("ปิด") { openRemoteWeb = false }
                                }
                            }
                    }
                }
            }
        }
    }
}

struct RemoteWebView: UIViewRepresentable {
    let url: URL
    func makeUIView(context: Context) -> WKWebView {
        let wv = WKWebView()
        wv.load(URLRequest(url: url))
        return wv
    }
    func updateUIView(_ uiView: WKWebView, context: Context) {}
}

// MARK: - Tab 4: History
struct HistoryTabView: View {
    @EnvironmentObject var analyzer: PhotoAnalyzer
    let onLoadSession: (ScanSessionRecord, Bool) -> Void

    var body: some View {
        NavigationStack {
            List {
                if analyzer.sessions.isEmpty {
                    Text("ยังไม่มีประวัติการสแกน")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(analyzer.sessions) { sess in
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text(sess.sourceLabel).font(.headline)
                                Spacer()
                                Text(sess.status)
                                    .font(.caption.bold())
                                    .foregroundStyle(sess.status == "Completed" ? .green : .orange)
                            }
                            Text("ทั้งหมด \(sess.totalFiles) • เบลอ \(sess.blurryCount) • ซ้ำ \(sess.duplicateCount) • ชุด \(sess.setCount) • Best \(sess.bestCount)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            HStack {
                                Button("โหลดมาทำต่อ") { onLoadSession(sess, false) }
                                    .buttonStyle(.borderedProminent)
                                    .tint(.green)
                                    .controlSize(.small)
                                Button("เปิดแกลเลอรี") { onLoadSession(sess, true) }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                }
            }
            .navigationTitle("ประวัติการสแกน")
        }
    }
}
