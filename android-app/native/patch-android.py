# Добавляет в Android-проект фоновую службу: совет продолжает работать, когда приложение свёрнуто.
import re, shutil, os
here = os.path.dirname(os.path.abspath(__file__))
m = os.path.join(here, "..", "android", "app", "src", "main", "AndroidManifest.xml")
s = open(m, encoding="utf8").read()
if "AndroidForegroundService" not in s:
    s = s.replace("</application>", """    <receiver android:name="io.capawesome.capacitorjs.plugins.foregroundservice.NotificationActionBroadcastReceiver" />
        <service android:name="io.capawesome.capacitorjs.plugins.foregroundservice.AndroidForegroundService" android:foregroundServiceType="dataSync" android:exported="false" />
    </application>""")
    s = s.replace('<uses-permission android:name="android.permission.INTERNET" />', """<uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC" />
    <uses-permission android:name="android.permission.WAKE_LOCK" />
    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />""")
    open(m, "w", encoding="utf8").write(s)
shutil.copytree(os.path.join(here, "res"), os.path.join(here, "..", "android", "app", "src", "main", "res"), dirs_exist_ok=True)
