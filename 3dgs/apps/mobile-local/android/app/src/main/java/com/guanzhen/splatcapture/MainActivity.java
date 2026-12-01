package com.guanzhen.splatcapture;

import android.content.pm.ApplicationInfo;
import android.os.Bundle;
import android.webkit.WebSettings;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        // Capacitor snapshots the native plugin registry while BridgeActivity
        // is created, so custom plugins must be registered first. Registering
        // afterwards makes isPluginAvailable("GuidedCapture") return false and
        // silently sends the UI through the system-recorder fallback.
        registerPlugin(GuidedCapturePlugin.class);
        registerPlugin(PreviewCachePlugin.class);
        super.onCreate(savedInstanceState);

        // Keep debug live-reload builds compatible with an HTTP development
        // endpoint. The packaged local app itself uses http://localhost so its
        // streaming TUS requests are not mixed content.
        boolean debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        if (debuggable && getBridge() != null) {
            getBridge().getWebView().getSettings().setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        }
    }
}
