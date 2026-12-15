# R8 / ProGuard optimization rules for PhotoOrganizerAI Android APK
-optimizationpasses 3
-allowaccessmodification
-repackageclasses ''
-dontwarn android.**
-dontwarn java.**
-dontwarn org.json.**

# Keep Android entry points declared in AndroidManifest.xml
-keep public class com.kaew957.photoorganizerai.MainActivity { *; }
-keep public class com.kaew957.photoorganizerai.ScanService { *; }
-keep public class com.kaew957.photoorganizerai.ApkFileProvider { *; }

# Keep all WebView @JavascriptInterface bridge classes & methods
-keepattributes *Annotation*
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keep class com.kaew957.photoorganizerai.MainActivity$* { *; }

# Keep resource classes
-keepclassmembers class **.R$* {
    public static <fields>;
}
