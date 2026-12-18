#!/usr/bin/env bash
# Build a sideloadable preview with stock Android SDK tools. No Gradle daemon or cloud build.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
: "${ANDROID_HOME:?Set ANDROID_HOME to an Android SDK with platform 36 and build-tools 36.0.0}"
tools="$ANDROID_HOME/build-tools/36.0.0"
platform="$ANDROID_HOME/platforms/android-36/android.jar"
extra=()
if [[ $# != 0 ]]; then
    [[ $# == 2 && $1 == --distribution && $2 =~ ^build/distribution[.][a-zA-Z0-9]{8}$ ]]
    [[ -z ${LOCALUNE_LAN_IP:-} && -z ${LOCALUNE_LAN_CA:-} && -d "$2" && ! -L "$2" ]]
    extra=(--rename-manifest-package dev.localune.mobile)
fi
mkdir -p build
work=$(mktemp -d build/tmp.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
core=build/core-3.5.4.jar
if [[ ! -f "$core" ]]; then
    curl -fsSL --retry 3 https://repo.maven.apache.org/maven2/com/google/zxing/core/3.5.4/core-3.5.4.jar -o "$work/core.jar"
    mv "$work/core.jar" "$core"
fi
echo "71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13  $core" | sha256sum -c -
mkdir "$work"/{classes,resources,dex}
apk=build/Localune-Android-preview.apk
cp -R res "$work/res"
cp AndroidManifest.xml "$work/"
# Optional private build for a workstation with its own local certificate authority.
# Limit trust to one literal LAN IP. Never ship this variant on a public release.
if [[ -n ${LOCALUNE_LAN_IP:-} || -n ${LOCALUNE_LAN_CA:-} ]]; then
    : "${LOCALUNE_LAN_IP:?Set a private IPv4 address}" "${LOCALUNE_LAN_CA:?Set a public CA certificate path}"
    python3 - "$LOCALUNE_LAN_IP" <<'PYTHON'
import ipaddress, sys
ip = ipaddress.IPv4Address(sys.argv[1])
if str(ip) != sys.argv[1] or not any(ip in ipaddress.ip_network(net) for net in
                                      ("10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12")):
    raise SystemExit("Expected a single RFC 1918 IPv4 address")
PYTHON
    mkdir -p "$work/res/raw" "$work/res/xml"
    openssl x509 -in "$LOCALUNE_LAN_CA" -out "$work/res/raw/localune_ca.pem"
    openssl x509 -in "$work/res/raw/localune_ca.pem" -noout -checkend 0
    openssl x509 -in "$work/res/raw/localune_ca.pem" -noout -ext basicConstraints | grep -q 'CA:TRUE'
    cat > "$work/res/xml/network.xml" <<XML
<network-security-config>
    <base-config cleartextTrafficPermitted="true">
        <trust-anchors><certificates src="system"/></trust-anchors>
    </base-config>
    <domain-config cleartextTrafficPermitted="false">
        <domain includeSubdomains="false">$LOCALUNE_LAN_IP</domain>
        <trust-anchors><certificates src="@raw/localune_ca"/></trust-anchors>
    </domain-config>
</network-security-config>
XML
    sed -i 's|<application |<application android:networkSecurityConfig="@xml/network" |' "$work/AndroidManifest.xml"
    apk=build/Localune-Android-private.apk
fi
"$tools/aapt2" compile --dir "$work/res" -o "$work/resources"
"$tools/aapt2" link "${extra[@]}" -I "$platform" --manifest "$work/AndroidManifest.xml" --java "$work" -A assets -o "$work/app.apk" "$work"/resources/*.flat
javac --release 11 -encoding UTF-8 -cp "$platform:$core" -d "$work/classes" "$work"/dev/localune/companion/R.java src/dev/localune/companion/*.java
javac --release 11 -encoding UTF-8 -cp "$work/classes:$core" -d "$work/tests" test/*.java
java -ea -cp "$work/classes:$work/tests:$core" dev.localune.companion.ConnectionTest
jar --create --file "$work/app.jar" -C "$work/classes" .
"$tools/d8" --min-api 29 --lib "$platform" --output "$work/dex" "$work/app.jar" "$core"
(cd "$work/dex"; zip -q -0 ../app.apk classes*.dex)
"$tools/zipalign" -f -p 4 "$work/app.apk" "$work/aligned.apk"
if (( $# )); then
    mv "$work/app.apk" "$work/aligned.apk" "$2/"
    exit 0
fi
# Local preview identity. Never use the debug key as a distribution signing key.
key="${XDG_STATE_HOME:-$HOME/.local/state}/localune-android/preview.jks"
if [[ ! -f "$key" ]]; then
    mkdir -p "$(dirname "$key")"
    keytool -genkeypair -keystore "$key" -storepass android -keypass android -alias localune-preview \
        -keyalg RSA -keysize 3072 -dname "CN=Localune Android Preview" -validity 3650
fi
"$tools/apksigner" sign --ks "$key" --ks-pass pass:android --out "$apk" "$work/aligned.apk"
"$tools/apksigner" verify --verbose "$apk"
sha256sum "$apk"
