#!/usr/bin/env bash
# Run on macOS to generate a clickable PhotoOrganizerAI.app bundle for /Applications or Desktop
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_DIR="$SCRIPT_DIR/dist/PhotoOrganizerAI.app"

rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

cat << 'EOF' > "$APP_DIR/Contents/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>PhotoOrganizerAI</string>
  <key>CFBundleDisplayName</key><string>PhotoOrganizerAI</string>
  <key>CFBundleIdentifier</key><string>com.kaew957.photoorganizerai.mac</string>
  <key>CFBundleVersion</key><string>1.3.0</string>
  <key>CFBundleShortVersionString</key><string>1.3.0</string>
  <key>CFBundleExecutable</key><string>PhotoOrganizerAI</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict>
</plist>
EOF

cat << EOF > "$APP_DIR/Contents/MacOS/PhotoOrganizerAI"
#!/usr/bin/env bash
exec "${PROJECT_ROOT}/Start_PhotoOrganizerAI_Mac.command"
EOF
chmod +x "$APP_DIR/Contents/MacOS/PhotoOrganizerAI" "$PROJECT_ROOT/Start_PhotoOrganizerAI_Mac.command"

echo "Built macOS App Bundle: $APP_DIR"
echo "You can drag PhotoOrganizerAI.app into /Applications or double-click to launch."
