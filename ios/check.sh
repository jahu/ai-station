#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    DEVELOPER_DIR=$(python3 - <<'PY'
import glob,re
from pathlib import Path
choices=[]
for path in glob.glob('/Applications/Xcode_*.app'):
    version=re.fullmatch(r'Xcode_(26[.][0-9]+(?:[.][0-9]+)?)[.]app',Path(path).name)
    if version: choices.append((tuple(map(int,version[1].split('.'))),path))
print(max(choices)[1]+'/Contents/Developer')
PY
)
    export DEVELOPER_DIR
fi
xcodebuild -version
plutil -lint Localune/*.lproj/*.strings
xcrun swiftc Localune/QRPhoto.swift Localune/Station.swift Tests/PhotoCheck.swift -o "$RUNNER_TEMP/qr-check"
"$RUNNER_TEMP/qr-check"
xcrun swiftc Localune/Station.swift Tests/main.swift -o "$RUNNER_TEMP/addresses"
"$RUNNER_TEMP/addresses"
xcrun simctl list devices available -j > "$RUNNER_TEMP/devices.json"
phone=$(python3 - "$RUNNER_TEMP/devices.json" <<'PY'
import json,sys
phones = [(os, d) for os, devices in json.load(open(sys.argv[1]))["devices"].items()
          for d in devices if "iOS-" in os and d["name"].startswith("iPhone")]
print(sorted(phones,key=lambda x:x[0])[-1][1]["udid"])
PY
)
xcrun simctl boot "$phone"
trap 'xcrun simctl shutdown "$phone" || true' EXIT
xcodebuild -quiet -project Localune.xcodeproj -scheme Localune -configuration Debug \
    -destination "id=$phone" -derivedDataPath "$RUNNER_TEMP/Simulator" build
xcrun simctl bootstatus "$phone" -b
xcrun simctl install "$phone" "$RUNNER_TEMP/Simulator/Build/Products/Debug-iphonesimulator/Localune.app"
xcrun simctl launch "$phone" dev.localune.mobile
sleep 10
xcrun simctl spawn "$phone" launchctl list | grep 'UIKitApplication:dev.localune.mobile'
xcrun simctl io "$phone" screenshot "$RUNNER_TEMP/Localune.png"
xcrun simctl launch --terminate-running-process "$phone" dev.localune.mobile -AppleLanguages '(pl)' -AppleLocale pl_PL
sleep 8
xcrun simctl spawn "$phone" launchctl list | grep 'UIKitApplication:dev.localune.mobile'
xcrun simctl io "$phone" screenshot "$RUNNER_TEMP/Localune-pl.png"
xcodebuild -quiet -project Localune.xcodeproj -scheme Localune -configuration Release \
    -destination 'generic/platform=iOS' -derivedDataPath "$RUNNER_TEMP/Device" CODE_SIGNING_ALLOWED=NO build
file "$RUNNER_TEMP/Device/Build/Products/Release-iphoneos/Localune.app/Localune" | grep arm64
ditto -c -k --keepParent "$RUNNER_TEMP/Simulator/Build/Products/Debug-iphonesimulator/Localune.app" "$RUNNER_TEMP/Localune-simulator.zip"
ditto -c -k --keepParent "$RUNNER_TEMP/Device/Build/Products/Release-iphoneos/Localune.app" "$RUNNER_TEMP/Localune-unsigned-device.zip"
xcrun simctl terminate "$phone" dev.localune.mobile
xcodebuild -project Localune.xcodeproj -scheme Localune -destination "id=$phone" \
    -derivedDataPath "$RUNNER_TEMP/Simulator" -parallel-testing-enabled NO \
    -only-testing:ConnectionTests test | tee "$RUNNER_TEMP/iphone-tests.log"
grep -E 'Executed 1 test, with 0 failures' "$RUNNER_TEMP/iphone-tests.log"
