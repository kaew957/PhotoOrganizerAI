# PhotoOrganizerAI — iOS / iPadOS Shortcuts (1-Tap Install Templates)

Apple requires `.shortcut` files on iOS/iPadOS 15+ to be cryptographically signed via macOS `shortcuts sign` or shared as an official **iCloud Shortcut Link** (`https://www.icloud.com/shortcuts/...`).

## Sign Once on macOS (10 seconds)
```bash
chmod +x sign_shortcuts_mac.sh
./sign_shortcuts_mac.sh
```
1. Double-click `PhotoAI_Delete_signed.shortcut` (or drag `PhotoAI_Delete.shortcut` into macOS **Shortcuts**).
2. Click **Share → Copy iCloud Link**.
3. Paste the `https://www.icloud.com/shortcuts/...` link into PhotoOrganizerAI's **🍎 ลบรูปออกจากไลบรารี iPhone / iPad** dialog so every iPhone/iPad user can install it in **1 tap** (and users who uninstalled Apple Shortcuts can install it free from the App Store link right beside it).
