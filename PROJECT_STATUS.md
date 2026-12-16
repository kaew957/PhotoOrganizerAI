# PhotoOrganizerAI — Project Status (`PROJECT_STATUS.md`)

> ไฟล์สถานะกลางของโปรเจกต์ **PhotoOrganizerAI** สำหรับให้ AI ทุกตัว (Antigravity, GitHub Copilot, Gemini) และนักพัฒนาอ่านสถานะล่าสุดตรงกันจาก GitHub (`kaew957/PhotoOrganizerAI` branch `main`)

---

## 1. เวอร์ชันล่าสุด (Current Release)
- **Version:** `v1.8.0.84` (`versionCode: 84`)
- **Repository:** `https://github.com/kaew957/PhotoOrganizerAI` (branch `main`)
- **Supported Platforms:**
  - **Windows 64-bit** (`PhotoOrganizerAI-v1.8.0.84-win64.zip` — Full AI Mode: SigLIP/ONNX + MUSIQ + OpenCV)
  - **Windows 32-bit** (`PhotoOrganizerAI-v1.8.0.84-win32.zip` — Lite Mode: OpenCV Fast, Windows 7/8/10/11 x86)
  - **Android** (`PhotoOrganizerAI-v1.8.0.84.apk` — Native Java `PhotoEngine` + `ScanService` + WebView UI)

---

## 2. ฟีเจอร์และการปรับปรุงใน `v1.8.0.84`
1. **เร่งความเร็วการตรวจรูปซ้ำและจัดชุดสำหรับคลังรูปขนาดใหญ่ (Hash Bucketing & Time Indexing)**
   - **Duplicate Detection (`core/set_grouper.py`, `PhotoEngine.java`):**
     - เปลี่ยนจากการวนเทียบทุกคู่ $O(N^2)$ มาใช้ **Size-Indexed Lazy SHA-256** ($O(1)$ lookup และอ่านไฟล์คำนวณ SHA-256 เฉพาะไฟล์ที่มีขนาดเท่ากัน) + **Pigeonhole Multi-Band pHash/dHash Prefix Bucketing** (แบ่ง 64-bit hash เป็น 4 bands x 16-bit สำหรับ `max_distance=3`) ร่วมกับ **Log-Spaced Aspect-Ratio Bucketing**
     - รับประกัน **100% Exact Recall** (ความแม่นยำเท่าเดิมทุกประการ) พร้อมลดเวลาประมวลผลคลัง 10,000+ รูปลงอย่างมหาศาล (รองรับ Python 3.8+ ฝั่ง 32-bit และ Java Android)
   - **Burst/Set Grouping (`core/set_grouper.py`, `PhotoEngine.java`):**
     - เพิ่ม **EXIF Time-Window Indexing** แบ่งช่วงเวลาที่ห่างกันเกิน `max_time_gap` ก่อนคำนวณความคล้าย และใช้ **O(1) Running Embedding Sum** แทนการคำนวณค่าเฉลี่ยใหม่ทุกรอบ
2. **การนับจำนวนรูปในโฟลเดอร์/อัลบั้มแบบโปร่งใส + ปุ่มนับจำนวนจริงทั้งหมด (Full Count)**
   - ทั้ง Windows (`web_app.py`) และ Android (`PhotoEngine.java`, `ScanService.java`):
     - หากการนับรูปหยุดตาม time budget / depth limit เพื่อป้องกันแอปค้าง จะแสดงเครื่องหมายกำกับชัดเจนว่าเป็นจำนวนโดยประมาณ เช่น **`~1,500+ รูป`**
     - เพิ่มปุ่ม **`🔢 นับจำนวนจริงทั้งหมด (Full Count)`** ทั้งในหน้าต่างเลือกโฟลเดอร์และบนแถวอัลบั้ม/โฟลเดอร์ เพื่อสั่งนับแบบละเอียดผ่าน `GET /api/folder/full-count` พร้อมแสดงเวลาที่ใช้ (ms)
3. **ความปลอดภัยก่อนย้าย/ลบไฟล์จริง (Preview Summary, Permission Error Report & Full Undo)**
   - เพิ่มหน้าต่าง **Preview Summary (`#actionPreviewModal`)** แสดงจำนวนไฟล์ ขนาดรวม ตัวอย่างรายการไฟล์ และคำเตือนสิทธิ์การเข้าถึงก่อนกด **ย้ายลงถังขยะ 30 วัน**, **ลบถาวร**, และ **เก็บงานคืนโฟลเดอร์ต้นทาง (Finalize)** ผ่าน `POST /api/gallery/action-preview` และ `POST /api/organize/finalize-preview`
   - รายงานไฟล์ที่ถูกข้ามหรือติด **`Permission Error`** แยกชัดเจน ไม่เงียบหาย
   - เพิ่มแถบ **`↩️ เลิกทำ (Undo)` (`#undoActionBar`)** ผ่าน `POST /api/action/undo` รองรับการย้อนกลับทั้งชุดการย้ายลงถังขยะ 30 วัน และการเก็บงานคืนต้นทาง (Move-back) ทั้งบน Windows และ Android
4. **ไฟล์สถานะกลาง `PROJECT_STATUS.md`**
   - สรุปเวอร์ชัน ฟีเจอร์ บั๊กที่แก้ไข ผลเทสต์/benchmark และแผนงานถัดไปในรากโปรเจกต์

---

## 3. สรุปประวัติเวอร์ชันก่อนหน้า (Recent Milestones)
- **`v1.8.0.83`**: แก้ไข SQLite Cache Persistence + Auto Schema Migration สำหรับฟิลด์ `edge_sharpness`, `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ทั้ง Python & Android + ขยาย CI matrix
- **`v1.8.0.82`**: Slide-down Navigation Menu, Strict Bokeh Gate, Scoped Cleanup (เฉพาะโฟลเดอร์ปัจจุบัน), OS Update Guide และเสียง AI เลขาผู้หญิง
- **`v1.8.0.81`**: ยกระดับ AI Folder Discovery, Blur/Bokeh/Dup/Set Engines และ Guide/Nav/Secretary UI

---

## 4. ผลการรันเทสต์และ Benchmark (`v1.8.0.84`)
- **Pytest Suite (Windows x64, Python 3.15.2):** **124 passed, 0 failed** (94.17s) — รวมชุดทดสอบใหม่ `tests/test_v1_8_0_84_perf_count_safety.py` (9 tests)
- **10,000-Photo Benchmark (`core/set_grouper.py`):**
  - **Duplicate Detection (10,000 รูป, Multi-Band pHash + Aspect-Ratio Bucketing + Lazy SHA-256):** **1,369.8 ms (~1.37 วินาที)** • Exact Recall **10/10 (100%)**
  - **Burst/Set Grouping (10,000 รูป / 2,000 ชุด, EXIF Time-Window Indexing + O(1) Running Mean):** **477.4 ms (~0.48 วินาที)**
- **CI Workflows (`.github/workflows/ci.yml`):** ครอบคลุม Windows x64 (Python 3.11), Windows x86 (Python 3.9), Ubuntu x64 (Python 3.11) และ Android JDK 17 Build & Test

---

## 5. แผนงานถัดไป (Next Roadmap)
- [ ] เพิ่ม Incremental Background Indexing สำหรับโฟลเดอร์รูปขนาด 50,000+ รูป พร้อมแถบความคืบหน้าแบบ non-blocking
- [ ] รองรับ Side-by-Side Comparison แบบ Zoom/Pan ซิงก์ 2 ภาพในหน้าดูชุดภาพและภาพซ้ำ
- [ ] เพิ่ม Export Report (CSV/JSON) สำหรับสรุปผลการคัดกรองและพื้นที่ที่ประหยัดได้ต่อเซสชัน
- [ ] ปรับปรุง Cloud Sync Resume + Conflict Resolution สำหรับ Google Drive / OneDrive / WebDAV
