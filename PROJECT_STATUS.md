# PhotoOrganizerAI — Project Status (`PROJECT_STATUS.md`)

> ไฟล์สถานะกลางของโปรเจกต์ **PhotoOrganizerAI** สำหรับให้ AI ทุกตัว (Antigravity, GitHub Copilot, Gemini, Gemini Notebook) และนักพัฒนาอ่านสถานะล่าสุดตรงกันจาก GitHub (`kaew957/PhotoOrganizerAI` branch `main`) และ Google Drive (`G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code`)

---

## 1. เวอร์ชันล่าสุด (Current Release)
- **Version:** `v1.8.0.87` (`versionCode: 87`)
- **Repository:** `https://github.com/kaew957/PhotoOrganizerAI` (branch `main`)
- **Supported Platforms (ครบทั้ง 5 แพลตฟอร์ม + Auto Platform & CPU Detection):**
  1. **Windows 64-bit (`win64`)** — `PhotoOrganizerAI-v1.8.0.87-win64.zip` (Full AI Mode: SigLIP/ONNX + MUSIQ + OpenCV)
  2. **Windows 32-bit (`win32`)** — `PhotoOrganizerAI-v1.8.0.87-win32.zip` (Lite Mode: OpenCV Fast, Windows 7/8/10/11 x86)
  3. **Linux (`linux-x64` / `linux-arm64`)** — `PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz` (Desktop Mode + Headless Personal Web App + Tailscale + `start_linux.sh` + `.desktop`)
  4. **macOS (`macos-arm64` / `macos-x64`)** — `PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip` & `PhotoOrganizerAI-v1.8.0.87-macos.dmg` (`PhotoOrganizerAI.app` universal bundle + `.dmg` installer)
  5. **Android (`android`)** — `PhotoOrganizerAI-v1.8.0.87.apk` (Native Java `PhotoEngine` + `ScanService` + WebView UI + `librclone.so`)
- **Universal Auto-Detect Installers:**
  - **Linux & macOS:** `curl -fsSL https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.sh | bash`
  - **Windows (PowerShell):** `irm https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.ps1 | iex` (คง `_app_profile` และ `cache.db` เดิมไว้ครบถ้วน)
- **Automated Google Drive AI Sync:**
  - สคริปต์ `sync_to_gdrive.py` คัดลอก `PROJECT_STATUS.md` และไฟล์โค้ดหลัก 9 ไฟล์เป็น `.txt` ไปยัง `G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code` (รองรับ fallback `G:\My Drive\PhotoOrganizerAI_Code`) เพื่อให้อ่านได้โดยตรงจาก Gemini / Gemini Notebook
  - **ขั้นตอนมาตรฐานหลัง push ขึ้น GitHub ทุกครั้ง:** รัน `.\venv\Scripts\python.exe sync_to_gdrive.py` เพื่ออัปเดตทับไฟล์เดิมบน Google Drive ทันที

---

## 2. ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.87`
1. **แก้บั๊ก `install.sh` (บรรทัด 65-70) การส่ง Release JSON ให้ Python**
   - เปลี่ยนจากการใช้ `<< 'PYEOF'` ซ้อนกับ `<<< "$RELEASE_JSON"` (ซึ่งทำให้ stdin ทับกัน) มาใช้ pipe เดียว `printf '%s' "$RELEASE_JSON" | python3 -c '...' "$PLATFORM_KEY" "$OS_KEY" "$ARCH_KEY"`
   - ทดสอบผ่านครบทั้ง 4 เป้าหมาย: `linux-x64`, `linux-arm64`, `macos-arm64`, `macos-x64` รวมถึงการเลือก `.dmg` และตรวจสอบ `bash -n` + Unix LF line endings
2. **แก้ไข macOS CI (`build-macos`) และบิลด์ไฟล์ติดตั้ง `.dmg` ครบถ้วน**
   - ตรวจพบว่า Job บน `macos-latest` (`macos-arm64`) ถูกยกเลิกหลังรอคิว 15 นาทีเนื่องจากปัญหา capacity constraints ของ GitHub-hosted macOS arm64 runner และมีการขอ 2 runner พร้อมกัน
   - รวม macOS pytest และแพ็กเกจ `PhotoOrganizerAI.app` (`.zip` + `.dmg` ผ่าน `hdiutil`) เป็น Job เดียว `macOS Test & Build (.app & .dmg)` บน `macos-15-intel` เพื่อเลี่ยงคิวเต็มและผ่านสีเขียวได้เสถียร
   - อัปโหลดทั้ง `PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip` และ `PhotoOrganizerAI-v1.8.0.87-macos.dmg` ขึ้น GitHub Release `v1.8.0.87` ตรงตามเอกสาร
3. **จัดการ Dependabot PR #27 (`scipy>=1.18.1`) และปิด Issue #28, #29**
   - เพิ่ม environment marker ใน `requirements.txt` และ `requirements_win64.txt` (`scipy>=1.12.0,<1.14.0; python_version < "3.10"`, `scipy>=1.12.0,<1.17.0; python_version >= "3.10" and python_version < "3.12"`, `scipy>=1.12.0; python_version >= "3.12"`, และ `numpy` marker สำหรับ Python < 3.10)
   - เพิ่มกฎ `ignore` สำหรับ `scipy >= 1.14.0` ใน `.github/dependabot.yml` และปิด PR #27
   - ตรวจสอบและปิด Issue #28 (`test_multidevice_security.py` timeout) และ Issue #29 (`test_cache_and_pause.py` timeout ระหว่าง matplotlib font cache warmup) ซึ่งแก้ไข timeout และผ่าน CI แล้ว
4. **ตรวจสอบยืนยัน Strict Bokeh Gate (`core/blur_detector.py`) และ Cache Schema Migration (`core/cache_manager.py`)**
   - ยืนยันชุดทดสอบ `test_v1_8_0_82_nav_bokeh_cleanup_update_tts.py` และ `test_v1_8_0_83_cache_roundtrip_and_ci.py` ผ่าน 12/12 รายการ ทั้งฝั่ง Python และ Android parity ไม่มี regression
5. **ตั้งค่าระบบซิงค์โค้ดและสถานะโปรเจกต์ขึ้น Google Drive อัตโนมัติ (`sync_to_gdrive.py`)**
   - สร้างโฟลเดอร์ `G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code` และอัปโหลดครบ 10 ไฟล์ (`PROJECT_STATUS.md`, `blur_detector.txt`, `cache_manager.txt`, `set_grouper.txt`, `web_app.txt`, `main.txt`, `platform_utils.txt`, `update.json.txt`, `install.sh.txt`, `install.ps1.txt`)

---

## 3. สรุปประวัติเวอร์ชันก่อนหน้า (Recent Milestones)
- **`v1.8.0.86`**: Auto Platform & CPU Architecture Detection (`core/platform_utils.py`), จำ `lan_pin` + Wi-Fi Share ถาวร (`_app_profile/lan_profile.json`), Realtime Finalize Clear, Linux Desktop & Headless Personal Web App (`start_linux.sh`), Universal Installers (`install.sh`, `install.ps1`) และ Pillow/NumPy Python 3.9 Dependabot fix
- **`v1.8.0.85`**: Exact Aspect-Ratio Bucketing (100% Recall), O(N) Same-Size SHA-256 Grouping, Safe Undo Collision Handling และแก้ไข Windows x86/x64 CI (Issue #22)
- **`v1.8.0.84`**: Hash Bucketing & EXIF Time Indexing (10,000+ รูป), การนับจำนวนรูปโปร่งใส (`~1,500+ รูป`) + ปุ่ม Full Count, Preview Summary + Permission Error Report + 1-Click Undo และ `PROJECT_STATUS.md`
- **`v1.8.0.83`**: แก้ไข SQLite Cache Persistence + Auto Schema Migration สำหรับฟิลด์ `edge_sharpness`, `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ทั้ง Python & Android + ขยาย CI matrix
- **`v1.8.0.82`**: Slide-down Navigation Menu, Strict Bokeh Gate, Scoped Cleanup (เฉพาะโฟลเดอร์ปัจจุบัน), OS Update Guide และเสียง AI เลขาผู้หญิง

---

## 4. ผลการรันเทสต์และ CI (`v1.8.0.87`)
- **New Unit Tests (`tests/test_v1_8_0_87_fixes_and_sync.py`):** 7 passed (ทดสอบ `install.sh` single pipe & 4 OS/CPU targets + `bash -n`, `scipy`/`numpy` markers & Dependabot ignore, `macos-15-intel` CI + `.dmg`, `sync_to_gdrive.py` 10 files, และ version parity `v1.8.0.87`)
- **CI Workflows (`.github/workflows/ci.yml` — Run `#50228247239`):** **PASSED ครบทุก Job สีเขียว 100%**
  - `Tests (windows-latest, x64)` (Python 3.11) — **PASSED**
  - `Tests (windows-latest, x86)` (Python 3.9 + `requirements_win32.txt`) — **PASSED**
  - `Tests (ubuntu-latest, x64)` (Python 3.11) — **PASSED**
  - `Build Linux Package (ubuntu-latest, x64)` — **PASSED**
  - `Android Test & Build (ubuntu-latest, JDK 17)` — **PASSED**
  - `macOS Test & Build (.app & .dmg)` (`macos-15-intel`, Python 3.11 + `hdiutil`) — **PASSED**
  - `Auto-close Resolved CI Issues` — **PASSED**
- **GitHub Release `v1.8.0.87` Verified Packages (ครบทั้ง 5 แพลตฟอร์ม + Universal Installers):**
  - `PhotoOrganizerAI-v1.8.0.87-win64.zip` (82,547,482 B)
  - `PhotoOrganizerAI-v1.8.0.87-win32.zip` (82,547,293 B)
  - `PhotoOrganizerAI-v1.8.0.87.apk` (55,505,880 B — Universal APK รวม `lib/arm64-v8a/librclone.so` + `lib/armeabi-v7a/librclone.so`, `assets/index.html`, `user_guide_bundle.json`, เซ็น v1/v2/v3 ด้วย `photoorganizer_dev.jks`)
  - `PhotoOrganizerAI-v1.8.0.87-linux-x64.tar.gz` (372,417 B)
  - `PhotoOrganizerAI-v1.8.0.87-macos-arm64.zip` (651,604 B)
  - `PhotoOrganizerAI-v1.8.0.87-macos.dmg` (954,103 B — บิลด์จริงด้วย `hdiutil` บน macOS CI)
  - `install.sh` (7,030 B) & `install.ps1` (6,091 B)

---

## 5. แผนงานถัดไป (Next Roadmap)
- [ ] เพิ่ม Incremental Background Indexing สำหรับโฟลเดอร์รูปขนาด 50,000+ รูป พร้อมแถบความคืบหน้าแบบ non-blocking
- [ ] รองรับ Side-by-Side Comparison แบบ Zoom/Pan ซิงก์ 2 ภาพในหน้าดูชุดภาพและภาพซ้ำ
- [ ] เพิ่ม Export Report (CSV/JSON) สำหรับสรุปผลการคัดกรองและพื้นที่ที่ประหยัดได้ต่อเซสชัน
- [ ] ปรับปรุง Cloud Sync Resume + Conflict Resolution สำหรับ Google Drive / OneDrive / WebDAV
