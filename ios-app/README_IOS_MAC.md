# PhotoOrganizerAI — iOS / iPadOS / macOS (SwiftUI + Xcode)

โปรเจกต์ Native SwiftUI สำหรับ **iPhone (iOS 16+)**, **iPad (iPadOS 16+)** และ **Mac (Apple Silicon / Mac Catalyst)**

## ฟีเจอร์ในเวอร์ชัน Native iOS / iPadOS
- **สแกนตรงจาก Apple Photos Library (`PHPhotoLibrary`)** และย้ายรูปที่ไม่ต้องการเข้า **Recently Deleted (ถังขยะ 30 วันของ iOS)** ได้ทันที
- **สแกนตรงจาก External USB-C SSD / Flash Drive / Files App** ผ่าน Security-Scoped Folder Picker
- **ครบ 3 ขั้นตอน:** คัดแยกภาพเบลอ (Laplacian) • ค้นหารูปซ้ำ (64-bit dHash) • จัดกลุ่มภาพชุด & คัด Best Pick (HSV + Spatial Cosine Similarity)
- **Pause / Resume / Stop / Rescan / Clear Cache** พร้อมบันทึกแคชและประวัติการสแกนไว้ในเครื่อง
- **เชื่อมต่อ Android / Mac / PC** ผ่าน Wi-Fi / Tailscale จากแท็บ `เชื่อมต่อ`

## วิธี Build ลง iPhone / iPad / Mac บนเครื่อง Mac (3 ขั้นตอน)
1. โคลนโปรเจกต์บนเครื่อง Mac:
   ```bash
   git clone https://github.com/kaew957/PhotoOrganizerAI.git
   ```
2. ดับเบิลคลิกเปิด **`ios-app/PhotoOrganizerAI.xcodeproj`** ด้วย **Xcode 15 ขึ้นไป**
3. เลือก Target **PhotoOrganizerAI** → แท็บ **Signing & Capabilities** → เลือก **Team (Apple ID ของคุณ)** → เสียบสาย iPhone/iPad (หรือเลือก **My Mac**) → กด **▶ Run (⌘R)**
