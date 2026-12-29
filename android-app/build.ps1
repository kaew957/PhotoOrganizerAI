# Build & sign PhotoOrganizerAI Android APK on Windows
# Uses the SAME unified project keystore and auto-incrementing versionCode as build_apk.sh
$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $ScriptDir
$ManifestPath = Join-Path $ScriptDir "AndroidManifest.xml"
$DistDir = Join-Path $ScriptDir "dist"
$AssetsDir = Join-Path $ScriptDir "assets"

# Unified shared project keystore (MUST match android-app/build_apk.sh)
$KeystoreDir = Join-Path $ScriptDir "keystore"
$KeystorePath = Join-Path $KeystoreDir "photoorganizer_dev.jks"
$KeyAlias = "photoorganizer_dev"
$StorePass = "PhotoOrganizerDev2026"
$KeyPass = "PhotoOrganizerDev2026"
$KeyDname = "CN=PhotoOrganizerAI, OU=Mobile, O=kaew957, L=Bangkok, S=Bangkok, C=TH"

function Find-Tool {
    param(
        [string[]]$CandidatePaths,
        [string]$CommandName
    )
    foreach ($p in $CandidatePaths) {
        if ($p -and (Test-Path $p)) {
            return (Resolve-Path $p).Path
        }
    }
    $cmd = Get-Command $CommandName -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    return $null
}

function Invoke-Native {
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$StepName
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    if ($code -ne 0) {
        throw "$StepName failed with exit code $code"
    }
}

function Invoke-PythonInline {
    param([string]$PythonPath, [string]$ScriptText, [string[]]$ScriptArgs, [string]$TempDir, [string]$StepName)
    $tmpPy = Join-Path $TempDir ("_poai_" + ([Guid]::NewGuid().ToString("N")) + ".py")
    [System.IO.File]::WriteAllText($tmpPy, $ScriptText, (New-Object System.Text.UTF8Encoding($false)))
    try {
        $allArgs = @($tmpPy) + $ScriptArgs
        Invoke-Native -FilePath $PythonPath -Arguments $allArgs -StepName $StepName
    } finally {
        Remove-Item -Force $tmpPy -ErrorAction SilentlyContinue
    }
}

# 1. Locate Python
$PythonExe = Find-Tool -CandidatePaths @(
    (Join-Path $ProjectRoot "venv\Scripts\python.exe"),
    (Join-Path $ProjectRoot ".venv\Scripts\python.exe")
) -CommandName "python"
if (-not $PythonExe) {
    $PythonExe = Find-Tool -CandidatePaths @() -CommandName "python3"
}
if (-not $PythonExe) {
    throw "Python not found. Please install Python 3 or activate the project virtualenv."
}

# 2. Locate JDK (javac & keytool)
$JavaBinCandidates = @()
if ($env:JAVA_HOME) {
    $JavaBinCandidates += (Join-Path $env:JAVA_HOME "bin")
}
$JavaSearchRoots = @(
    "C:\Program Files\Android\Android Studio\jbr\bin",
    "C:\Program Files\Eclipse Adoptium",
    "C:\Program Files\Java",
    "C:\Program Files\Microsoft"
)
foreach ($root in $JavaSearchRoots) {
    if (Test-Path $root) {
        if (Test-Path (Join-Path $root "javac.exe")) {
            $JavaBinCandidates += $root
        } else {
            Get-ChildItem -Path $root -Directory -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending |
                ForEach-Object {
                    $b = Join-Path $_.FullName "bin"
                    if (Test-Path (Join-Path $b "javac.exe")) {
                        $JavaBinCandidates += $b
                    }
                }
        }
    }
}

$JavacExe = Find-Tool -CandidatePaths ($JavaBinCandidates | ForEach-Object { Join-Path $_ "javac.exe" }) -CommandName "javac"
$KeytoolExe = Find-Tool -CandidatePaths ($JavaBinCandidates | ForEach-Object { Join-Path $_ "keytool.exe" }) -CommandName "keytool"
if (-not $JavacExe) { throw "javac.exe not found. Please install JDK 11/17+ and set JAVA_HOME." }
if (-not $KeytoolExe) { throw "keytool.exe not found. Please install JDK 11/17+ and set JAVA_HOME." }

# Ensure JAVA_HOME and PATH include the discovered JDK so d8.bat & apksigner.bat find java.exe
$JdkBinDir = Split-Path -Parent $JavacExe
if (-not $env:JAVA_HOME) {
    $env:JAVA_HOME = Split-Path -Parent $JdkBinDir
}
if ($env:PATH -notlike "*$JdkBinDir*") {
    $env:PATH = "$JdkBinDir;$env:PATH"
}

# 3. Locate Android SDK (build-tools & android.jar)
$SdkCandidates = @(
    $env:ANDROID_SDK_ROOT,
    $env:ANDROID_HOME,
    (Join-Path $env:LOCALAPPDATA "Android\Sdk"),
    "C:\Android\Sdk",
    "C:\Android"
) | Where-Object { $_ -and (Test-Path $_) }

$SdkRoot = $SdkCandidates | Select-Object -First 1
if (-not $SdkRoot) {
    throw "Android SDK not found. Install Android SDK build-tools & platform-34, or set ANDROID_SDK_ROOT / ANDROID_HOME."
}

$BuildToolsDir = $null
$BuildToolsParent = Join-Path $SdkRoot "build-tools"
if (Test-Path $BuildToolsParent) {
    $BuildToolsDir = Get-ChildItem -Path $BuildToolsParent -Directory |
        Sort-Object {
            try { [version]($_.Name -replace '[^0-9\.].*$', '') } catch { [version]"0.0.0" }
        } -Descending |
        Where-Object {
            (Test-Path (Join-Path $_.FullName "aapt2.exe")) -and
            (Test-Path (Join-Path $_.FullName "apksigner.bat"))
        } |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $BuildToolsDir) {
    throw "Android SDK build-tools (with aapt2.exe and apksigner.bat) not found under $BuildToolsParent"
}

$Aapt2Exe = Join-Path $BuildToolsDir "aapt2.exe"
$D8Bat = Join-Path $BuildToolsDir "d8.bat"
$ZipalignExe = Join-Path $BuildToolsDir "zipalign.exe"
$ApksignerBat = Join-Path $BuildToolsDir "apksigner.bat"

$AndroidJar = $env:ANDROID_JAR
if (-not ($AndroidJar -and (Test-Path $AndroidJar))) {
    $PreferredJar = Join-Path $SdkRoot "platforms\android-34\android.jar"
    if (Test-Path $PreferredJar) {
        $AndroidJar = $PreferredJar
    } else {
        $PlatformsParent = Join-Path $SdkRoot "platforms"
        if (Test-Path $PlatformsParent) {
            $AndroidJar = Get-ChildItem -Path $PlatformsParent -Directory |
                Sort-Object {
                    if ($_.Name -match '(\d+)') { [int]$Matches[1] } else { 0 }
                } -Descending |
                ForEach-Object { Join-Path $_.FullName "android.jar" } |
                Where-Object { Test-Path $_ } |
                Select-Object -First 1
        }
    }
}
if (-not ($AndroidJar -and (Test-Path $AndroidJar))) {
    throw "android.jar not found under $SdkRoot\platforms. Please install Android SDK Platform 34."
}

Write-Host "Using Android SDK: $SdkRoot" -ForegroundColor DarkGray
Write-Host "Using Build-Tools: $BuildToolsDir" -ForegroundColor DarkGray
Write-Host "Using android.jar: $AndroidJar" -ForegroundColor DarkGray

$BuildDir = Join-Path $env:TEMP "photoai-apk-build"
if (Test-Path $BuildDir) {
    Remove-Item -Recurse -Force $BuildDir
}
New-Item -ItemType Directory -Force -Path `
    (Join-Path $BuildDir "compiled_res"),
    (Join-Path $BuildDir "gen"),
    (Join-Path $BuildDir "classes"),
    (Join-Path $BuildDir "dex"),
    $AssetsDir,
    $DistDir,
    $KeystoreDir | Out-Null

Write-Host "=== 0. Compute auto-increment versionCode & sync AndroidManifest.xml ===" -ForegroundColor Cyan
$GitCommitCount = 0
try {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $rawCount = (& git -C $ProjectRoot rev-list --count HEAD 2>$null | Out-String).Trim()
    $ErrorActionPreference = $prevPref
    if ($rawCount -match '^\d+$') {
        $GitCommitCount = [int]$rawCount
    }
} catch {
    $GitCommitCount = 0
}

$VersionScript = @'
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

base_ver = ""
cfg_path = project_root / "config.py"
if cfg_path.is_file():
    cfg_text = cfg_path.read_text(encoding="utf-8")
    m_cfg = re.search(r'APP_VERSION_NAME\s*=\s*["\']([^"\']+)["\']', cfg_text)
    if m_cfg:
        base_ver = m_cfg.group(1).strip()

if not base_ver:
    base_ver = cur_name

parts = re.findall(r'\d+', base_ver)
while len(parts) < 3:
    parts.append("0")
base_semver = ".".join(parts[:3])

if override_code.isdigit() and int(override_code) > 0:
    new_code = int(override_code)
elif git_count > 0:
    new_code = max(git_count, cur_code)
else:
    new_code = cur_code + 1

if (len(parts) >= 4 and new_code == cfg_code and base_ver):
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
'@

$OverrideCode = if ($env:PHOTOAI_VERSION_CODE) { $env:PHOTOAI_VERSION_CODE } else { "" }
$tmpVerPy = Join-Path $BuildDir "_compute_ver.py"; [System.IO.File]::WriteAllText($tmpVerPy, $VersionScript, (New-Object System.Text.UTF8Encoding($false))); $VersionInfo = ((& $PythonExe $tmpVerPy $ProjectRoot $ManifestPath "$GitCommitCount" "$OverrideCode") | Out-String).Trim(); Remove-Item -Force $tmpVerPy -ErrorAction SilentlyContinue
if ($LASTEXITCODE -ne 0) { throw "Failed to compute versionCode/versionName" }
$Parts = $VersionInfo -split '\|'
$VersionCode = $Parts[0]
$VersionName = $Parts[1]
$ApkFileName = "PhotoOrganizerAI-v$VersionName.apk"
Write-Host "Resolved versionCode=$VersionCode (git commits=$GitCommitCount), versionName=$VersionName, apk=$ApkFileName" -ForegroundColor Green

Write-Host "=== 1. Sync latest mobile HTML & multilingual user guide bundle into assets/ ===" -ForegroundColor Cyan
$SyncHtmlScript = @'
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
    "secretary_scripts": user_guide.SECRETARY_GUIDE_SCRIPTS,
}
bundle_text = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
pathlib.Path(sys.argv[4]).write_text(bundle_text, encoding="utf-8")
print("Wrote assets/user_guide_bundle.json:", len(bundle_text), "chars (", len(user_guide.SUPPORTED_GUIDE_LANGS), "langs )")
'@
Invoke-PythonInline -PythonPath $PythonExe -ScriptText $SyncHtmlScript -ScriptArgs @($ProjectRoot, (Join-Path $AssetsDir "index.html"), $VersionName, (Join-Path $AssetsDir "user_guide_bundle.json")) -TempDir $BuildDir -StepName "Sync assets/index.html & user_guide_bundle.json"

Write-Host "=== 1b. Ensure bundled rclone native library (compact arm64-v8a by default; set PHOTOAI_UNIVERSAL_APK=1 for both ABIs) ===" -ForegroundColor Cyan
$NativeLibsDir = Join-Path $ScriptDir "native-libs"
$BundleAbis = if ($env:PHOTOAI_UNIVERSAL_APK -eq "1") { "arm64-v8a,armeabi-v7a" } else { "arm64-v8a" }
$FetchRcloneScript = @'
import io, os, sys, urllib.request, zipfile
from pathlib import Path

base = Path(sys.argv[1])
wanted = {a.strip() for a in sys.argv[2].split(",") if a.strip()}
all_targets = [
    ("arm64-v8a", "https://downloads.rclone.org/rclone-current-linux-arm64.zip"),
    ("armeabi-v7a", "https://downloads.rclone.org/rclone-current-linux-arm-v7.zip"),
]
targets = [(abi, url) for abi, url in all_targets if abi in wanted]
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
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        member = next((i for i in zf.infolist() if not i.is_dir() and Path(i.filename).name == "rclone"), None)
        if member is None:
            raise RuntimeError(f"rclone binary not found in {url}")
        data = zf.read(member)
    if data[:4] != b"\x7fELF":
        raise RuntimeError(f"Invalid ELF binary for {abi}")
    out_path.write_bytes(data)
    print(f"Extracted {abi}/librclone.so ({len(data):,} bytes)")
'@
Invoke-PythonInline -PythonPath $PythonExe -ScriptText $FetchRcloneScript -ScriptArgs @($NativeLibsDir, $BundleAbis) -TempDir $BuildDir -StepName "Fetch bundled librclone.so"

Write-Host "=== 2. Compile Android resources with aapt2 ===" -ForegroundColor Cyan
$ResZip = Join-Path $BuildDir "compiled_res\res.zip"
$UnsignedApk = Join-Path $BuildDir "unsigned.apk"
$GenDir = Join-Path $BuildDir "gen"

Invoke-Native -FilePath $Aapt2Exe -Arguments @("compile", "--dir", (Join-Path $ScriptDir "res"), "-o", $ResZip) -StepName "aapt2 compile"

Invoke-Native -FilePath $Aapt2Exe -Arguments @(
    "link",
    "-o", $UnsignedApk,
    "-I", $AndroidJar,
    "--manifest", $ManifestPath,
    "--version-code", $VersionCode,
    "--version-name", $VersionName,
    "-A", $AssetsDir,
    "--java", $GenDir,
    "--auto-add-overlay",
    $ResZip
) -StepName "aapt2 link"

$OptimizedApk = Join-Path $BuildDir "unsigned_opt.apk"
try {
    Invoke-Native -FilePath $Aapt2Exe -Arguments @(
        "optimize",
        "--collapse-resource-names",
        "--shorten-resource-paths",
        "-o", $OptimizedApk,
        $UnsignedApk
    ) -StepName "aapt2 optimize"
    if (Test-Path $OptimizedApk) {
        Move-Item -Force $OptimizedApk $UnsignedApk
        Write-Host "aapt2 resource shrinking & path shortening applied." -ForegroundColor Green
    }
} catch {
    Write-Host "aapt2 optimize skipped (using standard linked resources)." -ForegroundColor Yellow
}

Write-Host "=== 3. Compile Java sources ===" -ForegroundColor Cyan
$ClassesDir = Join-Path $BuildDir "classes"
$SourcesFile = Join-Path $BuildDir "sources.txt"
$JavaFiles = @(
    Get-ChildItem -Path (Join-Path $ScriptDir "src") -Recurse -Filter "*.java"
    Get-ChildItem -Path $GenDir -Recurse -Filter "*.java"
) | ForEach-Object { '"' + ($_.FullName -replace '\\', '/') + '"' }

[System.IO.File]::WriteAllLines($SourcesFile, $JavaFiles, (New-Object System.Text.UTF8Encoding($false)))

Invoke-Native -FilePath $JavacExe -Arguments @(
    "-source", "11", "-target", "11",
    "-encoding", "UTF-8",
    "-cp", $AndroidJar,
    "-d", $ClassesDir,
    "@$SourcesFile"
) -StepName "javac"

Write-Host "=== 4. Shrink & Dex bytecode with R8 (fallback d8) ===" -ForegroundColor Cyan
$DexDir = Join-Path $BuildDir "dex"
$ClassesJar = Join-Path $BuildDir "classes.jar"
Invoke-PythonInline -PythonPath $PythonExe -ScriptText "import sys, zipfile`nfrom pathlib import Path`ncdir, out_jar = Path(sys.argv[1]), Path(sys.argv[2])`nwith zipfile.ZipFile(out_jar, 'w', zipfile.ZIP_STORED) as zf:`n    for p in sorted(cdir.rglob('*.class')):`n        zf.write(p, p.relative_to(cdir).as_posix())" -ScriptArgs @($ClassesDir, $ClassesJar) -TempDir $BuildDir -StepName "Bundle classes.jar"

$D8Jar = Join-Path $BuildToolsDir "lib\d8.jar"
$JavaExe = Join-Path $JdkBinDir "java.exe"
$ProguardConf = Join-Path $ScriptDir "proguard-rules.pro"
$R8Done = $false
if ((Test-Path $D8Jar) -and (Test-Path $JavaExe) -and (Test-Path $ProguardConf)) {
    try {
        Invoke-Native -FilePath $JavaExe -Arguments @(
            "-cp", $D8Jar,
            "com.android.tools.r8.R8",
            "--release",
            "--min-api", "23",
            "--lib", $AndroidJar,
            "--pg-conf", $ProguardConf,
            "--output", $DexDir,
            $ClassesJar
        ) -StepName "R8 shrink & dex"
        $R8Done = Test-Path (Join-Path $DexDir "classes.dex")
        if ($R8Done) { Write-Host "R8 bytecode shrinking & optimization succeeded!" -ForegroundColor Green }
    } catch {
        Write-Host "R8 failed ($($_.Exception.Message)); falling back to d8 --release..." -ForegroundColor Yellow
    }
}
if (-not $R8Done) {
    $D8Args = @("--release", "--min-api", "23", "--lib", $AndroidJar, "--output", $DexDir, $ClassesJar)
    Invoke-Native -FilePath $D8Bat -Arguments $D8Args -StepName "d8"
}

Write-Host "=== 5. Package classes.dex & native libs (librclone.so) into APK with 4-byte alignment ===" -ForegroundColor Cyan
$UnalignedApk = Join-Path $BuildDir "unaligned.apk"
$AlignedApk = Join-Path $BuildDir "aligned.apk"
$PackageDexScript = @'
import shutil, sys, zipfile
from pathlib import Path

src_apk, dex_path, out_apk, native_dir = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
abis = [a.strip() for a in sys.argv[5].split(",") if a.strip()]
with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(out_apk, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
    for info in zin.infolist():
        zout.writestr(info, zin.read(info.filename))
    with open(dex_path, "rb") as df:
        dex_data = df.read()
    zi = zipfile.ZipInfo("classes.dex")
    zi.compress_type = zipfile.ZIP_DEFLATED
    zout.writestr(zi, dex_data)
    packaged = []
    for abi in abis:
        so_path = native_dir / abi / "librclone.so"
        if not so_path.is_file() or so_path.stat().st_size <= 0:
            raise RuntimeError(f"Missing required native library: {so_path}")
        arc = f"lib/{abi}/librclone.so"
        zi_lib = zipfile.ZipInfo(arc)
        zi_lib.compress_type = zipfile.ZIP_DEFLATED
        zi_lib.external_attr = 0o755 << 16
        with open(so_path, "rb") as src_f, zout.open(zi_lib, "w") as dst_f:
            shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)
        packaged.append(arc)
print("Packaged unaligned.apk with classes.dex +", ", ".join(packaged))
'@
Invoke-PythonInline -PythonPath $PythonExe -ScriptText $PackageDexScript -ScriptArgs @($UnsignedApk, (Join-Path $DexDir "classes.dex"), $UnalignedApk, $NativeLibsDir, $BundleAbis) -TempDir $BuildDir -StepName "Package classes.dex & librclone.so"
Invoke-Native -FilePath $ZipalignExe -Arguments @("-f", "-p", "4", $UnalignedApk, $AlignedApk) -StepName "zipalign"

Write-Host "=== 6. Ensure shared keystore (create ONLY if missing) & sign APK ===" -ForegroundColor Cyan
if (-not (Test-Path $KeystorePath)) {
    Write-Host "Keystore not found. Generating shared keystore at: $KeystorePath" -ForegroundColor Yellow
    Invoke-Native -FilePath $KeytoolExe -Arguments @(
        "-genkeypair", "-v",
        "-storetype", "PKCS12",
        "-keystore", $KeystorePath,
        "-storepass", $StorePass,
        "-keypass", $KeyPass,
        "-alias", $KeyAlias,
        "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
        "-dname", $KeyDname
    ) -StepName "keytool -genkeypair"
} else {
    Write-Host "Using existing shared keystore: $KeystorePath (not regenerating)" -ForegroundColor Green
}

$OutApk = Join-Path $DistDir $ApkFileName
$CompatApk = Join-Path $DistDir "PhotoOrganizerAI.apk"
Invoke-Native -FilePath $ApksignerBat -Arguments @(
    "sign",
    "--ks", $KeystorePath,
    "--ks-key-alias", $KeyAlias,
    "--ks-pass", "pass:$StorePass",
    "--key-pass", "pass:$KeyPass",
    "--min-sdk-version", "23",
    "--v1-signing-enabled", "true",
    "--v2-signing-enabled", "true",
    "--v3-signing-enabled", "true",
    "--out", $OutApk,
    $AlignedApk
) -StepName "apksigner sign"

Write-Host "=== 7. Verify signed APK ===" -ForegroundColor Cyan
Invoke-Native -FilePath $ApksignerBat -Arguments @("verify", "--verbose", "--print-certs", $OutApk) -StepName "apksigner verify"
Copy-Item -Force $OutApk $CompatApk

Write-Host "=== 8. Generate update.json manifest with SHA-256 ===" -ForegroundColor Cyan
$UpdateJsonScript = @'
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
'@
Invoke-PythonInline -PythonPath $PythonExe -ScriptText $UpdateJsonScript -ScriptArgs @($ManifestPath, $OutApk, (Join-Path $ProjectRoot "update.json"), $ApkFileName) -TempDir $BuildDir -StepName "Generate update.json"

Write-Host "Build completed successfully!" -ForegroundColor Green
Get-Item $OutApk, $CompatApk, (Join-Path $ProjectRoot "update.json"), $KeystorePath | Format-Table Name, Length, LastWriteTime
