#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PKG_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"

CLT_FW="/Library/Developer/CommandLineTools/Library/Developer/Frameworks"
CLT_LIB="/Library/Developer/CommandLineTools/Library/Developer/usr/lib"

if [[ -d "$CLT_FW/Testing.framework" ]]; then
    exec swift test \
        --package-path "$PKG_DIR" \
        --disable-xctest \
        --enable-swift-testing \
        -Xswiftc -F -Xswiftc "$CLT_FW" \
        -Xlinker -F -Xlinker "$CLT_FW" \
        -Xlinker -rpath -Xlinker "$CLT_FW" \
        -Xlinker -rpath -Xlinker "$CLT_LIB"
else
    exec swift test --package-path "$PKG_DIR"
fi
