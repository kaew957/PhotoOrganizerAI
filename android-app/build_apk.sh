#!/data/user/0/com.agy/files/usr/bin/bash
set -euo pipefail

# Configure environment for Antigravity Android / Termux / Linux
if [ -d "/data/user/0/com.agy/files/usr/bin" ]; then
  export PATH="/data/user/0/com.agy/files/usr/bin:$PATH"
  export HOME="${HOME:-/data/user/0/com.agy/files}"
fi
if [ -z "${JAVA_HOME:-}" ] && [ -d "/data/user/0/com.agy/files/usr/lib/jvm/java-17-openjdk" ]; then
  export JAVA_HOME="/data/user/0/com.agy/files/usr/lib/jvm/java-17-openjdk"
fi
if [ -n "${JAVA_HOME:-}" ] && [ -d "$JAVA_HOME/bin" ]; then
  export PATH="$JAVA_HOME/bin:$PATH"
fi
export GIT_CONFIG_NOSYSTEM=1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
MANIFEST_PATH="$SCRIPT_DIR/AndroidManifest.xml"

# Resolve android.jar
if [ -n "${ANDROID_JAR:-}" ] && [ -f "$ANDROID_JAR" ]; then
  :
elif [ -f "/data/user/0/com.agy/files/.android-sdk/android-34.jar" ]; then
  ANDROID_JAR="/data/user/0/com.agy/files/.android-sdk/android-34.jar"
else
  SDK_ROOT="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}"
  ANDROID_JAR=""
  if [ -n "$SDK_ROOT" ] && [ -d "$SDK_ROOT/platforms" ]; then
    if [ -f "$SDK_ROOT/platforms/android-34/android.jar" ]; then
      ANDROID_JAR="$SDK_ROOT/platforms/android-34/android.jar"
    else
      ANDROID_JAR="$(find "$SDK_ROOT/platforms" -maxdepth 2 -name "android.jar" | sort -V | tail -n 1 || true)"
    fi
  fi
fi

if [ -z "${ANDROID_JAR:-}" ] || [ ! -f "$ANDROID_JAR" ]; then
  echo "ERROR: android.jar not found. Set ANDROID_JAR or ANDROID_SDK_ROOT." >&2
  exit 1
fi

# Unified shared project keystore (identical across Android/Linux and Windows builds)
KEYSTORE_DIR="$SCRIPT_DIR/keystore"
KEYSTORE="$KEYSTORE_DIR/photoorganizer_dev.jks"
KEY_ALIAS="photoorganizer_dev"
STORE_PASS="PhotoOrganizerDev2026"
KEY_PASS="PhotoOrganizerDev2026"
KEY_DNAME="CN=PhotoOrganizerAI, OU=Mobile, O=kaew957, L=Bangkok, S=Bangkok, C=TH"

if [ -d "/data/user/0/com.agy/files/.gemini/antigravity-app/scratch" ]; then
  BUILD_DIR="/data/user/0/com.agy/files/.gemini/antigravity-app/scratch/photoai-apk-build"
else
  BUILD_DIR="${TMPDIR:-/tmp}/photoai-apk-build"
fi
DIST_DIR="$SCRIPT_DIR/dist"
DOWNLOAD_DIR="/storage/emulated/0/Download"

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/compiled_res" "$BUILD_DIR/gen" "$BUILD_DIR/classes" "$BUILD_DIR/dex" "$SCRIPT_DIR/assets" "$DIST_DIR" "$KEYSTORE_DIR"

echo "=== 0. Compute auto-increment versionCode & sync AndroidManifest.xml ==="
git config --global --add safe.directory "$PROJECT_ROOT" >/dev/null 2>&1 || true
GIT_COMMIT_COUNT="$(git -C "$PROJECT_ROOT" rev-list --count HEAD 2>/dev/null || echo 0)"
if ! [[ "$GIT_COMMIT_COUNT" =~ ^[0-9]+$ ]]; then
  GIT_COMMIT_COUNT=0
fi

VERSION_INFO="$(python3 - "$PROJECT_ROOT" "$MANIFEST_PATH" "$GIT_COMMIT_COUNT" "${PHOTOAI_VERSION_CODE:-}" << 'EOF'
import re, sys
from pathlib import Path

project_root = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
git_count = int(sys.argv[3] or 0)
override_code = sys.argv[4].strip()

manifest_xml = manifest_path.read_text(encoding="utf-8")
m_code = re.search(r'android:versionCode="(\d+)"', manifest_xml)
m_name = re.search(r'android:versionName="([^"]+)"', manifest_xml)
cur_code = int(m_code.group(1)) if m_code else 1
cur_name = m_name.group(1) if m_name else "1.8.0"

# Determine base semantic version (MAJOR.MINOR.PATCH) from config.py or manifest
base_ver = ""
cfg_path = project_root / "config.py"
cfg_code = 0
if cfg_path.is_file():
    cfg_text = cfg_path.read_text(encoding="utf-8")
    m_cfg = re.search(r'APP_VERSION_NAME\s*=\s*["\']([^"\']+)["\']', cfg_text)
    if m_cfg:
        base_ver = m_cfg.group(1).strip()
    m_cfg_code = re.search(r'APP_VERSION_CODE\s*=\s*(\d+)', cfg_text)
    if m_cfg_code:
        cfg_code = int(m_cfg_code.group(1))

if not base_ver:
    base_ver = cur_name

parts = re.findall(r'\d+', base_ver)
while len(parts) < 3:
    parts.append("0")
base_semver = ".".join(parts[:3])

if override_code.isdigit() and int(override_code) > 0:
    new_code = int(override_code)
elif cfg_code > 0:
    new_code = cfg_code
elif git_count > 0:
    new_code = max(git_count, cur_code)
else:
    new_code = cur_code + 1

if len(parts) >= 4 and new_code == cfg_code and base_ver:
    new_name = base_ver
else:
    new_name = f"{base_semver}.{new_code}"

updated_xml = re.sub(
    r'android:versionCode="\d+"',
    f'android:versionCode="{new_code}"',
    manifest_xml,
    count=1,
)
updated_xml = re.sub(
    r'android:versionName="[^"]+"',
    f'android:versionName="{new_name}"',
    updated_xml,
    count=1,
)

if updated_xml != manifest_xml:
    manifest_path.write_text(updated_xml, encoding="utf-8")

print(f"{new_code}|{new_name}")
EOF
)"

VERSION_CODE="${VERSION_INFO%%|*}"
VERSION_NAME="${VERSION_INFO#*|}"
APK_FILENAME="PhotoOrganizerAI-v${VERSION_NAME}.apk"
VERSIONED_DIST_APK="$DIST_DIR/$APK_FILENAME"
COMPAT_DIST_APK="$DIST_DIR/PhotoOrganizerAI.apk"
DOWNLOAD_APK="$DOWNLOAD_DIR/$APK_FILENAME"
echo "Resolved versionCode=$VERSION_CODE (git commits=$GIT_COMMIT_COUNT), versionName=$VERSION_NAME, apk=$APK_FILENAME"

echo "=== 1. Sync latest mobile HTML & multilingual user guide bundle into assets/ ==="
python3 - "$PROJECT_ROOT" "$SCRIPT_DIR/assets/index.html" "$VERSION_NAME" "$SCRIPT_DIR/assets/user_guide_bundle.json" << 'EOF'
import json, sys, pathlib
sys.path.insert(0, sys.argv[1])
import web_app
import config
from core import user_guide
html = web_app.MOBILE_HTML.replace(f"v{config.APP_VERSION_NAME}", f"v{sys.argv[3]}")
pathlib.Path(sys.argv[2]).write_text(html, encoding="utf-8")
print("Wrote assets/index.html:", len(html), "chars (baked v" + sys.argv[3] + ")")

bundle = {
    "supported_langs": list(user_guide.SUPPORTED_GUIDE_LANGS),
    "content_by_lang": {lang: user_guide.get_guide_content(lang) for lang in user_guide.SUPPORTED_GUIDE_LANGS},
    "intents": user_guide.GUIDE_INTENTS,
    "synonyms": user_guide.GUIDE_SYNONYMS,
}
bundle_text = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
pathlib.Path(sys.argv[4]).write_text(bundle_text, encoding="utf-8")
print("Wrote assets/user_guide_bundle.json:", len(bundle_text), "chars (", len(user_guide.SUPPORTED_GUIDE_LANGS), "langs )")
EOF

echo "=== 1b. Ensure bundled rclone native libraries (arm64-v8a & armeabi-v7a) ==="
NATIVE_LIBS_DIR="$SCRIPT_DIR/native-libs"
python3 - "$NATIVE_LIBS_DIR" << 'EOF'
import io, os, ssl, sys, urllib.request, zipfile
from pathlib import Path

base = Path(sys.argv[1])
ca_file = os.environ.get("SSL_CERT_FILE") or "/data/user/0/com.agy/files/usr/etc/tls/cert.pem"
ctx = ssl.create_default_context(cafile=ca_file) if os.path.isfile(ca_file) else ssl.create_default_context()
targets = [
    ("arm64-v8a", "https://downloads.rclone.org/rclone-current-linux-arm64.zip"),
    ("armeabi-v7a", "https://downloads.rclone.org/rclone-current-linux-arm-v7.zip"),
]
for abi, url in targets:
    out_path = base / abi / "librclone.so"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.is_file() and out_path.stat().st_size > 1_000_000:
        with open(out_path, "rb") as fp:
            if fp.read(4) == b"\x7fELF":
                print(f"Using cached {abi}/librclone.so ({out_path.stat().st_size:,} bytes)")
                continue
    print(f"Downloading rclone ({abi}) from {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "PhotoOrganizerAI-Build/1.8"})
    with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
        raw = resp.read()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        member = next((i for i in zf.infolist() if not i.is_dir() and Path(i.filename).name == "rclone"), None)
        if member is None:
            raise RuntimeError(f"rclone binary not found in {url}")
        data = zf.read(member)
    if data[:4] != b"\x7fELF":
        raise RuntimeError(f"Invalid ELF binary for {abi}")
    out_path.write_bytes(data)
    os.chmod(out_path, 0o755)
    print(f"Extracted {abi}/librclone.so ({len(data):,} bytes)")
EOF

echo "=== 2. Compile Android resources with aapt2 ==="
aapt2 compile --dir "$SCRIPT_DIR/res" -o "$BUILD_DIR/compiled_res/res.zip"
aapt2 link \
  -o "$BUILD_DIR/unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$MANIFEST_PATH" \
  --version-code "$VERSION_CODE" \
  --version-name "$VERSION_NAME" \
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

echo "=== 5. Package classes.dex & native libs (librclone.so) into APK with 4-byte alignment ==="
python3 - "$BUILD_DIR/unsigned.apk" "$BUILD_DIR/dex/classes.dex" "$BUILD_DIR/unaligned.apk" "$NATIVE_LIBS_DIR" << 'EOF'
import shutil, sys, zipfile
from pathlib import Path

src_apk, dex_path, out_apk, native_dir = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(out_apk, "w", compression=zipfile.ZIP_DEFLATED) as zout:
    for info in zin.infolist():
        data = zin.read(info.filename)
        zout.writestr(info, data)
    with open(dex_path, "rb") as df:
        dex_data = df.read()
    zi = zipfile.ZipInfo("classes.dex")
    zi.compress_type = zipfile.ZIP_DEFLATED
    zout.writestr(zi, dex_data)

    packaged_libs = []
    for abi in ("arm64-v8a", "armeabi-v7a"):
        so_path = native_dir / abi / "librclone.so"
        if not so_path.is_file() or so_path.stat().st_size <= 0:
            raise RuntimeError(f"Missing required native library: {so_path}")
        arc_name = f"lib/{abi}/librclone.so"
        zi_lib = zipfile.ZipInfo(arc_name)
        zi_lib.compress_type = zipfile.ZIP_DEFLATED
        zi_lib.external_attr = 0o755 << 16
        with open(so_path, "rb") as src_f, zout.open(zi_lib, "w") as dst_f:
            shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
        packaged_libs.append(f"{arc_name} ({so_path.stat().st_size:,} B)")
print("Packaged unaligned.apk with classes.dex +", ", ".join(packaged_libs))
EOF

zipalign -f -p 4 "$BUILD_DIR/unaligned.apk" "$BUILD_DIR/aligned.apk"

echo "=== 6. Ensure shared keystore (create ONLY if missing) & sign APK ==="
if [ ! -f "$KEYSTORE" ]; then
  echo "Keystore not found. Generating shared keystore at: $KEYSTORE"
  keytool -genkeypair -v \
    -storetype PKCS12 \
    -keystore "$KEYSTORE" \
    -storepass "$STORE_PASS" \
    -keypass "$KEY_PASS" \
    -alias "$KEY_ALIAS" \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "$KEY_DNAME"
else
  echo "Using existing shared keystore: $KEYSTORE (not regenerating)"
fi

apksigner sign \
  --ks "$KEYSTORE" \
  --ks-key-alias "$KEY_ALIAS" \
  --ks-pass "pass:$STORE_PASS" \
  --key-pass "pass:$KEY_PASS" \
  --min-sdk-version 23 \
  --v1-signing-enabled true \
  --v2-signing-enabled true \
  --v3-signing-enabled true \
  --out "$VERSIONED_DIST_APK" \
  "$BUILD_DIR/aligned.apk"

echo "=== 7. Verify signed APK ==="
apksigner verify --verbose --print-certs "$VERSIONED_DIST_APK"

# Keep compatibility copy in dist/ and copy versioned APK to Android Download/
cp "$VERSIONED_DIST_APK" "$COMPAT_DIST_APK"
if [ -d "$DOWNLOAD_DIR" ] && [ -w "$DOWNLOAD_DIR" ]; then
  cp "$VERSIONED_DIST_APK" "$DOWNLOAD_APK"
  echo "Copied versioned APK to $DOWNLOAD_APK"
fi

echo "=== 8. Generate update.json manifest with SHA-256 ==="
python3 - "$MANIFEST_PATH" "$VERSIONED_DIST_APK" "$PROJECT_ROOT/update.json" "$APK_FILENAME" << 'EOF'
import hashlib, json, re, sys, datetime
from pathlib import Path

manifest_xml = Path(sys.argv[1]).read_text(encoding="utf-8")
apk_path = Path(sys.argv[2])
out_json = Path(sys.argv[3])
apk_filename = sys.argv[4]

vcode = int(re.search(r'versionCode="(\d+)"', manifest_xml).group(1))
vname = re.search(r'versionName="([^"]+)"', manifest_xml).group(1)
sha = hashlib.sha256(apk_path.read_bytes()).hexdigest()

prev_notes = ""
prev_min_compat = 50
prev_requires_reinstall = True
default_reinstall_notice = (
    "เวอร์ชันนี้เปลี่ยนมาใช้ลายเซ็นดิจิทัล (Keystore) มาตรฐานใหม่ร่วมกันทั้งมือถือและ Windows — "
    "กรุณาดาวน์โหลดไฟล์ APK ก่อน แล้วถอนการติดตั้งแอปเวอร์ชันเก่าออก 1 ครั้ง "
    "จากนั้นเปิดไฟล์ที่ดาวน์โหลดไว้เพื่อติดตั้งใหม่ (หลังจากนี้จะอัปเดตทับได้ทันที)\n"
    "This release migrates to a unified signing keystore across Android and Windows. "
    "Please download the APK first, uninstall the previous version once, then open the downloaded APK "
    "to install (future updates will install seamlessly in-place)."
)
prev_reinstall_notice = ""
prev_platforms = {}
prev_win = {}
if out_json.exists():
    try:
        prev = json.loads(out_json.read_text(encoding="utf-8"))
        if str(prev.get("versionName", "")) == vname and prev.get("notes"):
            prev_notes = str(prev["notes"])
        if int(prev.get("min_compatible_version_code") or 0) > 0:
            prev_min_compat = int(prev["min_compatible_version_code"])
        if "requires_reinstall" in prev:
            prev_requires_reinstall = bool(prev["requires_reinstall"])
        if prev.get("reinstall_notice"):
            prev_reinstall_notice = str(prev["reinstall_notice"])
        if isinstance(prev.get("platforms"), dict):
            prev_platforms = dict(prev["platforms"])
        if str(prev.get("versionName", "")) == vname and isinstance(prev_platforms.get("windows"), dict):
            prev_win = dict(prev_platforms["windows"])
    except Exception:
        pass

release_url = f"https://github.com/kaew957/PhotoOrganizerAI/releases/tag/v{vname}"
apk_url = f"https://github.com/kaew957/PhotoOrganizerAI/releases/download/v{vname}/{apk_filename}"
win_entry = prev_win or {
    "fileName": f"PhotoOrganizerAI-v{vname}-win64.zip",
    "exeFileName": "PhotoOrganizerAI.exe",
    "downloadUrl": release_url,
    "sha256": "",
    "sizeBytes": 0,
    "arch": "64bit",
    "releaseUrl": release_url,
    "sourceZipUrl": "https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip",
}
platforms = {
    "windows": win_entry,
    "android": {
        "fileName": apk_filename,
        "downloadUrl": apk_url,
        "sha256": sha,
        "sizeBytes": apk_path.stat().st_size,
        "releaseUrl": release_url,
        "requires_reinstall": prev_requires_reinstall,
        "min_compatible_version_code": prev_min_compat,
    },
    "macos": prev_platforms.get("macos") or {
        "downloadUrl": "https://github.com/kaew957/PhotoOrganizerAI/archive/refs/heads/main.zip",
        "releaseUrl": release_url,
        "installMode": "source_zip",
    },
    "ios": prev_platforms.get("ios") or {
        "downloadUrl": release_url,
        "releaseUrl": release_url,
        "installMode": "xcode_or_pwa",
    },
}

doc = {
    "versionCode": vcode,
    "versionName": vname,
    "releaseUrl": release_url,
    "apkFileName": apk_filename,
    "downloadUrl": apk_url,
    "apkDownloadUrl": apk_url,
    "sha256": sha,
    "sizeBytes": apk_path.stat().st_size,
    "windowsFileName": win_entry.get("fileName", ""),
    "windowsDownloadUrl": win_entry.get("downloadUrl", release_url),
    "windowsSha256": win_entry.get("sha256", ""),
    "windowsSizeBytes": int(win_entry.get("sizeBytes") or 0),
    "publishedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "requires_reinstall": prev_requires_reinstall,
    "min_compatible_version_code": prev_min_compat,
    "reinstall_notice": prev_reinstall_notice or default_reinstall_notice,
    "notes": prev_notes or f"PhotoOrganizerAI v{vname} (Universal Android 6.0-15+, Windows 32/64-bit, Full 8-Language UI & Auto-Updater)",
    "platforms": platforms,
}
out_json.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print("Wrote update.json:", doc["versionName"], "code=", doc["versionCode"], "apk=", apk_filename, "sha256=", sha[:16] + "...")
EOF

ls -lh "$VERSIONED_DIST_APK" "$COMPAT_DIST_APK" "$PROJECT_ROOT/update.json" "$KEYSTORE"
if [ -f "$DOWNLOAD_APK" ]; then
  ls -lh "$DOWNLOAD_APK"
fi
