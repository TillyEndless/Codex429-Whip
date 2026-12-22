#!/bin/zsh
set -euo pipefail
TASK_ROOT=${0:A:h:h}
TASK_APP="$TASK_ROOT/app/Codex 429 Resume.app"
mkdir -p "$TASK_APP/Contents/MacOS" "$TASK_APP/Contents/Resources"
TASK_BUILD=$(mktemp -d)
trap 'rm -rf "$TASK_BUILD"' EXIT
for TASK_ARCH in arm64 x86_64; do
  /usr/bin/swiftc -O -target "$TASK_ARCH-apple-macos12.0" \
    "$TASK_ROOT/native/Policy.swift" "$TASK_ROOT/native/main.swift" \
    -framework AppKit -framework ApplicationServices -o "$TASK_BUILD/$TASK_ARCH"
done
/usr/bin/lipo -create "$TASK_BUILD/arm64" "$TASK_BUILD/x86_64" -output "$TASK_APP/Contents/MacOS/Codex429Resume"
cat > "$TASK_APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.codex429resume.helper</string>
<key>CFBundleName</key><string>Codex 429 Resume</string>
<key>CFBundleDisplayName</key><string>Codex 429 Resume</string>
<key>CFBundleExecutable</key><string>Codex429Resume</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.1.1</string>
<key>CFBundleVersion</key><string>2</string>
<key>LSMinimumSystemVersion</key><string>12.0</string>
<key>LSUIElement</key><true/>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
/usr/bin/codesign --force --sign - --identifier local.codex429resume.helper "$TASK_APP"
/usr/bin/codesign --verify --deep --strict "$TASK_APP"
/usr/bin/lipo -archs "$TASK_APP/Contents/MacOS/Codex429Resume"
print "Built: $TASK_APP"
