#!/bin/bash
# Сборка APK «Совет ИИ» из веб-приложения в ../docs.
# Нужно: Node 18+, JDK 21, Android SDK (platforms;android-35, build-tools;35.0.0), ANDROID_HOME.
set -euo pipefail
cd "$(dirname "$0")"
npm install --no-audit --no-fund
rm -rf www && cp -r ../docs www && rm -f www/sw.js www/*.apk
[ -d android ] || npx cap add android
npx cap sync android
npx capacitor-assets generate --android
python3 native/patch-android.py   # фоновая служба и значок уведомления
echo "sdk.dir=$ANDROID_HOME" > android/local.properties
# номер версии растёт с каждой сборкой, поэтому новая версия всегда ставится поверх старой
VC=$(( 27000000 + ($(date -u +%s) - 1795824000) / 60 ))  # минуты с 28.11.2026, всегда больше прежних номеров
sed -i -E "s/versionCode [0-9]+/versionCode $VC/; s/versionName \"[^\"]*\"/versionName \"1.$VC\"/" android/app/build.gradle
(cd android && ./gradlew assembleRelease --no-daemon -q)
BT="$ANDROID_HOME/build-tools/35.0.0"
"$BT/zipalign" -f 4 android/app/build/outputs/apk/release/app-release-unsigned.apk aligned.apk
# Ключ подписи лежит в репозитории специально: с ним новые версии ставятся поверх старых,
# а ключи API и чаты в приложении сохраняются.
"$BT/apksigner" sign --ks sovet-ii.keystore --ks-pass pass:sovetii-public --ks-key-alias sovetii --out ../docs/sovet-ii.apk aligned.apk
rm -f ../docs/sovet-ii.apk.idsig
rm -f aligned.apk
echo "Готово: docs/sovet-ii.apk"
