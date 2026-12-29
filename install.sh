#!/usr/bin/env bash
# PhotoOrganizerAI — Universal Auto-Detect Installer for Linux & macOS
# Automatically detects OS (uname -s) and CPU architecture (uname -m),
# downloads the matching GitHub Release from kaew957/PhotoOrganizerAI,
# and installs while preserving existing _app_profile/ and cache.db.
set -euo pipefail

REPO="kaew957/PhotoOrganizerAI"
API_URL="https://api.github.com/repos/${REPO}/releases/latest"
INSTALL_DIR="${PHOTOAI_INSTALL_DIR:-$HOME/PhotoOrganizerAI}"
VERSION_TAG="${PHOTOAI_VERSION:-latest}"

echo "=== PhotoOrganizerAI Universal Installer (Linux / macOS) ==="

RAW_OS="$(uname -s)"
RAW_ARCH="$(uname -m)"

case "$RAW_OS" in
  Linux*)
    OS_KEY="linux"
    ;;
  Darwin*)
    OS_KEY="macos"
    ;;
  *)
    echo "ERROR: Unsupported OS '$RAW_OS'. For Windows, please use install.ps1." >&2
    exit 1
    ;;
esac

case "$RAW_ARCH" in
  x86_64|amd64)
    ARCH_KEY="x64"
    ;;
  arm64|aarch64)
    ARCH_KEY="arm64"
    ;;
  i386|i686)
    ARCH_KEY="x86"
    ;;
  *)
    echo "WARN: Unknown architecture '$RAW_ARCH', defaulting to x64."
    ARCH_KEY="x64"
    ;;
esac

PLATFORM_KEY="${OS_KEY}-${ARCH_KEY}"
echo "Detected OS/CPU : ${RAW_OS} / ${RAW_ARCH} -> ${PLATFORM_KEY}"
echo "Install target  : ${INSTALL_DIR}"

if [[ "$VERSION_TAG" != "latest" ]]; then
  API_URL="https://api.github.com/repos/${REPO}/releases/tags/${VERSION_TAG}"
fi

# Fetch release JSON via curl or wget
if command -v curl >/dev/null 2>&1; then
  RELEASE_JSON="$(curl -fsSL -H "Accept: application/vnd.github+json" "$API_URL")"
elif command -v wget >/dev/null 2>&1; then
  RELEASE_JSON="$(wget -qO- --header="Accept: application/vnd.github+json" "$API_URL")"
else
  echo "ERROR: Neither curl nor wget is installed." >&2
  exit 1
fi

# Resolve exact matching asset URL using python3 (available on macOS/Linux)
RESOLVED_INFO="$(printf '%s' "$RELEASE_JSON" | python3 -c '
import json, sys

plat_key, os_key, arch_key = sys.argv[1], sys.argv[2], sys.argv[3]
data = json.loads(sys.stdin.read())
tag = str(data.get("tag_name") or "").strip()
assets = data.get("assets") or []

def match_asset():
    if os_key == "linux":
        exts = (".tar.gz", ".tgz", ".appimage", ".deb", ".zip")
        for a in assets:
            n = str(a.get("name") or "").lower()
            if "linux" in n and arch_key in n and n.endswith(exts):
                return a
        for a in assets:
            n = str(a.get("name") or "").lower()
            if "linux" in n and n.endswith(exts):
                return a
    elif os_key == "macos":
        exts = (".dmg", ".pkg", ".zip")
        for a in assets:
            n = str(a.get("name") or "").lower()
            if ("mac" in n or "darwin" in n) and arch_key in n and n.endswith(exts):
                return a
        for a in assets:
            n = str(a.get("name") or "").lower()
            if ("mac" in n or "darwin" in n) and n.endswith(exts):
                return a
    return None

chosen = match_asset()
if chosen:
    name = chosen.get("name", "")
    url = chosen.get("browser_download_url", "")
    print(f"{tag}|{name}|{url}")
else:
    # Safe fallback to GitHub source tarball (never .apk or .exe)
    tar_url = data.get("tarball_url") or f"https://github.com/kaew957/PhotoOrganizerAI/archive/refs/tags/{tag}.tar.gz"
    print(f"{tag}|PhotoOrganizerAI-{tag}-source.tar.gz|{tar_url}")
' "$PLATFORM_KEY" "$OS_KEY" "$ARCH_KEY")"

IFS='|' read -r TAG_NAME ASSET_NAME DOWNLOAD_URL <<< "$RESOLVED_INFO"
echo "Release tag     : ${TAG_NAME}"
echo "Selected asset  : ${ASSET_NAME}"
echo "Download URL    : ${DOWNLOAD_URL}"

ALLOW_UNVERIFIED="${PHOTOAI_ALLOW_UNVERIFIED:-0}"
EXPECTED_SHA256="${PHOTOAI_EXPECTED_SHA256:-}"
if [[ -z "$EXPECTED_SHA256" ]]; then
  MANIFEST_URL="https://raw.githubusercontent.com/${REPO}/${TAG_NAME}/update.json"
  MANIFEST_JSON=""
  if command -v curl >/dev/null 2>&1; then
    MANIFEST_JSON="$(curl -fsSL "$MANIFEST_URL" 2>/dev/null || true)"
  elif command -v wget >/dev/null 2>&1; then
    MANIFEST_JSON="$(wget -qO- "$MANIFEST_URL" 2>/dev/null || true)"
  fi
  EXPECTED_SHA256="$(python3 -c '
import json, re, sys
rel_raw, man_raw, plat_key, os_key, asset_name = sys.argv[1:]
sha = ""
try:
    rel = json.loads(rel_raw)
    for a in rel.get("assets") or []:
        if a.get("name") == asset_name and a.get("digest"):
            m = re.match(r"^sha256:([0-9a-f]{64})$", str(a["digest"]).strip().lower())
            if m:
                sha = m.group(1)
                break
except Exception:
    pass
if not sha and man_raw:
    try:
        man = json.loads(man_raw)
        plat = (man.get("platforms") or {}).get(plat_key) or {}
        cand = plat.get("sha256")
        if not cand and os_key == "linux":
            cand = man.get("linuxSha256")
        if cand is not None:
            sha = str(cand).strip().lower()
    except Exception:
        pass
print(sha if re.fullmatch(r"[0-9a-f]{64}", sha or "") else "")
' "$RELEASE_JSON" "$MANIFEST_JSON" "$PLATFORM_KEY" "$OS_KEY" "$ASSET_NAME")"
fi

if [[ "$ALLOW_UNVERIFIED" != "1" ]]; then
  if [[ -z "$EXPECTED_SHA256" || "$EXPECTED_SHA256" == "null" || ! "$EXPECTED_SHA256" =~ ^[0-9a-f]{64}$ ]]; then
    echo "ERROR: Release security check failed — missing or null SHA-256 digest for ${PLATFORM_KEY} in ${TAG_NAME}." >&2
    exit 1
  fi
fi

TMP_DIR="$(mktemp -d)"
ROLLBACK_DIR=""
cleanup_install() {
  if [[ -n "$ROLLBACK_DIR" && -d "$ROLLBACK_DIR" && ! -d "$INSTALL_DIR" ]]; then
    mv "$ROLLBACK_DIR" "$INSTALL_DIR" || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup_install EXIT
PKG_PATH="${TMP_DIR}/${ASSET_NAME}"

echo "Downloading ${ASSET_NAME}..."
if command -v curl >/dev/null 2>&1; then
  curl -fL --progress-bar "$DOWNLOAD_URL" -o "$PKG_PATH"
else
  wget -O "$PKG_PATH" "$DOWNLOAD_URL"
fi

# Enforce SHA-256 verification before extracting or touching INSTALL_DIR
ACTUAL_SHA256="$(python3 -c '
import hashlib, sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for chunk in iter(lambda: f.read(262144), b""):
        h.update(chunk)
print(h.hexdigest().lower())
' "$PKG_PATH")"
if [[ "$ALLOW_UNVERIFIED" != "1" ]]; then
  if [[ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]]; then
    echo "ERROR: SHA-256 verification failed for ${ASSET_NAME}! Expected ${EXPECTED_SHA256}, got ${ACTUAL_SHA256}" >&2
    exit 1
  fi
  echo "SHA-256 verified: ${ACTUAL_SHA256}"
fi

# Stage into clean directory first, preserving _app_profile and cache.db
STAGE_DIR="${TMP_DIR}/stage"
mkdir -p "$STAGE_DIR"

echo "Staging to ${STAGE_DIR}..."
LOWER_NAME="$(echo "$ASSET_NAME" | tr '[:upper:]' '[:lower:]')"
if [[ "$LOWER_NAME" == *.tar.gz || "$LOWER_NAME" == *.tgz ]]; then
  EXTRACT_DIR="${TMP_DIR}/extract"
  mkdir -p "$EXTRACT_DIR"
  tar -xzf "$PKG_PATH" -C "$EXTRACT_DIR"
  TOP_COUNT="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ')"
  TOP_ENTRY="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | head -n 1)"
  if [[ "$TOP_COUNT" == "1" && -d "$TOP_ENTRY" ]]; then
    cp -a "$TOP_ENTRY/." "$STAGE_DIR/"
  else
    cp -a "$EXTRACT_DIR/." "$STAGE_DIR/"
  fi
elif [[ "$LOWER_NAME" == *.zip ]]; then
  EXTRACT_DIR="${TMP_DIR}/extract"
  mkdir -p "$EXTRACT_DIR"
  unzip -qo "$PKG_PATH" -d "$EXTRACT_DIR"
  if [[ "$OS_KEY" == "macos" && -d "$EXTRACT_DIR/PhotoOrganizerAI.app" ]]; then
    cp -a "$EXTRACT_DIR/PhotoOrganizerAI.app" "${STAGE_DIR}/PhotoOrganizerAI.app"
    echo "macOS App staged at: ${STAGE_DIR}/PhotoOrganizerAI.app"
  else
    TOP_COUNT="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ')"
    TOP_ENTRY="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | head -n 1)"
    if [[ "$TOP_COUNT" == "1" && -d "$TOP_ENTRY" ]]; then
      cp -a "$TOP_ENTRY/." "$STAGE_DIR/"
    else
      cp -a "$EXTRACT_DIR/." "$STAGE_DIR/"
    fi
  fi
elif [[ "$LOWER_NAME" == *.dmg ]]; then
  cp -f "$PKG_PATH" "${STAGE_DIR}/${ASSET_NAME}"
fi

# Preserve existing _app_profile and cache.db inside STAGE_DIR before atomic swap
if [[ -d "${INSTALL_DIR}/_app_profile" ]]; then
  rm -rf "${STAGE_DIR}/_app_profile"
  cp -a "${INSTALL_DIR}/_app_profile" "${STAGE_DIR}/_app_profile"
fi
for dbfile in cache.db cache.db-wal cache.db-shm; do
  if [[ -f "${INSTALL_DIR}/${dbfile}" ]]; then
    cp -a "${INSTALL_DIR}/${dbfile}" "${STAGE_DIR}/${dbfile}"
  fi
done

mkdir -p "$(dirname "$INSTALL_DIR")"
if [[ -d "$INSTALL_DIR" ]]; then
  ROLLBACK_DIR="${INSTALL_DIR}.rollback.$$"
  rm -rf "$ROLLBACK_DIR"
  mv "$INSTALL_DIR" "$ROLLBACK_DIR"
fi
if ! mv "$STAGE_DIR" "$INSTALL_DIR"; then
  echo "ERROR: Atomic install failed; rolling back ${INSTALL_DIR}..." >&2
  if [[ -n "$ROLLBACK_DIR" && -d "$ROLLBACK_DIR" ]]; then
    rm -rf "$INSTALL_DIR" || true
    mv "$ROLLBACK_DIR" "$INSTALL_DIR" || true
  fi
  exit 1
fi
if [[ -n "$ROLLBACK_DIR" && -d "$ROLLBACK_DIR" ]]; then
  rm -rf "$ROLLBACK_DIR"
  ROLLBACK_DIR=""
fi

if [[ "$LOWER_NAME" == *.dmg && -f "${INSTALL_DIR}/${ASSET_NAME}" ]]; then
  echo "Downloaded macOS DMG to ${INSTALL_DIR}/${ASSET_NAME}. Opening..."
  open "${INSTALL_DIR}/${ASSET_NAME}" || true
fi

# Ensure launcher scripts are executable
for script in start_linux.sh Start_PhotoOrganizerAI_Mac.command PhotoOrganizerAI; do
  if [[ -f "${INSTALL_DIR}/${script}" ]]; then
    chmod +x "${INSTALL_DIR}/${script}" || true
  fi
done

echo ""
echo "✅ PhotoOrganizerAI ${TAG_NAME} (${PLATFORM_KEY}) installed successfully!"
echo "   Location : ${INSTALL_DIR}"
if [[ "$OS_KEY" == "linux" ]]; then
  echo "   Run Desktop  : cd \"${INSTALL_DIR}\" && ./start_linux.sh"
  echo "   Run Headless : cd \"${INSTALL_DIR}\" && ./start_linux.sh --headless"
else
  if [[ -d "${INSTALL_DIR}/PhotoOrganizerAI.app" ]]; then
    echo "   Open App     : open \"${INSTALL_DIR}/PhotoOrganizerAI.app\""
  else
    echo "   Run App      : cd \"${INSTALL_DIR}\" && ./Start_PhotoOrganizerAI_Mac.command"
  fi
fi
