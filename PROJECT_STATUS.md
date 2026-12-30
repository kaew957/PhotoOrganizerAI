# PhotoOrganizerAI — Project Status (`PROJECT_STATUS.md`)

> ไฟล์สถานะกลางของโปรเจกต์ **PhotoOrganizerAI** สำหรับให้ AI ทุกตัว (Antigravity, GitHub Copilot, Gemini, Gemini Notebook) และนักพัฒนาอ่านสถานะล่าสุดตรงกันจาก GitHub (`kaew957/PhotoOrganizerAI` branch `main`) และ Google Drive (`G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code`)

---

## 1. เวอร์ชันล่าสุด (Current Release)
- **Version:** `v1.8.1.06` (`versionCode: 106`)
- **Repository:** `https://github.com/kaew957/PhotoOrganizerAI` (branch `main`)
- **Supported Platforms (ครบทั้ง 5 แพลตฟอร์ม + Auto Platform & CPU Detection):**
  1. **Windows 64-bit (`win64`)** — `PhotoOrganizerAI-v1.8.1.06-win64.zip` (Full AI Mode: SigLIP/ONNX + MUSIQ + OpenCV)
  2. **Windows 32-bit (`win32`)** — `PhotoOrganizerAI-v1.8.1.06-win32.zip` (Lite Mode: OpenCV Fast, Windows 7/8/10/11 x86)
  3. **Linux (`linux-x64` / `linux-arm64`)** — `PhotoOrganizerAI-v1.8.1.06-linux-x64.tar.gz` (Desktop Mode + Headless Personal Web App + Tailscale + `start_linux.sh` + `.desktop`)
  4. **macOS (`macos-arm64` / `macos-x64`)** — แพ็กเกจไบนารีของ macOS ยังไม่รวมใน Release รอบนี้ (`macosStatus: "unavailable_in_release"` ใน `update.json`; สามารถรันจากซอร์สโค้ดหรือ `install.sh` ได้)
  5. **Android (`android`)** — `PhotoOrganizerAI-v1.8.1.06.apk` (Native Java `PhotoEngine` + `ScanService` + `CacheDb` v8 + WebView UI + `librclone.so`)
- **Universal Auto-Detect Installers:**
  - **Linux & macOS:** `curl -fsSL https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.sh | bash`
  - **Windows (PowerShell):** `irm https://raw.githubusercontent.com/kaew957/PhotoOrganizerAI/main/install.ps1 | iex` (คง `_app_profile` และ `cache.db` เดิมไว้ครบถ้วน พร้อมตรวจ SHA-256 และ atomic rollback)
- **Automated Google Drive AI Sync:**
  - สคริปต์ `sync_to_gdrive.py` คัดลอก `PROJECT_STATUS.md` และไฟล์โค้ดหลัก (รวมถึง `MainActivity.java`, `PhotoEngine.java`, `ScanService.java`, `CacheDb.java`, `pipeline.py`, `scanner.py`, `styles.xml`, `AndroidManifest.xml`) เป็น `.txt` ไปยัง `G:\ไดรฟ์ของฉัน\PhotoOrganizerAI_Code` และอัปเดต `PhotoOrganizerAI_Audit_Share` (`audit_bundle.txt` + `audit_full_part*.txt`)
  - **ขั้นตอนมาตรฐานหลัง push ขึ้น GitHub ทุกครั้ง:** รัน `.\venv\Scripts\python.exe sync_to_gdrive.py` เพื่ออัปเดตทับไฟล์เดิมบน Google Drive ทันที

---

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.06`
1. **Deduplication, Grouping & Memories (`web_app.py`, `core/secretary_search.py`):**
   - ยุบไฟล์สำเนา (`path`, `phash`, `filename + file_size`) และภาพถ่ายต่อเนื่อง (`dup_group_id` / `set_id` พร้อมป้าย `×N`) ใน Portraits, People, Places, Pinned และผลค้นหา รวมถึง deduplicate แถววันที่ซ้ำใน Memories
2. **Offline Geocode Fallback & Cover/People/Docs Filters (`places_data.json`, `web_app.py`):**
   - เพิ่ม fallback จังหวัดใน `region_bboxes` (เช่น ระยอง, นครราชสีมา, กรุงเทพฯ ฯลฯ) สำหรับพิกัดที่ค้างเป็น GPS ดิบเมื่อออฟไลน์
   - กันรูปถ่ายจอโค้ด/บิล/สกรีนช็อตออกจาก Places และภาพปกไฮไลต์, คัดกรองเหรียญ/พัสดุ/จอโค้ดออกจาก People & Pets, และผูกตัวนับ Documents ให้ตรงกับแคชจริง
3. **Storage Scope, Pinned Filters, Search Bar & Live Previews (`web_app.py`, `search_synonyms.py`, `cache_manager.py`):**
   - ล็อกขอบเขต `Storage Saved` คงที่ข้ามแท็บ, แยก Pin โฟลเดอร์เครื่องออกจาก Pin ทริป/สถานที่ พร้อมตัวกรอง 4 ปุ่มในหน้า Pinned
   - ปรับแถบค้นหาให้เหลือปุ่มล้างและปุ่ม Search จุดเดียว, เพิ่ม alias/fuzzy match ไทย-อังกฤษ และผูก `"รูปเบลอ"` / `"รูปซ้ำ"`
   - ย้ายตัวอย่างเรียลไทม์ไปแสดงใต้การ์ดทั้ง 4 หมวดโดยตรง และถอดกล่องกริด 8 ช่องออกจากหน้าหลัก

## 2.0a-prev ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.05`
1. **Memories, People & Pets, Strict Documents & Places (`web_app.py`, `PhotoEngine.java`, `smart_organizer.py`):**
   - เชื่อมการ์ด `People & Pets` กับ `face_embeddings` และเพิ่มตรวจจับใบหน้าใน Stage 1 บน Android ตัด `"วิวและสิ่งของ"` ออก และรองรับกลุ่มสัตว์เลี้ยง (`Pets`)
   - เข้มงวดตัวกรอง `Documents` ด้วย `_has_document_text_signal` / `hasDocumentTextSignal` ตัดทิวทัศน์/รูปทั่วไปออก
   - รวมอัลบั้มชื่อซ้ำ (เช่น `เพื่อนและครอบครัว`), ลดความซ้ำซ้อน `แขวง`/`ตำบล`/`เทศบาล` ในหน้า Places และตรวจภาพปกหมวดไม่ให้ปนรูปอาหารหรือใบหน้าผิดหมวด
2. **Cross-lingual POI Alias Cluster & Voice Ranking (`places_data.json`, `search_synonyms.py`, `secretary_search.py`):**
   - เพิ่ม POI Alias Cluster, `phonetic_skeleton`, `"แกนชื่อ + พื้นที่/หมวด"` และคะแนนเสริมจาก `place_id`/พิกัด GPS/คำพ้องเสียงจาก `heard_transcript` โดยไม่ตัดผลลัพธ์ทิ้งก่อน พร้อมแสดงผลใกล้เคียงเมื่อไม่ตรง 100%
3. **Database Migration, Update Integrity & Security Hardening (`cache_manager.py`, `CacheDb.java`, `install.ps1`, `install.sh`, `web_app.py`, `MainActivity.java`, `PhotoEngine.java`, `ScanService.java`, `security.py`, `platform_utils.py`):**
   - สำรอง `cache.db` ก่อน migrate และรันในทรานแซกชันเดียว พร้อมตรวจความสอดคล้องของ `lang`/`tier`/`version` ใน `geocode_cache` และ `face_embeddings`
   - บังคับตรวจ SHA-256 (ไม่รับ `null` ในโหมดปล่อย) + ติดตั้งแบบ atomic & rollback โดยคง `_app_profile`
   - ตรวจต้นทาง/พารามิเตอร์ใน `AndroidBridge`, จำกัดเส้นทาง `open_path` / `/api/browse`, กัน SSRF ใน `pullFromRemote` และยืนยัน SHA-256 ข้ามไดรฟ์ใน `safe_move_file`

## 2.0 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.04`
1. **Scan Reliability, Resume & Speed (`PhotoEngine.java`, `core/pipeline.py`, `core/scanner.py`):**
   - เพิ่ม per-file timeout (`PER_FILE_TIMEOUT_MS = 12_000L` ใน Android, `_SCAN_FILE_TIMEOUT_SEC = 10.0` ใน Python) และ `Throwable` guard กันค้างที่ 42% บนภาพ 108MP/200MP หรือไฟล์เสียหาย
   - ปรับ `startScan` / `resumeScan` / `PhotoPipeline.run` ให้ต่อจาก checkpoint stage/offset เดิมและไม่ถอยหลังกลับไป 0% หรือค้างที่ 42%
   - ซิงก์ตัวเลข 4 การ์ด, `Load Cache`, `Latest session` กับ `cache.db` และเพิ่ม fallback/timeout 6s–8s ให้หน้า Duplicates / Best / Memories ไม่ค้าง `"Preparing real-time photos in this category..."`
2. **Search Accuracy, Flexibility, Voice & Latency (`secretary_search.py`, `cache_manager.py`, `web_app.py`):**
   - ใช้ `CacheManager._conn` ร่วมกันใน `_query_photo_cache_keywords` ลดการเปิด SQLite ซ้ำต่อคีย์เวิร์ด และรองรับคำสั้น/prefix/fuzzy/POI/GPS radius
   - เชื่อม `#micLangSelect` และ `heard_transcript` เข้ากับ `candidate_queries` พร้อมแจ้งเตือน `toast(...)` ทุกครั้งที่เปลี่ยนภาษาไมค์/TTS

## 2.0.1 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.03`
1. **Android Local HTTP Server Security Hardening (`ScanService.java`, `MainActivity.java`, `android-app/assets/index.html`):**
   - เพิ่ม `SecureRandom` `sessionToken` (`getOrCreateSessionToken()`) บังคับตรวจ `X-Session-Token` header / `?token=` สำหรับคำขอ `/api/*` บน `127.0.0.1` (ยกเว้น `/`, static assets และ `/api/health`) พร้อมส่ง `#token=...` เข้า WebView
   - เพิ่มการตรวจ `Host` header ป้องกัน DNS Rebinding (`403 Forbidden`) และตรวจ `Origin` header สำหรับคำขอ `POST` ป้องกัน CSRF (`403 Forbidden`)
   - เพิ่ม Rate-Limit สำหรับ `lanPin` ในโหมดแชร์ LAN (>5 ครั้งต่อ IP ล็อกชั่วคราว 60 วินาที คืน `429 Too Many Requests`) และลบ dead code `buildCollectionsOverviewJson()` ใน `ScanService.java`
2. **Offline Reverse Geocode Fallback & Single-Source Search Cleanup (`core/smart_organizer.py`, `core/places_data.json`, `core/secretary_search.py`):**
   - ปรับ `reverse_geocode_location()` ให้ถอยกลับไปเรียก `offline_reverse_geocode_from_places()` เมื่อ `allow_network=True` แต่เชื่อมต่อไม่ได้หรือได้ `DEFAULT_UNKNOWN_LOCATION` โดยห้ามแคช `"GPS ..."` ทับใน `geocode_cache`
   - ย้าย `landmark_aliases` และ `_TH_ALIAS_H` / `q.replace(...)` มารวมใน `core/places_data.json` และปรับ `m_range` SQL fallback ใน `core/secretary_search.py` เป็น Parameterized Query (`?`)
3. **CI Release Checksum Automation (`.github/workflows/ci.yml`, `PROJECT_STATUS.md`):**
   - เพิ่มขั้นตอนคำนวณ `sha256` และ `sizeBytes` จากไฟล์ Release ที่บิลด์ได้จริงแล้วอัปเดตลง `update.json` อัตโนมัติ

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.02`
1. **Region-Aware Global POI Mapping & Local Map Bridge (`core/smart_organizer.py`, `core/places_data.json`, `core/cache_manager.py`, `web_app.py`, `PhotoEngine.java`, `CacheDb.java`, `ScanService.java`, `MainActivity.java`):**
   - อัปเกรด reverse geocoder ทั้ง Python และ Android ให้รองรับระดับ POI (`landmark/POI`, `city/district/state/province`, `country`) พร้อมระบบกำหนดเส้นทางตามภูมิภาค (จีนรองรับ GCJ-02/WGS84 และ provider/POI ท้องถิ่น, ญี่ปุ่น/เกาหลีใต้/ไทย/สากลรองรับชื่อท้องถิ่น + อังกฤษ + ไทย)
   - ขยาย `core/places_data.json` (`global_pois`, `gps_landmarks_exact`, `region_bboxes`, `location_synonyms`) ทั่วโลก (รวม Zion National Park Utah, วัดใหญ่ชัยมงคล อยุธยา, จีน, ญี่ปุ่น, เกาหลีใต้, ยุโรป/เอเชีย) และปรับ Refresh Index ให้เติมชื่อ POI ให้พิกัดเก่าหรือพิกัดหยาบ
   - เพิ่ม `CacheDb` v7 (`geocode_cache` + `confirmPoiGeocode`), endpoint `POST /api/geocode/confirm-poi` และ Android `openMapPicker()` bridge เปิดแอปแผนที่ในเครื่อง (Amap, Baidu, Naver, Kakao, Google Maps) โดยห้ามบันทึก `"GPS ..."` ลง `geocode_cache` ถาวร
2. **Flexible AI Secretary Search (`core/cache_manager.py`, `core/search_synonyms.py`, `core/secretary_search.py`):**
   - ค้นหาข้ามทุกฟิลด์ใน `cache.db` แบบ multi-token + substring/prefix + fuzzy fallback โดยไม่ใช้ exact/bbox match เป็นประตูกรองชั้นแรก
   - รองรับ radius/distance GPS matching (`match_location_gps_radii` + `haversine_km`) แม้ `location_name` ยังว่าง และรองรับคำสั้น/คำเทคนิค (`RAW`, `HEIC`, `EXIF`, `DOF`, `EOS`, `ISO`) พร้อมจัดอันดับด้วย synonyms/aliases/transliteration
3. **Android STT, Local Voice & Voice-to-Search Normalization (`MainActivity.java`, `web_app.py`, `core/secretary_search.py`, `core/search_synonyms.py`):**
   - ส่ง locale ที่ผู้ใช้เลือกเข้า `RecognizerIntent` (`EXTRA_LANGUAGE`, `EXTRA_LANGUAGE_PREFERENCE`, `EXTRA_MAX_RESULTS`) และ `TextToSpeech` โดยตรง ไม่ fallback ข้ามภาษาโดยไม่แจ้งเตือน พร้อมแจ้งสถานะ `missing_local_voice` และ `getTtsStatusJson()`
   - เพิ่ม `#micLangSelect` (ปุ่มเลือกภาษาไมค์ด่วน) และ `#voiceHeardBar` (แสดง heard transcript + ปุ่ม Flexible Search) พร้อม `generate_voice_search_candidates()` ตัดช่องว่าง/วรรณยุกต์ไทยและ fallback ข้าม Places/Dates/Albums/filenames ไม่จบด้วย `"No results matched"` เมื่อมีผลใกล้เคียงในแคช

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.01`
1. **Scan 42% Stall/Crash & Checkpoint Recovery (`PhotoEngine.java`, `CacheDb.java`, `ScanService.java`, `core/cache_manager.py`, `core/pipeline.py`, `web_app.py`):**
   - แก้ `PhotoEngine.runPipelineWorker()` คำนวณ `total = records.size()` หลังกรอง Screenshot ใน Stage 0 พร้อมกัน index out of bounds / OOM สำหรับภาพ panorama และจับ `Throwable` โดยคงความคืบหน้าและ `total_files` ลง SQLite แทนการรีเซ็ตเป็น `0`
   - อัปเกรด `CacheDb` v6 ให้บันทึก/กู้คืน `dup_group_id`, `duplicate_of`, `set_id`, `set_rank`, `processed_files` และรองรับ `/api/resume/latest` + `/api/resume/dismiss` บน Android
   - แก้ `get_gallery_payload()` / `PhotoEngine.getGalleryJson()` ไม่ให้แสดง `0 photos • 1 selected` ในหมวด `3_Duplicates` (ตรวจสอบ `visible_keys` และมี disk-original fallback) พร้อมแก้ `loadGallery()` ไม่ให้ค้าง `"Preparing real-time photos in this category..."` ตอน `idle` และแก้ `load_session_into_workspace()` ให้อัปเดต count จาก `photo_cache` เมื่อ session `total_files == 0`
2. **English Default i18n Sweep & Topbar/Search Layout (`web_app.py`, `PhotoEngine.java`):**
   - กวาดข้อความภาษาไทยที่ค้างในค่าเริ่มต้นภาษาอังกฤษครบทุกจุด (เมนูหลัก, โฟลเดอร์ย่อย/ตัวเลือกนับรูปใน Browser Modal, ป้ายแจ้งเตือน, หน้า Connect, Preview Modal, Folder Picker Labels บน Android)
   - ย้ายปุ่มตั้งค่า (`#btnTopProfile`) เข้าแถว `.topbar-row2` ร่วมกับปุ่มควบคุมหลัก (A-/A+, Language, Theme) และปรับ `html { overflow-x: clip; }` / `body { overflow-y: visible }` + dynamic anchor dropdown ไม่ให้ `#topGlobalSearchBar` ถูกตัดครึ่งระหว่าง scroll
3. **US GPS Place Mapping & Coordinate Reverse Geocoding (`core/places_data.json`, `core/search_synonyms.py`, `core/cache_manager.py`, `core/secretary_search.py`, `core/smart_organizer.py`, `PhotoEngine.java`):**
   - เพิ่มพิกัด bounding box + ชื่อคำค้นภาษาอังกฤษ/ไทยสำหรับประเทศและรัฐในสหรัฐอเมริกา (`United States`, `USA`, `US`, `California`, `Nevada`, `Utah`, `Texas`, `Arizona`, `New York`, ฯลฯ และเมืองสำคัญ) ในทั้ง Python AI Secretary Search และ Android `PhotoEngine`
   - อัปเกรด `reverse_geocode_location`, `refresh_collections_index`, และ `PhotoEngine.resolveAddressName` ให้แปลงพิกัด `"GPS lat, lon"` ที่แคชไว้เป็นชื่อเมือง/รัฐ/ประเทศ (และกันไม่ให้บันทึก `"GPS ..."` ลง `geocode_cache`, fallback เป็นพิกัดเฉพาะเมื่อออฟไลน์และไม่พบในตาราง)
4. **Memories Unlimited + Pagination, Document Filter & People & Pets Index (`web_app.py`, `PhotoEngine.java`):**
   - ยกเลิกการตัด `[:12]` / `24` ในหน้า Memories & Collections ทั้ง Python และ Android พร้อมเพิ่ม Load More pagination (`48` รูป/หน้า) ใน `_photoGrid`
   - ปรับ `_is_document_or_screenshot_row()` / `isDocumentOrScreenshotPhoto()` ไม่ให้คัดรูปวิว/บุคคล/GPS/กล้อง EXIF เข้าหมวด `Documents` เพียงเพราะขอบภาพสว่าง/เรียบ และกรอง Screenshot ออกจากหน้าปกและรายการของ Memories ทั้งหมด
   - ปรับ `refresh_collections_index()` ให้ตรวจจับใบหน้าเพิ่มในรูปกล้องที่แคชไว้เมื่อ `faces_detected == 0` เพื่อจัดกลุ่ม `People & Pets` พร้อมรายงานสถานะชัดเจน

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.1.00`
1. **Edge TTS Cache Key Spec Alignment (`web_app.py`):**
   - ยืนยัน `cache_key` ใน `_generate_edge_tts_mp3` ใช้ `(lang_code, norm_gender, voice, clean_text)` ครบถ้วนตรงตามสเปก
2. **Renamed `IMG_YYYYMMDD_*` Screenshot Detection (`core/scanner.py`, `web_app.py`, `PhotoEngine.java`):**
   - เพิ่ม `is_screenshot_by_metadata()` / `isLikelyScreenshotByMetadata()` ตรวจจับ Screenshot ที่ถูกเปลี่ยนชื่อเป็น `IMG_YYYYMMDD_*` จากสัดส่วนหน้าจอมือถือ (16:9–22:9) + ขาด Camera EXIF / มี tag ซอฟต์แวร์ Screenshot เพื่อแยกออกจาก `Best` และ `All Sharp` ทั้งฝั่ง Python และ Android
3. **Cross-Folder AI Secretary Search (`core/cache_manager.py`, `core/secretary_search.py`, `CacheDb.java`, `PhotoEngine.java`, `ScanService.java`):**
   - อัปเกรด `search_indexed_photos()`, `parse_secretary_query()`, `_run_hybrid_query()` และเพิ่ม `POST /api/secretary/search` + `/api/secretary/route` ใน `ScanService.java` ให้ค้นหาข้ามทุกโฟลเดอร์ใน `cache.db` ทั้งชื่อไฟล์, วันที่ (`YYYY-MM-DD`, `YYYYMMDD`, `DD/MM/YYYY`, ชื่อเดือนไทย/อังกฤษ), สถานที่ (ไทย/อังกฤษ) และคำค้นหาที่สแกนสะสมแล้ว
4. **Memories & Refresh Index Grouping (`web_app.py`, `CacheDb.java`, `PhotoEngine.java`, `ScanService.java`):**
   - แก้ `refresh_collections_index()` ให้แบ่งเวลาแยกสำหรับ GPS และ Face Clustering (ไม่ให้ GPS หมดเวลาก่อนจนข้ามการจัดกลุ่มคน) พร้อมจัดกลุ่ม `Places`, `Dates & Trips`, `Years` และ `People & Pets` ทั้งใน `get_collections_overview_payload()` และ Android `ScanService.java` (`/api/collections/overview`, `/api/collections/refresh-index`)

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.99`
1. **Topbar Cleanup, Frame-1 Light Mode & Language Position (`web_app.py`, `styles.xml`):**
   - นำปุ่ม `Ready`/`Scanning...`, ปุ่ม `+`, และปุ่มกระดิ่งออกจากแถบหลัก เหลือเฉพาะปุ่มตั้งค่า, ธีม (เริ่ม Light mode ตั้งแต่เฟรมแรกไม่แวบ Dark ทั้ง `theme-light` และ `styles.xml` `#F8FAFC`), ขนาดอักษร (`A-`/`100%`/`A+`) และย้ายตัวเลือกภาษา `#langSelect` ลงมาอยู่ข้างขนาดอักษร
2. **Mobile Card Wrapping & High-Contrast Set Compare (`web_app.py`):**
   - จัด `.stats-grid` เป็น 2x2 บนมือถือ พร้อม `white-space: nowrap` / `clamp()` ไม่ให้ตัวเลข (เช่น `7777`, `1936`, `2721`) หรือคำว่า `Duplicates` ตัดข้ามบรรทัด
   - จำกัดความกว้างและการตัดบรรทัดใน `.memory-card-content` (`Bokeh & Portrait DOF`, `Recent Places`) ไม่ให้ข้อความล้นขอบ และเพิ่ม `.set-compare-pill` ให้อ่านชัดทั้ง Light และ Dark mode
3. **Select Photo Folder & Safe WebView Cache Clear (`web_app.py`, `MainActivity.java`):**
   - เหลือเฉพาะโฟลเดอร์ต้นทางที่เลือกและเมนู dropdown `#subfolderSelect` พร้อมข้อความแจ้งเตือนไม่สแกน Screenshot และวิดีโอ
   - เพิ่มปุ่ม "ล้างแคชหน้าเว็บ / รีเฟรชแคช" (`clearWebUiCache()` + `POST /api/clear-web-cache` + `AndroidBridge.clearWebCache()`) ที่ล้างเฉพาะ WebView/UI cache โดยไม่แตะ `cache.db` และ `_app_profile`
4. **Real-Time Scan Preview & Memories Cross-Folder Cache (`web_app.py`):**
   - แสดง thumbnail + หมวดล่าสุดแบบเรียลไทม์ผ่าน `_recent_sorted_log` และป้องกันไม่ให้ Gallery แสดง `No photos in this category yet` ขณะมีตัวเลขนับ
   - อัปเกรด `get_collections_overview_payload()` ให้รวมผลข้ามโฟลเดอร์/ข้ามวันที่ และมี fallback แยกปี/วันที่จากชื่อไฟล์/EXIF/mtime และ GPS coordinates สำหรับ `Places`, `Dates & Trips`, `Years`, `People & Pets`, และ `Bokeh`

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.98`
1. **Mobile Male TTS Voice Fix (`web_app.py`, `MainActivity.java`):** แยก cache key ของ `/api/tts` ตาม `(lang, gender, voice, text)`, ส่ง `gender`/`voice` ตรงกับปุ่มที่กดเสมอ และไม่ fallback ไปใช้เสียงผู้หญิงของระบบทั้งใน Web Speech API และ Android native `TextToSpeech`
2. **Unified AI Secretary Settings (`web_app.py`):** รวมการตั้งค่าเลขา AI (ผู้หญิง/ผู้ชาย, เสียง ON/OFF, Avatar, ชื่อ และทดสอบเสียงพูดตรงปาก) ไว้ใน `#secPersonalizeModal` อย่างเป็นระเบียบ
3. **Mobile UI Layout, Light Theme & Memories (`web_app.py`, `MainActivity.java`):**
   - ย้ายตัวเปลี่ยนภาษา `#langSelect` ไปไว้ในช่องค้นหาติดกับ avatar เลขาโดยไม่ซ้อนปุ่มไมค์/ค้นหา
   - ย้ายปุ่มติดตั้ง, คู่มือ, แจ้งปัญหา/ไอเดีย, โหมดง่าย 1-2-3 และตัวช่วยขั้นตอน 1-2-3 ไปไว้ใน `#topSettingsDropdown` พร้อมลบบล็อก "วิธีใช้งานง่ายๆ ใน 3 ขั้นตอน" ออกถาวร
   - บังคับโทนสว่าง (Light) เป็นค่าเริ่มต้นตั้งแต่เฟรมแรกของ WebView/CSS โดยยังสลับโทนมืดได้
   - พับโฟลเดอร์ย่อยเป็นเมนู dropdown (`#subfolderSelect`) และย้าย Memories ลงไปอยู่ด้านล่างโซนสแกนพร้อมอ่านแคชรวมจาก `cache.db` ทันที
4. **Scan UI & Screenshot/Video Exclusion (`web_app.py`, `core/scanner.py`, `core/secretary_search.py`, `PhotoEngine.java`):**
   - ปรับสีตัวอักษร/ตัวเลข 4 การ์ดให้คมชัด, ขยายตัวเลข Storage Saved ให้ใหญ่เด่น และเพิ่มแผงรูปที่คัดแยกล่าสุดแบบเรียลไทม์ (`#liveSortedPanel`)
   - ยืนยันการข้ามไฟล์ Screenshot และวิดีโอใน `core/scanner.py` และ `PhotoEngine.java` พร้อมแจ้งเตือนชัดเจนในโซนเลือกโฟลเดอร์, โซนสแกน, สรุปผล และคำตอบของเลขา AI

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.97`
1. **Android WebView & Mobile TTS Playback Fix (`web_app.py`, `MainActivity.java`):**
   - เปิด `setMediaPlaybackRequiresUserGesture(false)` ใน `MainActivity.java` เพื่อให้ Android WebView เล่นเสียง MP3 จาก `/api/tts` ได้ทันทีหลังผู้ใช้แตะปุ่มแรก
   - อัปเกรด `v1895-edge-tts-hook`, `AiSecretary`, และ `warmUpTts()` ให้ปลดล็อกทั้ง `AudioContext` และ shared `HTMLAudioElement` (`window.__poaiUnlockAudio` / `window.__poaiSharedAudio`) ทันทีเมื่อมี user gesture (ปุ่ม Female/Male, ปุ่มไมค์, ปุ่มค้นหา, หรือ tap-for-voice)
   - เพิ่ม fallback `window.__poaiPlayEdgeTts()` สำหรับ WebView ที่ `window.speechSynthesis` ไม่มีเสียงหรือ `AndroidBridge` ยังไม่พร้อม ให้ดึง MP3 จาก `/api/tts` มาเล่นผ่าน `<audio>` เสมอ พร้อม log ข้อผิดพลาด `[EDGE-TTS ERROR]` ที่ชัดเจน
2. **Mobile TTS Unit Tests (`tests/test_v1_8_0_97_mobile_webview_tts.py`):** เพิ่ม unit test ครอบคลุมการตั้งค่า WebView, การปลดล็อกเสียงจาก user gesture, fallback `/api/tts`, และการตอบสนองของ endpoint `/api/tts`

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.96`
1. **Back-to-Basic Simple 1-2-3 Mode (`web_app.py`):** เพิ่มโหมด Back-to-Basic Simple 1-2-3 สำหรับผู้ใช้ที่ต้องการขั้นตอนสแกน-คัด-จัดระเบียบแบบกระชับเข้าใจง่าย
2. **i18n Guard & Headless Action Router (`core/i18n.py`, `core/secretary_search.py`, `web_app.py`):** เสริมตัวตรวจจับข้อความแปลและเพิ่ม Headless Action Router ให้เลขา AI สั่งงานและตอบกลับตามเจตนาผู้ใช้ได้ตรงจุด
3. **Background Cache Pre-Warmer (`core/cache_prewarmer.py`, `android-app/src/com/kaew957/photoorganizerai/CachePrewarmer.java`, `ScanService.java`):** เพิ่มตัวอุ่นแคชเบื้องหลังทั้งฝั่ง Python/Desktop และ Android เพื่อเตรียม thumbnail และดัชนีล่วงหน้า พร้อมเพิ่มเข้า `SYNC_FILE_MAP` ใน `sync_to_gdrive.py`

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.95`
1. **EXIF GPS & Memories Grouping (`core/smart_organizer.py`, `core/scanner.py`, `core/cache_manager.py`, `web_app.py`):** กู้คืนการอ่าน EXIF GPS (`gps_lat`, `gps_lon`) และทำ offline reverse-geocoding จาก `core/places_data.json` บันทึกลง `location_name` ใน `cache.db` ทุกครั้งที่สแกน/รีเฟรชดัชนี พร้อมจัดกลุ่ม Memories & Collections แยกตาม สถานที่ (Places), วันที่/ทริป (Dates & Trips), และ ปี (Years) และรองรับการค้นหาจากพิกัด GPS, `location_name`, EXIF date/year, ชื่อโฟลเดอร์ และแท็กภาพ
2. **Headless AI Secretary & TTS Service (`web_app.py`):** แยก `AiSecretary`, `v1895-edge-tts-hook`, audio queue และ speech recognition ออกจาก `#aiSecWidget` ให้ทำงานเบื้องหลังได้สมบูรณ์ พร้อม `AiSecretary.setVoiceGender()` ให้ปุ่ม Female/Male พูดยืนยันและกล่าวต้อนรับทันทีตามภาษาที่เลือก
3. **Expanded AI Secretary Assistant & Reporting (`core/secretary_search.py`, `core/cache_manager.py`, `web_app.py`):** เพิ่ม Guided step-by-step assistant, ค้นหารูปได้ทุกมิติ (รูปเบลอ, รูปซ้ำ, รูปคน, สัตว์เลี้ยง, สถานที่, โบเก้, วันที่, ปี) และรายงานความคืบหน้าการสแกนแบบเรียลไทม์ + สรุปผลลัพธ์เมื่อเสร็จ (Best Picks, ซ้ำ, เบลอ, Review Sets) พร้อมแนะนำขั้นตอนถัดไป

## 2.0a ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.94`
1. **Permanent Mobile `.bottom-nav` Removal (`web_app.py`):** ซ่อน `.bottom-nav` ถาวรในโหมดมือถือ/WebView (`@media (max-width: 959px)`) ไม่ให้ลอยทับหน้าหลัก, Gallery, Collections, Scan และผลการค้นหา พร้อมปรับระยะขอบล่าง `.sticky-action` และ `#guideModal`
2. **TTS Gender & Welcome Greeting (`web_app.py`):** แก้ `maleRe` ให้ใช้ word boundary (`\bmale\b`, `\bman\b`) และไม่ชนกับชื่อเสียงหญิง, เพิ่ม `AiSecretary.pickVoiceByGender()` และ `AiSecretary.resetSession()` เพื่อผูกปุ่ม Female/Male กับเสียงจริงและเล่นคำกล่าวต้อนรับตามภาษาเมื่อเปิด/สลับภาษา/รีเซ็ตเซสชัน
3. **Inline & Locale i18n Sweep (`web_app.py`, `locales/en.json`, `locales/th.json`):** เพิ่ม `gal_info_tpl`, `gal_sel_summary_tpl`, `gal_sel_bytes_tpl`, `top_search_not_found`, `btn_swipe_mode`, `top_search_res_title`, `top_search_res_close` และคีย์แปลสำหรับ Gallery / Duplicate Review / Swipe / Zoom / Search AI ครบทั้ง EN/TH
4. **AI Secretary Search Fix (`core/secretary_search.py`, `core/cache_manager.py`, `core/places_data.json`):** แก้ `_run_hybrid_query` ไม่ให้เอาคำว่า `หน้าชัดหลังเบลอ` ไปกรองชื่อไฟล์/สถานที่, เพิ่ม `has_bokeh_subject` / `bokeh_score` / `blur_type` ในการค้นหาโบเก้, เพิ่มข้อมูลสถานที่ `ญี่ปุ่น`, `ฮอกไกโด`, `สวนหลวงร.9`, `กรุงเทพ` และขยาย `expand_location_terms` ใน `search_indexed_photos()` แบบ case-insensitive

## 2.0.1 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.93`
1. **Mobile/PWA Secretary Cleanup (`web_app.py`):** นำวิดเจ็ตเลขาลอย (`#aiSecWidget` พร้อม `#btnSecMuteFab`, `#btnSecMic`) และปุ่มเลขาบน topbar (`#btnSecToggle`, `#btnSecMuteTop`) ออก เหลือปุ่ม/ฟังก์ชันเลขาเฉพาะในช่องค้นหา (`#btnTopOpenSecChat`, `#btnTopSearchMic`) เท่านั้น
2. **Bottom-Nav Overlap & Safe-Area (`web_app.py`):** ลด `z-index` ของ `.bottom-nav` บนมือถือให้ต่ำกว่า `.modal`, ซ่อน `.bottom-nav` อัตโนมัติเมื่อเปิด modal หรือ `#galActionBar`, จัดกึ่งกลาง pill และเพิ่ม `padding-bottom` พร้อม `env(safe-area-inset-bottom)`
3. **Inline Collections i18n (`web_app.py`):** เพิ่ม key `col_*` (`col_albums_title`, `col_photos_unit`, `col_pinned_title`, `col_refresh_idx_btn`, `col_sub_pinned_tpl`, `col_sub_ondevice_tpl`, `col_sub_places_tpl`, `col_sub_albums_tpl` ฯลฯ) ลงใน `UI_I18N.en` และ `UI_I18N.th` โดยตรง
4. **Windows Installer (`install.ps1`):** ใช้ `#` นำหน้าคอมเมนต์ส่วนหัวบรรทัดบนสุดและบันทึกแบบ UTF-8 without BOM

## 2.1 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.92`
- **QA Bugfixes 5 รายการ (`a48876d`):**
  1. **ระบบเลขา & i18n / เสียงเปิดระบบ / รูปลอย:** ผูก `data-i18n` และ `data-i18n-title` ครบทุกปุ่ม/tooltip, ปุ่มล่าง (`ปัดคัดรูป`, `ประหยัดพื้นที่`), ผลลัพธ์เลขา (แก้ mojibake `????????`), และโซน Collections & Smart Albums ครบ 8 ภาษา; จัดลำดับเสียงเปิดระบบให้คำกล่าวต้อนรับเล่นก่อนเสียงแจ้งงานค้าง (`enqueue`); รวมรูปลอยเลขาให้เหลือ `#aiSecWidget` จุดเดียว และตรวจอ้างอิงพอร์ต `8080`
  2. **ประสิทธิภาพ Blurry / Duplicates & แคช DOM:** ปรับ `dup_gid_lookup` เป็น $O(N+M)$ และเพิ่ม `_galReqSeq` + `_galRenderedSig` + `DocumentFragment` + `replaceChildren()` + debounce SSE เพื่อป้องกันการล้าง DOM ทับระหว่างโหลด thumbnail
  3. **ความหน่วง Voice Search + `secretary_search` + `/api/tts`:** ปิด `allow_online` ระหว่างค้นหาไม่พบ, จำกัด candidate retry, เพิ่ม time budget `1.5s` ใน `_scan_local_folder_fallback`, เพิ่ม `AbortController` (12s) ใน `submitTopSearch()`, และปรับ timeout `/api/tts` เป็น `4.5s`
  4. **ข้อความแจ้งเตือนค้นหาไม่พบ i18n:** ส่ง `lang` ไปยัง `/api/secretary/search` และรองรับ `sec_reply_not_found` ครบ 8 ภาษาใน `locales/*.json`
  5. **People & Pets / Places Indexing:** ขยาย SQL `LIMIT` เป็น `2500` ใน `get_collections_overview_payload()`, เพิ่ม `refresh_collections_index()` + `POST /api/collections/refresh-index` + ปุ่ม `⚡ รีเฟรชดัชนี (People & Places)`, และซิงก์หลังสแกนเสร็จอัตโนมัติ
- **Pre-Release Hardening 4 รายการ (`462fe4b`):**
  1. รวม route ซ้ำ `/api/collections/refresh-index` ใน `web_app.py` ให้เหลือ handler เดียวใน `do_POST`
  2. แยก `start_background_geocode_enrich()` เป็น non-blocking daemon thread (จำกัด 25 พิกัด, timeout 10s, กันซ้อน) พร้อมคืน `network_enrich_started`
  3. ยืนยัน `sec_reply_not_found` ครบทั้ง 8 ภาษาด้วย `tests/test_v1_8_0_91_bugfixes.py`
  4. เพิ่ม `Audit_Share/`, `android-app/*.jss`, `hk_bokeh.json`, `trip_manifest.json` ใน `.gitignore`

## 2.0.1 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.91`
- **Local Server Security (`eac8de4`):** บังคับใช้ Session Token (`X-Session-Token`) สำหรับ API สำคัญ/เปลี่ยนแปลงข้อมูล, ตรวจสอบ `Host`/`Origin` ป้องกัน CSRF & DNS rebinding, และเพิ่ม HTTPS + Zip-Slip guards ในระบบอัปเดต
- **Windows External Self-Updater (`03dfcbe`):** เพิ่มตัวอัปเดตภายนอกสำหรับ Windows ที่คง `cache.db` และ `_app_profile` ไว้ครบถ้วน พร้อมแก้ Python 3.9 type hints และลบ BOM

## 2. ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.90` (+ Phase 1, Phase 2A & Phase 2B)

### อัปเกรดล่าสุด (Post-`v1.8.0.90` Reliability, Places SSOT & AI Audit Workflow)
- **Phase 1 — High-Priority Bug Fixes & Safety:**
  - **แก้ไขคำค้นหา Intent ชนกัน & Parameterized SQL (`core/search_synonyms.py`, `export_trip_manifest.py`):** จัดลำดับความสำคัญใน `_match_intent_keys()` ให้ตรวจสอบ `sharp_bokeh` และ `blur`/negative focus keywords (`"ไม่ชัด"`, `"ไม่คม"`, ฯลฯ) ก่อน `best_sharp` เพื่อไม่ให้คำว่า `"ไม่ชัด"` ชนกับ `"ชัด"` และเพิ่ม `detect_intent_sql_with_params()` สำหรับ Parameterized Query (`?`) ใน `export_trip_manifest.py`
  - **เรียงเวลาตาม EXIF จริง (`export_trip_manifest.py`):** เปลี่ยนการเรียง `sort_by == "time"` เป็น `ORDER BY COALESCE(captured_at, file_path) ASC` พร้อมเพิ่มฟิลด์ `captured_at` ใน JSON ผลลัพธ์
  - **Atomic Write (`bg_learner.py`):** เพิ่ม `_atomic_write_json()` เขียนลงไฟล์ชั่วคราวด้วย `encoding="utf-8"` + `os.fsync()` แล้วสลับไฟล์ด้วย `os.replace()` ป้องกันไฟล์ `unmatched_queries.json` เสียหาย
  - **UTF-8 Console & File Encoding (`sync_to_gdrive.py`, `build_windows_exe.ps1`, `build_windows_32bit_exe.ps1`, `install.ps1`):** บังคับ `UTF-8` สำหรับ stdout/stderr และไฟล์ข้อความเพื่อป้องกันปัญหา mojibake ของอิโมจิและภาษาไทย
- **Phase 2 — Places Single Source of Truth (`core/places_data.json`):**
  - รวม `location_synonyms` (`core/search_synonyms.py`), `base_aliases`/`alias_groups`/`known_keywords` (`smart_search_helper.py`), และ `gps_landmarks`/`gps_landmarks_exact`/`district_aliases`/`location_aliases` (`core/secretary_search.py`) มาโหลดจาก `core/places_data.json` จุดเดียว และเพิ่มเข้า `datas` ใน `PhotoOrganizerAI.spec` และ `PhotoOrganizerAI_32bit.spec` แล้ว
- **Phase 3 — AI Audit Bundle & Secret Redaction (`sync_to_gdrive.py`):**
  - เพิ่ม `build_audit_bundle()` สร้างไฟล์ `audit_bundle.txt` (รวม `PROJECT_STATUS.md` + `git status` + `git diff`) พร้อม `redact_secrets()` สแกนและเซ็นเซอร์ API Key, Token, Password, Private Key อัตโนมัติก่อนเขียนไฟล์ (และเพิ่ม `places_data.json.txt`, `face_embedder.txt`, `desktop_launcher.txt` ใน `SYNC_FILE_MAP` พร้อม auto-split ไฟล์ > 580 KB)
- **Phase 3B — Multilingual Search Coverage & Consumer Culling UX (`core/best_picker.py`, `core/set_grouper.py`, `core/search_synonyms.py`, `core/user_guide.py`, `smart_search_helper.py`, `web_app.py`):**
  - **Best Pick Filtering:** ยืนยันและเสริม `filter_best_pick_candidates()` ให้กรองภาพเบลอและหลับตาออกก่อนจัดอันดับใน `pick_best_in_sets()`
  - **8-Language Search & Tokenization:** ขยายการตัดช่องว่างกลางคำครอบคลุม CJK (`[\u4e00-\u9fff\u3040-\u30ff]`), รองรับอักษรละตินมีเครื่องหมายกำกับ (`é`, `ñ`, `ü`, `ß` ฯลฯ) ใน `_tokenize_query()` และ `tokenizeGuideQueryClient()`, และเพิ่มคำพ้องคุณภาพภาพ (`blur`, `sharp`, `bokeh`, `smile`, `closed_eye`) ครบทั้ง 8 ภาษา (`th`, `en`, `zh`, `ja`, `ko`, `es`, `fr`, `de`)
  - **Swipe Culling Mode (`#swipeCullModal`):** โหมดปัดซ้าย-ขวาคัดรูปเร็วพร้อมปุ่ม/คีย์ลัด (`←` ถังขยะ, `→` เก็บไว้, `Z` ย้อนกลับ)
  - **Synced Split-Zoom (`#splitZoomWrap`):** โหมดเทียบ 2 ภาพข้างกันที่ซูมและลากเลื่อนตำแหน่งตามกันแบบ Real-time
  - **Month/Year Batch Culling (`/api/gallery?month=...`, `#galMonthFilters`, `#galMonthProgressBar`):** ตัวกรองรายเดือน/ปีพร้อมแถบความคืบหน้าการเคลียร์รูป
- **Phase 2B Facial Recognition & Top-Right Secretary UX:**
  - **Face Embedding Engine (`core/face_embedder.py`, `core/smart_organizer.py`, `core/cache_manager.py`, `core/models.py`, `PhotoOrganizerAI.spec`):** อัปเกรดระบบจัดกลุ่มใบหน้าด้วย Multi-tier Face Embedding 128D (`sface_128d` / `mediapipe_128d` 478-point 3D + aligned crop) และ Cosine Similarity สำหรับจับใบหน้าด้านข้างและจัดกลุ่ม `Person_XX` แม่นยำขึ้น พร้อมจัดเก็บ `face_embeddings` ลง `cache.db` (auto-migration) และ Fallback อัตโนมัติกลับไปยัง OpenCV Haar (frontal + profile)
  - **AI Secretary Top-Right Dock & Auto-Hide (`web_app.py`, `desktop_launcher.py`):** ย้ายกล่องตั้งค่าเลขา AI ออกจากแผงซ้ายไปรวมที่ `#secPersonalizeModal` และ `#aiSecWidget` มุมบนขวาจุดเดียว, Bubble ซ่อนตัวเองอัตโนมัติหลังทักทาย/คลิกข้างนอก/ปิดหน้าต่างตั้งค่า, และเปิด `--autoplay-policy=no-user-gesture-required` สำหรับเล่นเสียงทักทายทันทีใน Desktop App
- **Phase 2A UX, Transparency & Safety Upgrades:**
  - **Unified AI Secretary Bar (`web_app.py`):** รวมช่องค้นหาด้านบนและช่องแชตเลขา AI เป็นแถบเดียว (`#topGlobalSearchBar`) ลบช่องซ้ำซ้อนใน Bubble มุมขวาล่าง รองรับทั้งการค้นหารูปภาพ สั่งงาน/ถามเลขา AI, Quick Actions และเสียงพูดครบ 8 ภาษา
  - **Feedback / Bug Report Modal (`web_app.py`):** เพิ่มปุ่มและ Modal แจ้งปัญหา/เสนอไอเดียพร้อมแนบข้อมูลวินิจฉัยระบบอัตโนมัติ (เวอร์ชัน, ภาษา, สถานะระบบ), ปุ่มคัดลอกข้อความ และบันทึกไฟล์ JSON ลงเครื่องผ่าน `/api/feedback/save` (i18n ครบ 8 ภาษา)
  - **Transparent Scoring & Squint/Smile Distinction (`core/models.py`, `core/blur_detector.py`, `web_app.py`):** เพิ่ม `evaluate_eye_state()` และ `_compute_smile_from_landmarks()` แยกกรณี "ยิ้มตาหยี" (`is_smiling_squint`) ออกจาก "หลับตาจริง" เพื่อไม่ให้รูปยิ้มสวยๆ ถูกปัดตก พร้อมแสดงแผงคะแนนโปร่งใส (`#zoomScoreBreakdown` — ความคมชัด, สถานะดวงตา/รอยยิ้ม, ความสว่าง, คุณภาพ, เกณฑ์คัดแยก) ในหน้าต่างรายละเอียดรูป
  - **Conflict & Undo Manager (`core/smart_organizer.py`, `web_app.py`):** ปรับปรุง Dry Run Preview ให้แสดงการชนกันของชื่อไฟล์ (`conflict_count`, `conflicts`) และปลายทางชัดเจนขึ้น พร้อมบันทึก Transaction Log (`last_organize_tx.json`) และปุ่ม Undo (`undo_organize_transaction` / `/api/organize/last-transaction`) สำหรับย้อนกลับการจัดระเบียบครั้งล่าสุด
- **Phase 1 Reliability, Neural TTS & Plugin Locales Hardening:**
  - **GUI Thread Safety (`main.py`, `desktop_launcher.py`):** เพิ่ม `_is_ui_alive()` และ `_safe_after_ui()` แบบ guarded callback ป้องกัน `TclError`/`RuntimeError` เมื่อปิดหน้าต่างระหว่างเธรดเบื้องหลังหรือ Telemetry timer กำลังทำงาน พร้อมยกเลิก `_telemetry_after_id` ใน `_on_close()`
  - **Cross-Filesystem Move (`core/smart_organizer.py`):** เพิ่ม `safe_move_file()` สำหรับย้ายไฟล์ข้ามไดรฟ์/พาร์ติชัน (ลอง `shutil.move` ก่อน และ fallback เป็น `shutil.copy2` + ตรวจสอบขนาดไฟล์ก่อนลบต้นทาง)
  - **Network Timeout & Retry (`core/smart_organizer.py`, `smart_search_helper.py`, `bg_learner.py`, `web_app.py`):** ขยาย timeout ของ Nominatim, `online_translate_fallback()`, และ Geo IP detection เป็น 5–8 วินาที พร้อม retry และ silent fallback เมื่อเน็ตช้าหรือออฟไลน์
  - **Smart Search & Background Learner (`smart_search_helper.py`, `bg_learner.py`):** ปรับปรุง `_norm()` ให้รองรับ Unicode NFC, zero-width chars, ช่องว่างและอักขระพิเศษข้ามภาษาไทย-อังกฤษ พร้อม `bg_learner.py` สำหรับเรียนรู้คำค้นหาที่ยังไม่แมตช์ในพื้นหลัง
  - **Neural TTS (`edge-tts`), External Locales & Default Name (`web_app.py`, `requirements.txt`, `PhotoOrganizerAI*.spec`):** รองรับ `VOICE_MAP` 8 ภาษา (ชาย/หญิง) ผ่าน `/api/tts` พร้อม LRU/disk cache และ fallback กลับ Web Speech API อัตโนมัติ, รองรับโหลดไฟล์ภาษาเสริม `locales/*.json` (`/api/locales` + inline merge), และคืนค่าชื่อเริ่มต้นเลขา AI เป็นค่ากลางของระบบ (`น้องแก้ว` / `Mina`)
- **อัปเกรด Intent-based SQL Search (`core/secretary_search.py` & `core/search_synonyms.py`):**
  - ย้ายบล็อก `# 2.5 Intent-based SQL filtering (detect_intent_sql)` ขึ้นเหนือ `terms = []` และปรับเงื่อนไข Hybrid Search จาก `if _hrows is not None:` เป็น `if _hrows:` เพื่อไม่ให้ผลลัพธ์ว่างทับผลจาก `detect_intent_sql`
  - เพิ่มโมดูล `core/search_synonyms.py` สำหรับจับคู่คำพ้องสถานที่หลายภาษาและ Intent SQL (`หน้าชัด`, `หน้าชัดหลังเบลอ`, `หลังเบลอ`, `รูปวิว`, ฯลฯ)
  - ลบบรรทัด `print(f"[DEBUG INTENT]...")` ทั้ง 4 บรรทัดออกเพื่อให้ log สะอาดพร้อมใช้งานจริง
- **Trip Manifest Export (`export_trip_manifest.py`):** เพิ่มเครื่องมือส่งออกรายการภาพทริปพร้อมกรองตาม Intent และเรียงลำดับตามเวลาถ่ายภาพ
- **Blur & Best-Pick Helpers (`core/blur_detector.py`, `core/set_grouper.py`):** เพิ่ม `_compute_smooth_exclusion_mask()` และ `filter_best_pick_candidates()` คัดกรองภาพเบลอออกจากตัวเลือก Best Pick
- **Google Drive Sync (`sync_to_gdrive.py`):** เพิ่ม `search_synonyms.txt` และ `export_trip_manifest.txt` และแบ่ง `web_app.py` เป็น `web_app_part1.txt`, `web_app_part2.txt`, `web_app_part3.txt` (ทุกไฟล์ `.txt` ขนาด < 600 KB)

## 2.1 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.89`
- **แก้บั๊ก Blur (`core/blur_detector.py`):** กันภาพโฟกัสหลุดไปฉากหลังไม่ให้เป็น `sharp` เมื่อใช้ face mask, ข้อความ `reject_reason` ตรงกับค่าที่เทียบจริง (`motion_ratio` / `c_lap`), และใช้ `bg_mask` แทน `~mask` ในค่าพื้นหลัง
- **แก้บั๊ก Cache (`core/cache_manager.py`):** `_load_blur_extras()` โหลด `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ครบ + ตาราง `app_settings` เก็บโปรไฟล์เลขา AI
- **แก้ Update Modal โดนตัดขอบซ้าย:** overlay `position: fixed; inset: 0` กึ่งกลางจอ, กล่อง `width: min(560px, 92vw)`
- **เลขา AI:** ตั้งชื่อเอง, อัปรูป Avatar (JPG/PNG/WebP, บันทึกใน cache.db), Lip-Sync ปากขยับตามเสียง (Web Audio / TTS boundary / Android TTS)
- **ช่องค้นหาบนสุด:** ค้นหาเมื่อกด Enter/ปุ่มเท่านั้น ไม่เด้งระหว่างพิมพ์/พูด และเลขา AI ไม่พูดแทรกระหว่างพิมพ์ พูด หรืออัปโหลด
- **UI สไตล์ Google Photos:** โลโก้ไล่สีใหม่, Memories Carousel, หน้าคอลเล็กชัน, Floating Pill Bottom Nav พร้อมไอคอน SVG สี
- **Drive Sync:** เพิ่ม `smart_organizer.txt` และ `secretary_search.txt` (รวม 12 ไฟล์)
- **`reinstall_notice`:** ระบุว่าอัปเดตทับได้ ไม่ต้องถอนการติดตั้ง (เฉพาะเวอร์ชันเก่ากว่า v1.8.0.50)

## 2.2 ฟีเจอร์และการแก้ไขบั๊กใน `v1.8.0.88`
1. **จูนอัลกอริธึม Blur vs โบเก้ด้วย Face BBox + Metric Badges (`core/blur_detector.py`, `core/cache_manager.py`, `web_app.py`, `main.py`)**
   - ใช้ตำแหน่งใบหน้า/ตัวแบบจริง (`face_boxes`) เป็นพื้นที่วัดความคมชัดหลักแทนกรอบกลางภาพ 44%x56% เมื่อตรวจพบใบหน้า แยก `portrait_dof` / `bokeh` ออกจาก `back_focus` ได้แม่นยำขึ้นแม้ตัวแบบไม่อยู่กลางเฟรม
   - แยก `motion_blur` (เบลอจากการสั่น) และ `soft_blur` (เบลอทั้งภาพ) ออกจากโบเก้ชัดเจนโดยใช้ `max_patch_lap`, `motion_ratio`, และ `edge_sharpness` พร้อมบันทึกค่าลง `cache.db`
   - เพิ่ม Badge และ Tooltip แสดงคะแนนจริง (`blur_type`, `center_lap`, `border_lap`, `max_patch_lap`, `motion_ratio`, `edge_sharpness`) ในหน้า Compare, Gallery และ Zoom Modal
2. **ระบบส่งรูปคืนโฟลเดอร์ & กล่องแจ้งเตือนถามผู้ใช้พร้อมจัดโครงสร้าง Metadata (`core/smart_organizer.py`, `main.py`, `web_app.py`)**
   - แสดงกล่องถามผู้ใช้ก่อนดำเนินการทุกครั้งว่าจะ **ส่งคืนโฟลเดอร์เดิมทั้งหมด** หรือ **แยกรูปกลุ่มที่เลือกออกไปสร้างโฟลเดอร์ใหม่** (ตามหมวดผลสแกน หรือโครงสร้าง `[ปี-เดือน-วัน] / [สถานที่] / [ชื่อบุคคล]`)
   - รองรับ EXIF `DateTimeOriginal` (fallback mtime), EXIF GPS + Reverse Geocoding พร้อมแคชลงตาราง `geocode_cache` ใน `cache.db` (ไม่มี GPS ลง `ไม่ระบุสถานที่`), และ Face Clustering (เลือก `กลุ่มครอบครัว` หรือ Copy แยกทุกชื่อ; ไม่มีหน้าคนลง `วิวและสิ่งของ`)
   - มีหน้าสรุป Preview จำนวนไฟล์และโฟลเดอร์ปลายทางให้ผู้ใช้กดยืนยันก่อนลงมือย้าย/คัดลอกจริงทุกครั้ง
3. **ขยายระบบเลขา AI (Interactive Local Folder Search Assistant) (`core/secretary_search.py`, `web_app.py`)**
   - ค้นหาข้ามโฟลเดอร์จาก `cache.db` และ Local Filesystem ด้วยภาษาธรรมชาติ (ชื่อไฟล์, วันที่, สถานที่, บุคคล/หน้าคน, ประเภทความเบลอ/โบเก้, หมวดหมู่, รูปที่ยังไม่เคยย้าย และอันดับโฟลเดอร์รูปเบลอเยอะที่สุด)
   - แสดงผลเป็น Thumbnail Grid / รายการโฟลเดอร์ที่คลิกเปิดได้ทันที พร้อมปุ่มลัดโต้ตอบในแชต (*เปิดโฟลเดอร์*, *พรีวิวเปรียบเทียบ*, *ย้าย/คัดลอกไปโฟลเดอร์ใหม่*, *ส่งคืนโฟลเดอร์เดิม*)
   - รองรับการถามต่อแบบ Multi-turn เช่น *"คัดเฉพาะรูปที่ชัดจากผลค้นหานี้แล้วสร้างโฟลเดอร์ชื่อ Best_Trip"*

---

## 3. สรุปประวัติเวอร์ชันก่อนหน้า (Recent Milestones)
- **`v1.8.0.87`**: แก้บั๊ก `install.sh` single pipe, รวม macOS CI (`macos-15-intel` + `.dmg`), SciPy/NumPy Python 3.9/3.11 markers (PR #27 & Issues #28-#29), และตั้งค่าระบบซิงค์ขึ้น Google Drive อัตโนมัติ (`sync_to_gdrive.py`)
- **`v1.8.0.86`**: Auto Platform & CPU Architecture Detection (`core/platform_utils.py`), จำ `lan_pin` + Wi-Fi Share ถาวร (`_app_profile/lan_profile.json`), Realtime Finalize Clear, Linux Desktop & Headless Personal Web App (`start_linux.sh`), Universal Installers (`install.sh`, `install.ps1`) และ Pillow/NumPy Python 3.9 Dependabot fix
- **`v1.8.0.85`**: Exact Aspect-Ratio Bucketing (100% Recall), O(N) Same-Size SHA-256 Grouping, Safe Undo Collision Handling และแก้ไข Windows x86/x64 CI (Issue #22)
- **`v1.8.0.84`**: Hash Bucketing & EXIF Time Indexing (10,000+ รูป), การนับจำนวนรูปโปร่งใส (`~1,500+ รูป`) + ปุ่ม Full Count, Preview Summary + Permission Error Report + 1-Click Undo และ `PROJECT_STATUS.md`
- **`v1.8.0.83`**: แก้ไข SQLite Cache Persistence + Auto Schema Migration สำหรับฟิลด์ `edge_sharpness`, `has_bokeh_subject`, `night_bokeh_orbs`, `is_landscape_scene` ทั้ง Python & Android + ขยาย CI matrix
- **`v1.8.0.82`**: Slide-down Navigation Menu, Strict Bokeh Gate, Scoped Cleanup (เฉพาะโฟลเดอร์ปัจจุบัน), OS Update Guide และเสียง AI เลขาผู้หญิง

---

## 4. ผลการรันเทสต์และ CI (`v1.8.0.90`)
- **Full Pytest Suite:** 176 passed, 1 skipped (รวม `test_v1_8_0_88_blur_finalize_secretary.py`, `test_v1_8_0_89_release.py`, และ `test_v1_8_0_90_intent_search_and_sync.py`)
- **CI Workflows (`.github/workflows/ci.yml` — Run `#50748085905`, commit `25f51fd`):** **PASSED ครบทุก Job สีเขียว 100%**
  - `Tests (windows-latest, x64)` (Python 3.11) — **PASSED**
  - `Tests (windows-latest, x86)` (Python 3.9 + `requirements_win32.txt`) — **PASSED**
  - `Tests (ubuntu-latest, x64)` (Python 3.11) — **PASSED**
  - `Build Linux Package (ubuntu-latest, x64)` — **PASSED**
  - `Android Test & Build (ubuntu-latest, JDK 17)` — **PASSED**
  - `macOS Test & Build (.app & .dmg)` (`macos-15-intel`, Python 3.11 + `hdiutil`) — **PASSED**
  - `Auto-close Resolved CI Issues` — **PASSED**
- **GitHub Release `v1.8.0.90` Verified Packages (ครบทั้ง 5 แพลตฟอร์ม + Universal Installers):**
  - `PhotoOrganizerAI-v1.8.0.90-win64.zip` (93,828,360 B | SHA-256: `288227f0ae4a500efb685371c42c5eb3917e15ff270fc4995c65c3c00007d972`)
  - `PhotoOrganizerAI-v1.8.0.90-win32.zip` (93,837,589 B | SHA-256: `d8d3ee109749bcce11197754ec2fab73c1cb7cfc945c36a8a232100e1e8f2c7b`)
  - `PhotoOrganizerAI-v1.8.0.90.apk` (54,117,435 B | SHA-256: `0251bacfe7cc8d8ff41dda8a8449c528e24da3e355f0d58b6374b350baf8071d`)
  - `PhotoOrganizerAI-v1.8.0.90-linux-x64.tar.gz` (441,097 B | SHA-256: `2dac90a3186744b09f39ec8cbd4005b0dc1046375f160a3c94331234d2c08348`)
  - `PhotoOrganizerAI-v1.8.0.90-macos-arm64.zip` (788,712 B | SHA-256: `3de45024a867ed3473f5743dc8431c6780091056090b7e39daa5d9664ad650ff`)
  - `PhotoOrganizerAI-v1.8.0.90-macos.dmg` (1,104,730 B | SHA-256: `ee28124f15be594de3bc3fdfd368fa2b13300a0137c386af28423aac6e1bf857`)
  - `install.sh` (7,030 B) & `install.ps1` (6,091 B)

---

## 5. แผนงานถัดไป (Next Roadmap)
- [ ] เพิ่ม Incremental Background Indexing สำหรับโฟลเดอร์รูปขนาด 50,000+ รูป พร้อมแถบความคืบหน้าแบบ non-blocking
- [ ] รองรับ Side-by-Side Comparison แบบ Zoom/Pan ซิงก์ 2 ภาพในหน้าดูชุดภาพและภาพซ้ำ
- [ ] เพิ่ม Export Report (CSV/JSON) สำหรับสรุปผลการคัดกรองและพื้นที่ที่ประหยัดได้ต่อเซสชัน
- [ ] ปรับปรุง Cloud Sync Resume + Conflict Resolution สำหรับ Google Drive / OneDrive / WebDAV
