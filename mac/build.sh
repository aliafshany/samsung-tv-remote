#!/bin/zsh
# Builds "TV Remote.app" into mac/build. With --install it also copies it to /Applications and opens it.
set -e
cd "${0:A:h}"
app="build/TV Remote.app"
rm -rf build
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" build/icon.iconset
swiftc -O main.swift -o "$app/Contents/MacOS/TV Remote"
swiftc icon.swift -o build/icon && build/icon build/icon.iconset
iconutil -c icns build/icon.iconset -o "$app/Contents/Resources/icon.icns"
cp ../server.py ../media.py ../index.html ../channels.json ../vazirmatn.woff2 ../vazirmatn-OFL.txt "$app/Contents/Resources/"
python3 -m venv build/venv
build/venv/bin/pip -q install --disable-pip-version-check --target "$app/Contents/Resources/lib" -r ../requirements.txt
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>TV Remote</string>
<key>CFBundleExecutable</key><string>TV Remote</string>
<key>CFBundleIdentifier</key><string>io.github.aliafshany.samsung-tv-remote</string>
<key>CFBundleIconFile</key><string>icon</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>LSUIElement</key><true/>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
<key>NSLocalNetworkUsageDescription</key><string>TV Remote finds and controls your TV on this network.</string>
<key>NSDownloadsFolderUsageDescription</key><string>To play the videos you choose on the TV.</string>
<key>NSDesktopFolderUsageDescription</key><string>To play the videos you choose on the TV.</string>
<key>NSDocumentsFolderUsageDescription</key><string>To play the videos you choose on the TV.</string>
<key>NSRemovableVolumesUsageDescription</key><string>To play the videos you choose on the TV.</string>
</dict></plist>
PLIST
codesign --force --deep -s - "$app"
echo "Built: $PWD/$app"
if [[ "$1" == "--install" ]]; then
  osascript -e 'tell application id "io.github.aliafshany.samsung-tv-remote" to quit' 2>/dev/null || true
  sleep 1
  ditto "$app" "/Applications/TV Remote.app"
  open "/Applications/TV Remote.app"
fi
