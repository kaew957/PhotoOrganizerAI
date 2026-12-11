#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "Signing PhotoAI_Delete.shortcut for anyone on iOS/iPadOS 15+..."
shortcuts sign --mode anyone --input PhotoAI_Delete.shortcut --output PhotoAI_Delete_signed.shortcut
echo "Done! Signed file: $(pwd)/PhotoAI_Delete_signed.shortcut"
echo "Tip: Open PhotoAI_Delete_signed.shortcut in macOS Shortcuts -> Share -> Copy iCloud Link to get a 1-tap install URL for all iPhones/iPads."
