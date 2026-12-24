# Deprecated wrapper: delegates to the unified android-app/build.ps1 script.
$ErrorActionPreference = "Stop"
$target = Join-Path $PSScriptRoot "build.ps1"
& $target @args
exit $LASTEXITCODE
