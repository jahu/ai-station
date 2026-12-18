# Localune for iPhone

The companion connects to an existing Localune station. iOS 17 or newer is required. The computer must be reachable over a private network and stay on. The station serves the workspace inside WKWebView.

Open **Settings → Private access → Connect a phone** on the computer. Scan the code in Localune or select an image containing just that QR. Alternatively, enter the private address manually. Check the address before connecting. The QR contains no session or credentials. Sign in to your station, including MFA if enabled.

Prefer [Tailscale HTTPS](../docs/private-network-access.md) with both devices on the same tailnet. The app accepts private IPv4 addresses and HTTPS machine names under ts.net. A self-signed certificate must be trusted by iOS. HTTP has no transport encryption and requires confirmation on each connection. Never expose the station port to the internet.

To disconnect, sign out of the station first, then tap the address and choose **Forget computer**. This clears the address and the app’s website data. Account and content deletion happen on the station. QR image processing stays on the device. External navigation and WebView microphone and camera access are disabled.

## Build and verification

Open Localune.xcodeproj in Xcode 26. Select the Localune scheme and an iPhone simulator. For hardware, select an authorized signing team and a provisioned test device. A simulator build or an unsigned device build cannot be installed via TestFlight.

On an isolated Mac with a fresh simulator run `RUNNER_TEMP="$(mktemp -d)" bash ios/check.sh`. The manual platform-checks workflow builds and launches the simulator app, checks the process, reads a generated QR image with Vision, captures English and Polish screenshots, and builds an unsigned ARM64 device binary. The shared scheme also runs an XCUITest against a disposable LAN fixture on the same host. It checks address confirmation, navigation isolation, reconnect after app restart and deletion of WebKit storage. Use a fresh simulator without saved data and a private IPv4 interface. This script removes the test installation before taking screenshots. The simulator archive is for Simulator only. Use a disposable station account for device acceptance.

Before release verify camera permission denial, scanning, Photos import, LAN permission denial and retry, HTTPS trust failure, MFA, chat streaming, library playback, reconnect, sign-out and local data removal on a real iPhone. Repeat over mobile data with Tailscale connected and disconnected. Confirm review access, privacy disclosures, signing and App Store Connect details separately.
