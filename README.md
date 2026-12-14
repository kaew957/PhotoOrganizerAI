# PhotoOrganizerAI

AI-powered photo organization suite for **Android**, **Windows (32/64-bit)**, **macOS**, and **iOS / Web** — featuring blur & closed-eye detection, duplicate detection, semantic burst grouping, 30-day safe trash, multi-device Wi-Fi/Tailscale transfer, and built-in auto-updates.

---

## Installation & Build

### Windows (Desktop / Web UI)
```powershell
git clone https://github.com/kaew957/PhotoOrganizerAI.git
cd PhotoOrganizerAI
.\Start_PhotoOrganizerAI_Windows.bat
```
Or build a standalone Windows `.exe`:
```powershell
.\build_windows_exe.ps1
```

### macOS
```bash
git clone https://github.com/kaew957/PhotoOrganizerAI.git
cd PhotoOrganizerAI
./Start_PhotoOrganizerAI_Mac.command
```

### Android APK (Unified Cross-Device Build)
Both Android/Linux/Termux and Windows build scripts sign the APK using the same unified project keystore (`android-app/keystore/photoorganizer_dev.jks`) and automatically increment `android:versionCode` from the git commit count:

- **Linux / Termux / Antigravity Android:**
  ```bash
  bash android-app/build_apk.sh
  ```
- **Windows (PowerShell):**
  ```powershell
  .\android-app\build.ps1
  ```

The signed APK is output with its version in the filename at `android-app/dist/PhotoOrganizerAI-v<versionName>.apk` (and copied to `/storage/emulated/0/Download/PhotoOrganizerAI-v<versionName>.apk` on Android), and verified automatically with `apksigner verify`.

---

## Update Guide & Legacy Keystore Migration

> [!IMPORTANT]
> **สำหรับผู้ใช้งานแอป Android เวอร์ชันเก่า (ต่ำกว่า build 50 / ลงนามด้วย Keystore เดิม `.ssh/photoai-android.jks`):**
>
> ตั้งแต่ **v1.8.0.50 (build 50)** เป็นต้นไป โปรเจกต์เปลี่ยนมาใช้ไฟล์ลายเซ็นดิจิทัลมาตรฐานร่วมกัน (`android-app/keystore/photoorganizer_dev.jks`) เพื่อให้สามารถบิลด์และติดตั้งอัปเดตทับตัวเดิมได้ทั้งจากมือถือและ Windows
>
> หากติดตั้งทับเวอร์ชันเก่าโดยตรง Android จะแจ้งเตือน **"แพ็กเกจขัดแย้งกับแพ็กเกจที่มีอยู่" (App not installed as package appears to conflict with an existing package)** — กรุณาทำตามขั้นตอนต่อไปนี้ **เฉพาะครั้งนี้เพียง 1 ครั้ง**:
> 1. **ดาวน์โหลดไฟล์ APK เวอร์ชันใหม่ก่อน** (เก็บไว้ในโฟลเดอร์ `Download`)
> 2. **ถอนการติดตั้ง (Uninstall) แอปเวอร์ชันเก่าออก 1 ครั้ง** (สามารถกดปุ่มทางลัด `⚙ เปิด App Info เพื่อถอนการติดตั้งตัวเก่า` ในหน้าต่างแจ้งเตือนอัปเดตได้ทันที)
> 3. **เปิดไฟล์ APK ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่**
>
> หลังจากติดตั้งเวอร์ชัน build 50 ขึ้นไปแล้ว การอัปเดตในอนาคตทั้งหมด (ทั้งจากระบบอัปเดตในแอป หรือสลับบิลด์ระหว่างมือถือกับ Windows) จะสามารถ **ติดตั้งอัปเดตทับได้ทันทีโดยไม่ต้องลบแอปอีก**

> [!NOTE]
> **English — One-Time Reinstall Notice for Legacy Android Builds (< build 50):**
>
> Starting with **v1.8.0.50 (versionCode 50)**, PhotoOrganizerAI uses a unified signing keystore (`android-app/keystore/photoorganizer_dev.jks`) across Android and Windows builds.
>
> If you currently have an older build signed with the legacy local keystore installed, Android will reject an in-place upgrade with *"package appears to conflict with an existing package"*. To migrate cleanly **(one time only)**:
> 1. Download the new APK first (saved in your `Download` folder).
> 2. Uninstall the old version once (you can tap the **Open App Info** shortcut in the in-app update dialog).
> 3. Open the downloaded APK to install the new version.
>
> All future updates (`versionCode >= 50`) install seamlessly in-place with no reinstall warning.

---

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```
