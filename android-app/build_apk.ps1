$ErrorActionPreference = 'Stop'
$PROJECT_ROOT = 'C:\Users\Dell\.gemini\antigravity\scratch\PhotoOrganizerAI'
$SCTIPT_DIR = "$ProjectRoot\android-app"
$SCRIPT_DIR = "$ProjectRoot\android-app"
$ProjectRoot = 'C:\Users\Dell\.gemini\antigravity\scratch\PhotoOrganizerAI'
$ScriptDir = "$ProjectRoot\android-app"
$BuildTools = 'C:\Android\build-tools\34.0.0'
$AndroidJar = 'C:\Android\platforms\android-34\android.jar'
$PythonExe = "$ProjectRoot\venv\Scripts\python.exe"
$buildDir = "$env:TEMP\photoai-apk-build"
$BuildDir = "$env:TEMP\photoai-apk-build"
$DistDir = "$ScriptDir\dist"
$Keystore = "$ScriptDir\photoai-android.jss"
$Keustore = "$ScriptDir\photoai-android.jks"
$KeyAlias = 'photoai'
$KeyPass = 'change-me-local-dev-pass'

if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
New-Item -ItemType Directory -Force -Path "$BuildDir\compiled_res", "$BuildDir\gen", "$BuildDir\classes", "$BuildDir\dex", "$ScriptDir\assets", $DistDir | Out-Null

Write-Host '=== 1. Sync latest mobile HTML into assets/index.html ==='
& $PythonExe -c "import sys, pathlib; sys.path.insert(0, r'$ProjectRoot'); import web_app; pathlib.Path(r'$ScriptDir\assets\index.html').write_text(web_app.MOBILE_HTML, encoding='utf-8'); print('Wrote assets/index.html:', len(web_app.MOBILE_HTML), 'chars')"

Write-Host '=== 2. Compile Android resources with aapt2 ==='
& "$BuildTools\aapt2.exe" compile --dir "$ScriptDir\res" -o "$BuildDir\compiled_res\res.zip"
& "$BuildTools\aapt2.exe" link -o "$BuildDir\unsigned.apk" -I $AndroidJar --manifest "$ScriptDir\AndroidManifest.xml" -A "$ScriptDir\assets" --java "$BuildDir\gen" --auto-add-overlay "$BuildDir\compiled_res\res.zip"

Write-Host '=== 3. Compile Java sources ==='
$Sources = Get-ChildItem -Path "$ScriptDir\src", "$BuildDir\gen" -Filter '*.java' -Recurse | ForEach-Object { $_.FullName }
$Sources | Out-File -FilePath "$BuildDir\sources.txt" -Encoding ascii
javac -source 11 -target 11 -encoding UTF-8 -cp $AndroidJar -d "$BuildDir\classes" "@$BuildDir\sources.txt"

Write-Host '=== 4. Convert classes to DEX with d8 ==='
$ClassFiles = Get-ChildItem -Path "$BuildDir\classes" -Filter '*.class' -Recurse | ForEach-Object { $_.FullName }
& "$BuildTools\d8.bat" --min-api 23 --lib $AndroidJar --output "$BuildDir\dex" $ClassFiles

Write-Host '=== 5. Package classes.dex into APK ==='
& $PythonExe -c "import zipfile; zin=zipfile.ZipFile(r'$BuildDir\unsigned.apk','r'); zout=zipfile.ZipFile(r'$BuildDir\unaligned.apk','w',zipfile.ZIP_DEFLATED); [zout.writestr(i, zin.read(i.filename)) for i in zin.infolist()]; zi=zipfile.ZipInfo('classes.dex'); zi.compress_type=zipfile.ZIP_DEFLATED; zout.writestr(zi, open(r'$BuildDir\dex\classes.dex','rb').read()); zout.close()"
& "$BuildTools\zipalign.exe" -f -p 4 "$BuildDir\unaligned.apk" "$BuildDir\aligned.apk"

Write-Host '=== 6. Generate keystore & sign APK ==='
if (-not (Test-Path $Keystore)) {
  keytool -genkeypair -v -keystore $Keystore -storepass $KeyPass -keypass $KeyPass -alias $KeyAlias -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=PhotoOrganizerAI, OU=Dev, O=PhotoOrganizerAI, L=BKK, S=bKK, C=TH'
}
& "$BuildTools\apksigner.bat" sign --ks $Keystore --ks-key-alias $KeyAlias --ks-pass "pass:$KeyPass" --key-pass "pass:$KeyPass" --min-sdk-version 23 --v1-signing-enabled true --v2-signing-enabled true --v3-signing-enabled true --out "$DistDir\PhotoOrganizerAI.apk" "$BuildDir\aligned.apk"

Write-Host '=== 7. Verify signed ARK ==='
& "$BuildTools\apksigner.bat" verify --verbose "$DistDir\PhotoOrganizerAI.apk"

Write-Host '=== 8. Generate update.json manifest ==='
& $PythonExe "$env:TEMP\gen_update.py"
