# PhotoOrganizerAI — Project Status (`PROJECT_STATUS.md`)

> ไฟล์สถานะกลางของโปรเจกต์ **PhotoOrganizerAI** สำหรับให้ AI ทุกตัว (Antigravity, GitHub Copilot, Gemini) และนักพัฒนาอ่านสถานะล่าสุดตรงกันจาก GitHub (`kaew957/PhotoOrganizerAI` branch `main`)

---

## 1. เวอร์ชันล่าสุด (Current Release)
- **Version:** `v1.8.0.85` (`versionCode: 85`)
- **Repository:** `https://github.com/kaew957/PhotoOrganizerAI` (branch `main`)
- **Supported Platforms:**
  - **Windows 64-bit** (`PhotoOrganizerAI-v1.8.0.85-win64.zip` — Full AI Mode: SigLIP/ONNX + MUSIQ + OpenCV)
  - **Windows 32-bit** (`PhotoOrganizerAI-v1.8.0.85-win32.zip` — Lite Mode: OpenCV Fast, Windows 7/8/10/11 x86)
  - **Android** (`PhotoOrganizerAI-v1.8.0.85.apk` — Native Java `PhotoEngine` + `ScanService` + WebView UI)

---

## 2. ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.85`
1. **แก้บั๊กขอบเขต Aspect-Ratio Bucketing (`core/set_grouper.py`, `PhotoEngine.java`) — Exact Recall 100%**
   - แก้สูตรขนาด Bucket สัดส่วนภาพจาก `log(1 + d)` เป็น `-log(1 - d) * (1 + 1e-9)` เพื่อให้สอดคล้องกับเงื่อนไข `|ar1 - ar2| / max(ar1, ar2) <= d` ของ `_aspect_ratios_close()` ทุกคู่แบบคณิตศาสตร์ 100%
   - ตรวจสอบ Adjacent Buckets (`bin - 1`, `bin`, `bin + 1`, `None/UNKNOWN`) ร่วมด้วยเสมอ ไม่มีภาพคู่ใดตกหล่นตรงรอยต่อของ Bucket
2. **ปรับปรุงการตรวจ SHA-256 สำหรับกลุ่มไฟล์ขนาดเท่ากันจำนวนมากเป็น $O(N)$ (`core/set_grouper.py`, `PhotoEngine.java`)**
   - ใช้ `seen_sizes` + `size_pending_sha` + `sha_groups` (`sha256 -> [indices]`) ทำให้ไฟล์แต่ละไฟล์ในกลุ่มขนาดเท่ากันถูกคำนวณ SHA-256 เพียงครั้งเดียวและค้นหาซ้ำใน $O(1)$ แทนการวนเทียบแบบ $O(N^2)$
   - เพิ่มชุด Benchmark ทดสอบไฟล์ขนาดเท่ากัน 5,000 ไฟล์ (ยืนยันจำนวนการแฮช $\le N$ และเวลาทำงาน $< 2$ วินาที)
3. **ป้องกันการเขียนทับไฟล์ปลายทางตอนกด Undo (Safe Undo Collision Handling — Python & Android)**
   - เพิ่ม `safe_restore_move()` / `_unique_restore_path()` ใน `core/trash_manager.py`, `web_app.py` และ `safeMoveForRestore()` / `uniqueRestoreFile()` ใน `PhotoEngine.java`
   - ก่อนย้ายไฟล์กลับคืนทั้งระบบ Trash Restore และ Undo Finalize จะตรวจสอบไฟล์ปลายทางก่อนเสมอ หากมีไฟล์ใหม่เกิดขึ้นอยู่แล้วจะเปลี่ยนชื่ออัตโนมัติเป็น `<stem>_restored<ext>` (หรือ `_restored_2`, ...) แทนการเขียนทับ
   - กรณีคัดลอกข้ามไดรฟ์/พาร์ติชัน จะตรวจสอบขนาดไฟล์และ SHA-256 ให้ตรงกันก่อนเท่านั้นจึงลบไฟล์ต้นทางในถังขยะ
4. **แก้ไขสาเหตุ GitHub Actions CI ล้มบน Windows x86 และ x64 (Issue #22)**
   - **Windows x86 (Python 3.9):** เปลี่ยนการอ่าน pHash จากแคชใน `find_duplicates_phash()` เป็นการแปลง hex โดยตรงด้วย pure-Python arbitrary-precision `int(raw_hex, 16)` (`_parse_phash_hex()`) หลีกเลี่ยง `imagehash.hex_to_hash()` ที่มีปัญหาบน 32-bit/NumPy และเร็วขึ้นหลายเท่า
   - **Windows x64 (`tests/test_scan_history.py`):** จัดการ Debounce Timer (`SEARCH_DEBOUNCE_MS`) ของช่องค้นหาประวัติให้ flush อย่างแม่นยำใน `main.py` (`_execute_debounced_history_search()`) และชุดทดสอบ `tests/test_scan_history.py`

---

## 3. สรุปประวัติเวอร์ชันก่อนหน้า (Recent Milestones)
- **`v1.8.0.84`**: Hash Bucketing & EXIF Time Indexing (10,000+ รูป), การนับจำนวนรูปโปร่งใส (`~1,500+ รูป`) + ปุ่ม Full Count, Preview Summary + Permission Error Report + 1-Click Undo และ `PROJECT_STATUS.md`
- **`v1.8.0.83`**: แก้ไข SQLite Cache Persistence + Auto Schema Migration สำหรับฟิลด์ `edge_sharpness`, `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ทั้ง Python & Android + ขยาย CI matrix
- **`v1.8.0.82`**: Slide-down Navigation Menu, Strict Bokeh Gate, Scoped Cleanup (เฉพาะโฟลเดอร์ปัจจุบัน), OS Update Guide และเสียง AI เลขาผู้หญิง
- **`v1.8.0.81`**: ยกระดับ AI Folder Discovery, Blur/Bokeh/Dup/Set Engines และ Guide/Nav/Secretary UI

---

## 4. ผลการรันเทสต์และ Benchmark (`v1.8.0.85`)
- **Pytest Suite (Windows x64, Python 3.15.2):** **133 passed, 0 failed** — รวมชุดทดสอบใหม่ `tests/test_v1_8_0_85_bucketing_sha_undo_ci.py` (9 tests: Boundary Aspect-Ratio Recall, 5,000 Same-Size O(N) SHA-256 Grouping, Safe Undo Collision Handling, 32-bit/Python 3.9 pHash Fallback, Android Parity)
- **Benchmarks (`core/set_grouper.py`):**
  - **Duplicate Detection (10,000 รูป, Direct Hex pHash + Multi-Band + Adjacent AR Bucketing):** Exact Recall **10/10 (100%)**
  - **Same-Size SHA-256 Grouping (5,000 รูปขนาดเท่ากันทุกไฟล์):** $O(N)$ ($\le 5,000$ SHA-256 calls, $< 2.0$ วินาที) • Exact Recall **10/10 (100%)**
  - **Burst/Set Grouping (10,000 รูป / 2,000 ชุด, EXIF Time-Window Indexing + O(1) Running Mean):** $< 0.5$ วินาที
- **CI Workflows (`.github/workflows/ci.yml`):** ครอบคลุม Windows x64 (Python 3.11), Windows x86 (Python 3.9), Ubuntu x64 (Python 3.11) และ Android JDK 17 Build & Test — เป้าหมายผ่านสีเขียวครบทุก Job และปิด Issue #22

---

## 5. แผนงานถัดไป (Next Roadmap)
- [ ] เพิ่ม Incremental Background Indexing สำหรับโฟลเดอร์รูปขนาด 50,000+ รูป พร้อมแถบความคืบหน้าแบบ non-blocking
- [ ] รองรับ Side-by-Side Comparison แบบ Zoom/Pan ซิงก์ 2 ภาพในหน้าดูชุดภาพและภาพซ้ำ
- [ ] เพิ่ม Export Report (CSV/JSON) สำหรับสรุปผลการคัดกรองและพื้นที่ที่ประหยัดได้ต่อเซสชัน
- [ ] ปรับปรุง Cloud Sync Resume + Conflict Resolution สำหรับ Google Drive / OneDrive / WebDAV
