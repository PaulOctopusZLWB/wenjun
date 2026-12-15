#!/usr/bin/env bash
# Builds, SDK-stamps (for macOS 26 Liquid Glass), signs, and optionally installs /Applications/闻君.app.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PKG_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"

APP_NAME="闻君"
EXECUTABLE="ZhiJiStatus"
BUNDLE_ID="com.personal-context-node.zhiji-status"
PLIST_TEMPLATE="$PKG_DIR/Resources/Info.plist"
OUTPUT_DIR="$PKG_DIR/dist"
VERSION="1.0.0"
BUILD_NUMBER="1"
INSTALL=0
LAUNCH=1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version) VERSION="$2"; shift 2 ;;
        --build) BUILD_NUMBER="$2"; shift 2 ;;
        --output) OUTPUT_DIR="$2"; shift 2 ;;
        --install) INSTALL=1; shift ;;
        --no-launch) LAUNCH=0; shift ;;
        -h|--help)
            echo "Usage: $(basename "$0") [--install] [--no-launch] [--version X.Y.Z] [--output DIR]"
            exit 0
            ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

for tool in swift vtool xcrun codesign plutil iconutil ditto xattr; do
    command -v "$tool" >/dev/null 2>&1 || { echo "Missing required tool: $tool" >&2; exit 1; }
done

mkdir -p "$OUTPUT_DIR"
OUTPUT_DIR="$(cd -- "$OUTPUT_DIR" && pwd -P)"
APP_DIR="$OUTPUT_DIR/$APP_NAME.app"

echo "==> Building $EXECUTABLE (release, arm64)"
swift build -c release --arch arm64 --package-path "$PKG_DIR"
BIN_DIR="$(swift build -c release --arch arm64 --package-path "$PKG_DIR" --show-bin-path)"
BINARY="$BIN_DIR/$EXECUTABLE"
[[ -f "$BINARY" ]] || { echo "Built binary not found at $BINARY" >&2; exit 1; }

WORK_TMP="$(mktemp -d)"
trap 'rm -rf "$WORK_TMP"' EXIT

echo "==> Stamping macOS SDK version for native Liquid Glass appearance"
EXPECTED_SDK="$(xcrun --sdk macosx --show-sdk-version)"
MINOS="$(vtool -arch arm64 -show-build "$BINARY" | awk '$1 == "minos" { print $2; exit }')"
STAMPED_BIN="$WORK_TMP/$EXECUTABLE"
vtool -set-build-version macos "$MINOS" "$EXPECTED_SDK" -replace -output "$STAMPED_BIN" "$BINARY"
vtool -arch arm64 -show-build "$STAMPED_BIN" | awk '$1 == "minos" || $1 == "sdk" { printf "    %s %s\n", $1, $2 }'

echo "==> Generating app icon"
ICONSET_DIR="$WORK_TMP/ZhiJiStatus.iconset"
ICNS_PATH="$WORK_TMP/ZhiJiStatus.icns"
swift "$SCRIPT_DIR/generate-icon.swift" "$ICONSET_DIR"
iconutil -c icns "$ICONSET_DIR" -o "$ICNS_PATH"

echo "==> Assembling $APP_DIR"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
cp "$STAMPED_BIN" "$APP_DIR/Contents/MacOS/$EXECUTABLE"
chmod 755 "$APP_DIR/Contents/MacOS/$EXECUTABLE"
sed -e "s/__VERSION__/$VERSION/g" -e "s/__BUILD__/$BUILD_NUMBER/g" \
    "$PLIST_TEMPLATE" > "$APP_DIR/Contents/Info.plist"
plutil -lint -s "$APP_DIR/Contents/Info.plist"
printf 'APPL????' > "$APP_DIR/Contents/PkgInfo"
cp "$ICNS_PATH" "$APP_DIR/Contents/Resources/ZhiJiStatus.icns"

echo "==> Signing (ad hoc)"
xattr -cr "$APP_DIR" 2>/dev/null || true
codesign --force --options runtime --timestamp=none --sign - "$APP_DIR"
codesign --verify --deep --strict --verbose=2 "$APP_DIR"

if [[ "$INSTALL" -eq 1 ]]; then
    DEST_DIR="/Applications"
    if [[ ! -w "$DEST_DIR" ]]; then
        DEST_DIR="$HOME/Applications"
        mkdir -p "$DEST_DIR"
    fi
    TARGET_APP="$DEST_DIR/$APP_NAME.app"
    echo "==> Installing to $TARGET_APP"
    if pgrep -x "$EXECUTABLE" >/dev/null 2>&1; then
        osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
        for _ in $(seq 1 20); do
            pgrep -x "$EXECUTABLE" >/dev/null 2>&1 || break
            sleep 0.2
        done
        pkill -x "$EXECUTABLE" >/dev/null 2>&1 || true
    fi
    rm -rf "$TARGET_APP"
    ditto "$APP_DIR" "$TARGET_APP"
    xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true
    codesign --verify --deep --strict "$TARGET_APP"
    if [[ "$LAUNCH" -eq 1 ]]; then
        echo "==> Launching $TARGET_APP"
        open "$TARGET_APP"
    fi
fi

echo "==> Done: $APP_DIR"
