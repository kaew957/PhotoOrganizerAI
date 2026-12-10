#!/data/user/0/com.agy/files/usr/bin/bash
set -euo pipefail

export PATH="/data/user/0/com.agy/files/usr/bin:$PATH"
export HOME="/data/user/0/com.agy/files"
export JAVA_HOME="/data/user/0/com.agy/files/usr/lib/jvm/java-17-openjdk"
export PATH="$JAVA_HOME/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ANDROID_JAR="/data/user/0/com.agy/files/.android-sdk/android-34.jar"
KEYSTORE="/data/user/0/com.agy/files/.ssh/photoai-android.jks"
KEY_ALIAS="photoai"
KEY_PASS="photoorganizerai2026"

BUILD_DIR="/data/user/0/com.agy/files/.gemini/antigravity-app/scratch/photoai-apk-build"
DIST_DIR="$SCRIPT_DIR/dist"
DOWNLOAD_APK="/storage/emulated/0/Download/PhotoOrganizerAI.apk"

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/compiled_res" "$BUILD_DIR/gen" "$BUILD_DIR/classes" "$BUILD_DIR/dex" "$SCRIPT_DIR/assets" "$DIST_DIR"

echo "=== 1. Sync latest mobile HTML into assets/index.html ==="
python3 - "$PROJECT_ROOT" "$SCRIPT_DIR/assets/index.html" << 'EOF'
import sys, pathlib
sys.path.insert(0, sys.argv[1])
import web_app
pathlib.Path(sys.argv[2]).write_text(web_app.MOBILE_HTML, encoding="utf-8")
print("Wrote assets/index.html:", len(web_app.MOBILE_HTML), "chars")
EOF

echo "=== 2. Compile Android resources with aapt2 ==="
aapt2 compile --dir "$SCRIPT_DIR/res" -o "$BUILD_DIR/compiled_res/res.zip"
aapt2 link \
  -o "$BUILD_DIR/unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$SCRIPT_DIR/AndroidManifest.xml" \
  -A "$SCRIPT_DIR/assets" \
  --java "$BUILD_DIR/gen" \
  --auto-add-overlay \
  "$BUILD_DIR/compiled_res/res.zip"

echo "=== 3. Compile Java sources ==="
find "$SCRIPT_DIR/src" "$BUILD_DIR/gen" -name "*.java" > "$BUILD_DIR/sources.txt"
javac \
  -source 11 -target 11 \
  -encoding UTF-8 \
  -cp "$ANDROID_JAR" \
  -d "$BUILD_DIR/classes" \
  @"$BUILD_DIR/sources.txt"

echo "=== 4. Dex bytecode with d8 ==="
CLASS_FILES=()
while IFS= read -r -d '' f; do
  CLASS_FILES+=("$f")
done < <(find "$BUILD_DIR/classes" -name "*.class" -print0)

d8 \
  --min-api 23 \
  --lib "$ANDROID_JAR" \
  --output "$BUILD_DIR/dex" \
  "${CLASS_FILES[@]}"

echo "=== 5. Package classes.dex into APK with 4-byte alignment ==="
python3 - "$BUILD_DIR/unsigned.apk" "$BUILD_DIR/dex/classes.dex" "$BUILD_DIR/aligned.apk" << 'EOF'
import sys, zipfile

src_apk, dex_path, out_apk = sys.argv[1], sys.argv[2], sys.argv[3]
with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(out_apk, "w", compression=zipfile.ZIP_DEFLATED) as zout:
    for info in zin.infolist():
        data = zin.read(info.filename)
        zout.writestr(info, data)
    with open(dex_path, "rb") as df:
        dex_data = df.read()
    zi = zipfile.ZipInfo("classes.dex")
    zi.compress_type = zipfile.ZIP_DEFLATED
    zout.writestr(zi, dex_data)
print("Packaged aligned.apk with classes.dex")
EOF

echo "=== 6. Generate keystore (if needed) & sign APK ==="
if [ ! -f "$KEYSTORE" ]; then
  keytool -genkeypair -v \
    -keystore "$KEYSTORE" \
    -storepass "$KEY_PASS" \
    -keypass "$KEY_PASS" \
    -alias "$KEY_ALIAS" \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=PhotoOrganizerAI, OU=Mobile, O=kaew957, L=Bangkok, S=Bangkok, C=TH"
  chmod 600 "$KEYSTORE"
fi

apksigner sign \
  --ks "$KEYSTORE" \
  --ks-key-alias "$KEY_ALIAS" \
  --ks-pass "pass:$KEY_PASS" \
  --key-pass "pass:$KEY_PASS" \
  --min-sdk-version 23 \
  --v1-signing-enabled true \
  --v2-signing-enabled true \
  --v3-signing-enabled true \
  --out "$DIST_DIR/PhotoOrganizerAI.apk" \
  "$BUILD_DIR/aligned.apk"

echo "=== 7. Verify signed APK ==="
apksigner verify --verbose "$DIST_DIR/PhotoOrganizerAI.apk"
cp "$DIST_DIR/PhotoOrganizerAI.apk" "$DOWNLOAD_APK"
ls -lh "$DIST_DIR/PhotoOrganizerAI.apk" "$DOWNLOAD_APK"
