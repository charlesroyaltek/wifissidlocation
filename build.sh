#!/bin/bash
# 用法：ANDROID_HOME=/path/to/Sdk ./build.sh   產出 wifilog.apk（不需要 Gradle）
set -euo pipefail
cd "$(dirname "$0")"; : "${ANDROID_HOME:?請先設定 ANDROID_HOME}"
BT=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
P=$(ls -d "$ANDROID_HOME"/platforms/android-*/android.jar | sort -V | tail -1)
echo "build-tools: $BT"; echo "platform: $P"
rm -rf out; mkdir -p out/classes
"$BT/aapt2" compile --dir res -o out/res.zip
"$BT/aapt2" link -o out/base.apk -I "$P" --manifest AndroidManifest.xml out/res.zip
javac -encoding UTF-8 -Xlint:-options -source 11 -target 11 -classpath "$P" -d out/classes src/tw/poc/wifilog/*.java
"$BT/d8" --release --min-api 29 --lib "$P" --output out $(find out/classes -name '*.class')
(cd out && python3 -c "import zipfile; zipfile.ZipFile('base.apk','a',zipfile.ZIP_DEFLATED).write('classes.dex')")
"$BT/zipalign" -f 4 out/base.apk out/aligned.apk
[ -f test.keystore ] || keytool -genkeypair -keystore test.keystore -storepass android -keypass android -alias test -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=wifilog test"
"$BT/apksigner" sign --ks test.keystore --ks-pass pass:android --out wifilog.apk out/aligned.apk
"$BT/apksigner" verify --verbose wifilog.apk | head -5; ls -l wifilog.apk
