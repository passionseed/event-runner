#!/bin/zsh
# Build Event Runner.app into ~/Applications (signed with the Apple Development identity so
# Accessibility and Screen Recording grants survive rebuilds).
set -e
cd "${0:A:h}"
APP="$HOME/Applications/Event Runner.app"
mkdir -p build "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -swift-version 5 -target arm64-apple-macos14.0 app/main.swift app/Camera.swift -o build/EventRunner \
  -framework Cocoa -framework WebKit -framework ScreenCaptureKit -framework IOKit -framework AVFoundation -framework CoreImage
cp build/EventRunner "$APP/Contents/MacOS/EventRunner"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>CFBundleIdentifier</key><string>org.passionseed.eventrunner</string>
 <key>CFBundleName</key><string>Event Runner</string>
 <key>CFBundleDisplayName</key><string>Event Runner</string>
 <key>CFBundleExecutable</key><string>EventRunner</string>
 <key>CFBundlePackageType</key><string>APPL</string>
 <key>CFBundleShortVersionString</key><string>0.1</string>
 <key>CFBundleVersion</key><string>$(date +%Y%m%d%H%M)</string>
 <key>LSMinimumSystemVersion</key><string>14.0</string>
 <key>NSHighResolutionCapable</key><true/>
 <key>RunnerDir</key><string>$PWD</string>
 <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
 <key>NSCameraUsageDescription</key><string>Show the iPhone (Continuity Camera) or a webcam on the LED.</string>
 <key>NSScreenCaptureUsageDescription</key><string>Mirror the laptop screen to the LED in Laptop screen mode.</string>
</dict></plist>
PL
ID=$(security find-identity -v -p codesigning | awk '/Apple Development/{print $2; exit}')
codesign --force --sign "${ID:--}" --identifier org.passionseed.eventrunner "$APP"
echo "built $APP"
