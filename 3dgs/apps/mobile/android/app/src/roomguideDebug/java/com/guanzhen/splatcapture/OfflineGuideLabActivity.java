package com.guanzhen.splatcapture;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.File;

/** Lab launcher: no login or network is needed to exercise the camera. Never shipped in production. */
public final class OfflineGuideLabActivity extends Activity {
    private static final int CAPTURE = 31;
    private TextView status;
    private AutoCloseable depthCheck;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout pane = new LinearLayout(this);
        pane.setOrientation(LinearLayout.VERTICAL);
        int pad = Math.round(24 * getResources().getDisplayMetrics().density);
        pane.setPadding(pad, pad, pad, pad);
        status = new TextView(this);
        status.setText("Offline pilot. · Platform login not required\nPlease install it first. Google Play Services for ARRe-start flight mode tests.");
        Button start = new Button(this);
        start.setText("Let’s get off-line.");
        start.setOnClickListener(view -> openGuide(false));
        Button compatible = new Button(this);
        compatible.setText("Compatible guide shooting (video only, no preview)");
        compatible.setOnClickListener(view -> openGuide(true));
        Button test = new Button(this);
        test.setText("AI Model self-inspection (no camera)");
        test.setOnClickListener(view -> {
            start.setEnabled(false);
            compatible.setEnabled(false);
            test.setEnabled(false);
            status.setText("Testing inline AI Model…");
            depthCheck = com.guanzhen.splatcapture.guidance.RoomPreviewSmokeCheck.start(this, result -> {
                if (isDestroyed()) return;
                status.setText(result);
                start.setEnabled(true);
                compatible.setEnabled(true);
                test.setEnabled(true);
            });
        });
        pane.addView(status);
        pane.addView(start);
        pane.addView(compatible);
        pane.addView(test);
        setContentView(pane);
    }

    private void openGuide(boolean compatible) {
        startActivityForResult(new Intent(this,
            com.guanzhen.splatcapture.guidance.ClearGuideActivity.class)
            .putExtra("offlinePreviewCompatibility", compatible), CAPTURE);
    }

    @Override protected void onDestroy() {
        if (depthCheck != null) {
            try { depthCheck.close(); } catch (Exception ignored) { }
        }
        super.onDestroy();
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != CAPTURE || resultCode != RESULT_OK || data == null) return;
        String path = data.getStringExtra("capturePath");
        if (path == null || !new File(path).isFile()) return;
        String filename = data.getStringExtra("captureFilename");
        status.setText("Saving original video to album…");
        new Thread(() -> {
            boolean saved = data.getBooleanExtra("captureGallerySaved", false);
            try {
                if (!saved) VideoGalleryStore.publish(getApplicationContext(), new File(path));
                saved = true;
            } catch (Exception ignored) { }
            final boolean gallerySaved = saved;
            runOnUiThread(() -> {
                if (!isDestroyed()) status.setText(gallerySaved ? "The original video has been stored in the album: " + filename
                    : "Album failed to be saved and the original video is still on-line: " + filename);
            });
        }, "offline-guide-gallery").start();
    }
}
