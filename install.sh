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

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
PKG_PATH="${TMP_DIR}/${ASSET_NAME}"

echo "Downloading ${ASSET_NAME}..."
if command -v curl >/dev/null 2>&1; then
  curl -fL --progress-bar "$DOWNLOAD_URL" -o "$PKG_PATH"
else
  wget -O "$PKG_PATH" "$DOWNLOAD_URL"
fi

# Preserve existing _app_profile and cache.db if upgrading in-place
BACKUP_DIR="${TMP_DIR}/preserve"
mkdir -p "$BACKUP_DIR" "$INSTALL_DIR"
if [[ -d "${INSTALL_DIR}/_app_profile" ]]; then
  cp -a "${INSTALL_DIR}/_app_profile" "${BACKUP_DIR}/_app_profile"
fi
for dbfile in cache.db cache.db-wal cache.db-shm; do
  if [[ -f "${INSTALL_DIR}/${dbfile}" ]]; then
    cp -a "${INSTALL_DIR}/${dbfile}" "${BACKUP_DIR}/${dbfile}"
  fi
done

echo "Installing to ${INSTALL_DIR}..."
LOWER_NAME="$(echo "$ASSET_NAME" | tr '[:upper:]' '[:lower:]')"
if [[ "$LOWER_NAME" == *.tar.gz || "$LOWER_NAME" == *.tgz ]]; then
  EXTRACT_DIR="${TMP_DIR}/extract"
  mkdir -p "$EXTRACT_DIR"
  tar -xzf "$PKG_PATH" -C "$EXTRACT_DIR"
  # Flatten single top-level directory if present
  TOP_COUNT="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ')"
  TOP_ENTRY="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | head -n 1)"
  if [[ "$TOP_COUNT" == "1" && -d "$TOP_ENTRY" ]]; then
    cp -a "$TOP_ENTRY/." "$INSTALL_DIR/"
  else
    cp -a "$EXTRACT_DIR/." "$INSTALL_DIR/"
  fi
elif [[ "$LOWER_NAME" == *.zip ]]; then
  EXTRACT_DIR="${TMP_DIR}/extract"
  mkdir -p "$EXTRACT_DIR"
  unzip -qo "$PKG_PATH" -d "$EXTRACT_DIR"
  if [[ "$OS_KEY" == "macos" && -d "$EXTRACT_DIR/PhotoOrganizerAI.app" ]]; then
    rm -rf "${INSTALL_DIR}/PhotoOrganizerAI.app"
    cp -a "$EXTRACT_DIR/PhotoOrganizerAI.app" "${INSTALL_DIR}/PhotoOrganizerAI.app"
    echo "macOS App installed at: ${INSTALL_DIR}/PhotoOrganizerAI.app"
  else
    TOP_COUNT="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ')"
    TOP_ENTRY="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 | head -n 1)"
    if [[ "$TOP_COUNT" == "1" && -d "$TOP_ENTRY" ]]; then
      cp -a "$TOP_ENTRY/." "$INSTALL_DIR/"
    else
      cp -a "$EXTRACT_DIR/." "$INSTALL_DIR/"
    fi
  fi
elif [[ "$LOWER_NAME" == *.dmg ]]; then
  cp -f "$PKG_PATH" "${INSTALL_DIR}/${ASSET_NAME}"
  echo "Downloaded macOS DMG to ${INSTALL_DIR}/${ASSET_NAME}. Opening..."
  open "${INSTALL_DIR}/${ASSET_NAME}" || true
fi

# Restore preserved user profile & cache.db
if [[ -d "${BACKUP_DIR}/_app_profile" ]]; then
  rm -rf "${INSTALL_DIR}/_app_profile"
  cp -a "${BACKUP_DIR}/_app_profile" "${INSTALL_DIR}/_app_profile"
fi
for dbfile in cache.db cache.db-wal cache.db-shm; do
  if [[ -f "${BACKUP_DIR}/${dbfile}" ]]; then
    cp -a "${BACKUP_DIR}/${dbfile}" "${INSTALL_DIR}/${dbfile}"
  fi
done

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
