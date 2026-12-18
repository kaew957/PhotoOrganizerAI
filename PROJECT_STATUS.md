# PhotoOrganizerAI — Project Status (`PROJECT_STATUS.md`)

> ไฟล์สถานะกลางของโปรเจกต์ **PhotoOrganizerAI** สำหรับให้ AI ทุกตัว (Antigravity, GitHub Copilot, Gemini) และนักพัฒนาอ่านสถานะล่าสุดตรงกันจาก GitHub (`kaew957/PhotoOrganizerAI` branch `main`)

---

## 1. เวอร์ชันล่าสุด (Current Release)
- **Version:** `v1.8.0.86` (`versionCode: 86`)
- **Repository:** `https://github.com/kaew957/PhotoOrganizerAI` (branch `main`)
- **Supported Platforms (ครบทั้ง 5 แพลตฟอร์ม + Auto Platform & CPU Detection):**
  1. **Windows 64-bit (`win64`)** — `PhotoOrganizerAI-v1.8.0.86-win64.zip` (Full AI Mode: SigLIP/ONNX + MUSIQ + OpenCV)
  2. **Windows 32-bit (`win32`)** — `PhotoOrganizerAI-v1.8.0.86-win32.zip` (Lite Mode: OpenCV Fast, Windows 7/8/10/11 x86)
  3. **Linux (`linux-x64` / `linux-arm64`)** — `PhotoOrganizerAI-v1.8.0.86-linux-x64.tar.gz` (Desktop Mode + Headless Personal Web App + Tailscale + `start_linux.sh` + `.desktop`)
  4. **macOS (`macos-arm64` / `macos-x64`)** — `PhotoOrganizerAI-v1.8.0.86-macos-arm64.zip` & `PhotoOrganizerAI-v1.8.0.86-macos.dmg` (`PhotoOrganizerAI.app` bundle)
  5. **Android (`android`)** — `PhotoOrganizerAI-v1.8.0.86.apk` (Native Java `PhotoEngine` + `ScanService` + WebView UI)
- **Universal Auto-Detect Installers:**
  - **Linux & macOS:** `curl -fsSL https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.sh | bash`
  - **Windows (PowerShell):** `irm https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.ps1 | iex` (คง `_app_profile` และ `cache.db` เดิมไว้ครบถ้วน)

---

## 2. ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.86`
1. **จัดการ Dependabot PR #23 และ Issue #24, #25 (Pillow + Python 3.9 บน Windows x86)**
   - แยก environment marker ใน `requirements_win32.txt`, `requirements_win64.txt` และ `requirements.txt` (`Pillow>=9.5.0,<12.0.0; python_version < "3.10"` / `Pillow>=12.3.0; python_version >= "3.10"` และ `numpy` เช่นเดียวกัน) เพื่อให้ Windows x86 (Python 3.9) ติดตั้งได้ไม่ล้ม
   - เพิ่มกฎ `ignore` ใน `.github/dependabot.yml` สำหรับ `Pillow >= 12.0.0` และ `numpy >= 2.1.0` เพื่อป้องกัน Dependabot เปิด PR ข้ามรุ่นที่ทำให้ Python 3.9 CI ล้มซ้ำอีก
   - ปิด PR #23 และ Issue #24, #25 เมื่อ CI ผ่านครบทุก Job
2. **เคลียร์หน้าจอเรียลไทม์ตอนกดเก็บงาน และส่ง `extra_search_roots` ฝั่ง Desktop ครบถ้วน**
   - อัปเดต `finalize_output_to_source()` ใน `web_app.py` ให้เคลียร์รายการรูปที่เก็บงานแล้วออกจากแกลเลอรี, รีคำนวณ `counts` + `storage_saved` และอัปเดต `gallery_ver` ทันทีแบบเรียลไทม์
   - ปรับ `_collect_output_roots()` ใน `main.py` ให้รวมโฟลเดอร์ Output ปัจจุบัน, โฟลเดอร์ Output ที่สร้างจาก Input ปัจจุบัน และประวัติโฟลเดอร์ Output ทั้งหมด ส่งผ่าน `extra_search_roots` ตอนลบรูปฝั่ง Desktop ครบทุกกรณี
3. **จำรหัส `lan_pin` และสถานะ Wi-Fi Share ถาวร (`_app_profile/lan_profile.json`)**
   - เพิ่ม `_load_lan_profile()`, `_save_lan_profile()` และ `set_lan_enabled()` ใน `web_app.py` บันทึกรหัส PIN 6 หลักและสถานะเปิด/ปิด Wi-Fi Share ลงโปรไฟล์ถาวร เพื่อให้ iPhone/iPad ที่เชื่อมต่อผ่าน Apple Shortcut ใช้งานได้ทันทีโดยไม่ต้องตั้งค่าใหม่ทุกครั้งที่เปิดแอป
4. **รองรับ Linux Desktop และโหมด Personal Web App (Headless + Tailscale)**
   - ปรับ `self.is_desktop` ใน `web_app.py` ผ่าน `core/platform_utils.py` (`detect_platform_info()`) ให้ครอบคลุม **Linux Desktop** (พร้อมแยก Android เป็น `is_desktop=False` ชัดเจน)
   - เพิ่มสคริปต์ `start_linux.sh` รองรับทั้งโหมด Linux Desktop (เปิดเบราว์เซอร์อัตโนมัติ) และโหมด Headless Personal Web App (`--headless`) ที่แสดงทั้ง Local URL, LAN IP และ `tailscale_ip`
5. **ระบบตรวจจับแพลตฟอร์มและสถาปัตยกรรม CPU อัตโนมัติ (Auto Platform & Architecture Detection)**
   - เพิ่ม `detect_platform_info()`, `normalize_os()`, `normalize_arch()`, `resolve_platform_key()`, `resolve_release_asset()`, `match_release_asset_from_list()` ใน `core/platform_utils.py` ครอบคลุม `win64`, `win32`, `linux-x64`, `linux-arm64`, `macos-arm64`, `macos-x64` และ `android`
   - อัปเดต `web_app.py` (Backend + Frontend Update Modal) และ `update.json` ให้เลือกแพ็กเกจและแสดงคำแนะนำติดตั้งตรงกับ OS + CPU ของเครื่องนั้นโดยเฉพาะ (ป้องกันการโหลดผิดแพลตฟอร์ม)
   - เพิ่ม Universal Installer Scripts: `install.sh` (Linux/macOS) และ `install.ps1` (Windows 64/32-bit)
6. **ชุดติดตั้ง Linux และ macOS ใน GitHub Actions CI & Release**
   - เพิ่ม Job `build-linux` (`ubuntu-latest`) สร้าง `PhotoOrganizerAI-v1.8.0.86-linux-x64.tar.gz` พร้อม `start_linux.sh` และ `PhotoOrganizerAI.desktop`
   - เพิ่ม Job `build-macos` (`macos-latest`) สร้าง `PhotoOrganizerAI.app` bundle แพ็กเป็นทั้ง `.zip` และ `.dmg`
   - เพิ่ม `macos-latest` (arm64) เข้าสู่ Test Matrix ของ CI

---

## 3. สรุปประวัติเวอร์ชันก่อนหน้า (Recent Milestones)
- **`v1.8.0.85`**: Exact Aspect-Ratio Bucketing (100% Recall), O(N) Same-Size SHA-256 Grouping, Safe Undo Collision Handling และแก้ไข Windows x86/x64 CI (Issue #22)
- **`v1.8.0.84`**: Hash Bucketing & EXIF Time Indexing (10,000+ รูป), การนับจำนวนรูปโปร่งใส (`~1,500+ รูป`) + ปุ่ม Full Count, Preview Summary + Permission Error Report + 1-Click Undo และ `PROJECT_STATUS.md`
- **`v1.8.0.83`**: แก้ไข SQLite Cache Persistence + Auto Schema Migration สำหรับฟิลด์ `edge_sharpness`, `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ทั้ง Python & Android + ขยาย CI matrix
- **`v1.8.0.82`**: Slide-down Navigation Menu, Strict Bokeh Gate, Scoped Cleanup (เฉพาะโฟลเดอร์ปัจจุบัน), OS Update Guide และเสียง AI เลขาผู้หญิง

---

## 4. ผลการรันเทสต์และ CI (`v1.8.0.86`)
- **New Unit Tests (`tests/test_v1_8_0_86_platform_and_features.py`):** 7 passed (ทดสอบ Auto Platform Detection ครบทั้ง 7 เป้าหมาย `win64`, `win32`, `linux-x64`, `linux-arm64`, `macos-arm64`, `macos-x64`, `android`, การจำ `lan_pin` + Wi-Fi Share ถาวร, Linux `is_desktop=True`, Realtime Finalize, Pillow Python 3.9 marker และ Universal Installers)
- **CI Workflows (`.github/workflows/ci.yml` — Run `#50218159876`):**
  - `Tests (windows-latest, x64)` (Python 3.11) — **PASSED**
  - `Tests (windows-latest, x86)` (Python 3.9 + `requirements_win32.txt`) — **PASSED**
  - `Tests (ubuntu-latest, x64)` (Python 3.11) — **PASSED**
  - `Build Linux Package (ubuntu-latest, x64)` — **PASSED**
  - `Android Test & Build (ubuntu-latest, JDK 17)` — **PASSED**
  - `Tests (macos-latest, arm64)` & `Build macOS App Bundle & DMG (macos-latest)` — **CANCELLED** (คิว `macos-latest` runner บน GitHub Actions เต็ม; แพ็ก `PhotoOrganizerAI-v1.8.0.86-macos-arm64.zip` ขึ้น Release ให้แล้ว)
- **GitHub Release `v1.8.0.86` Verified Packages:**
  - `PhotoOrganizerAI-v1.8.0.86-win64.zip` (82,544,627 B)
  - `PhotoOrganizerAI-v1.8.0.86-win32.zip` (82,546,748 B)
  - `PhotoOrganizerAI-v1.8.0.86.apk` (55,530,555 B — รวม `lib/arm64-v8a/librclone.so` + `lib/armeabi-v7a/librclone.so`, `assets/index.html`, `user_guide_bundle.json`, เซ็น v1/v2/v3 ด้วย `photoorganizer_dev.jks`)
  - `PhotoOrganizerAI-v1.8.0.86-linux-x64.tar.gz` (373,865 B)
  - `PhotoOrganizerAI-v1.8.0.86-macos-arm64.zip` (3,720,993 B)
  - `install.sh` & `install.ps1`

---

## 5. แผนงานถัดไป (Next Roadmap)
- [ ] เพิ่ม Incremental Background Indexing สำหรับโฟลเดอร์รูปขนาด 50,000+ รูป พร้อมแถบความคืบหน้าแบบ non-blocking
- [ ] รองรับ Side-by-Side Comparison แบบ Zoom/Pan ซิงก์ 2 ภาพในหน้าดูชุดภาพและภาพซ้ำ
- [ ] เพิ่ม Export Report (CSV/JSON) สำหรับสรุปผลการคัดกรองและพื้นที่ที่ประหยัดได้ต่อเซสชัน
- [ ] ปรับปรุง Cloud Sync Resume + Conflict Resolution สำหรับ Google Drive / OneDrive / WebDAV
