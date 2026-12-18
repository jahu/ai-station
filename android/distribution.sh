#!/usr/bin/env bash
# Build the public website APK and Play upload bundle from the same bytecode.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
if [[ -n ${LOCALUNE_LAN_IP:-} || -n ${LOCALUNE_LAN_CA:-} ]]; then
    echo 'Distribution packages cannot include private station inputs.' >&2
    exit 1
fi
: "${ANDROID_HOME:?Set ANDROID_HOME}"
: "${LOCALUNE_SIGNING_DIR:?Set the canonical private signing directory outside the checkout}"
keys=$(realpath -e "$LOCALUNE_SIGNING_DIR")
repo=$(git rev-parse --show-toplevel)
[[ "$keys" = "$LOCALUNE_SIGNING_DIR" && "$keys" != "$repo" && "$keys" != "$repo/"* ]]
[[ $(stat -c '%u:%a' "$keys") == "$UID:700" ]]
for item in site.p12 site.pass upload.p12 upload.pass; do
    [[ -f "$keys/$item" && ! -L "$keys/$item" && $(stat -c '%u:%a' "$keys/$item") == "$UID:600" ]]
done
tools=$ANDROID_HOME/build-tools/36.0.0
mkdir -p build
work=$(mktemp -d build/distribution.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
bundletool=${BUNDLETOOL_JAR:-build/bundletool.jar}
if [[ ! -f "$bundletool" ]]; then
    curl -fsSL --retry 3 https://github.com/google/bundletool/releases/download/1.18.3/bundletool-all-1.18.3.jar -o "$work/bundletool.jar"
    mv "$work/bundletool.jar" "$bundletool"
fi
echo "a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29  $bundletool" | sha256sum -c -
./build.sh --distribution "$work"
apk=Localune-Android.apk
aab=Localune-Play.aab
"$tools/apksigner" sign --ks "$keys/site.p12" --ks-pass "file:$keys/site.pass" --ks-key-alias site \
    --out "$work/$apk" "$work/aligned.apk"
"$tools/apksigner" verify --verbose --print-certs "$work/$apk"
"$tools/aapt2" dump badging "$work/$apk" | grep -E "^(package: name='dev.localune.mobile'|targetSdkVersion:|launchable-activity:)"
"$tools/aapt2" convert --output-format proto "$work/app.apk" -o "$work/proto.zip"
mkdir -p "$work/base"/{manifest,dex}
(
    cd "$work/base"
    unzip -q ../proto.zip
    mv AndroidManifest.xml manifest/
    mv classes*.dex dex/
    zip -qr ../base.zip .
)
java -jar "$bundletool" build-bundle --modules="$work/base.zip" --output="$work/$aab"
jarsigner -keystore "$keys/upload.p12" -storepass:file "$keys/upload.pass" "$work/$aab" upload
jarsigner -verify "$work/$aab" > "$work/jar-report"
grep -F 'jar verified.' "$work/jar-report"
java -jar "$bundletool" validate --bundle="$work/$aab"
java -jar "$bundletool" dump manifest --bundle="$work/$aab" > "$work/manifest.xml"
grep -F 'package="dev.localune.mobile"' "$work/manifest.xml"
if grep -E 'networkSecurityConfig|debuggable="true"|testOnly="true"' "$work/manifest.xml"; then exit 1; fi
mv "$work/$apk" "$work/$aab" build/
(cd build && sha256sum "$apk" "$aab" | tee SHA256SUMS)
