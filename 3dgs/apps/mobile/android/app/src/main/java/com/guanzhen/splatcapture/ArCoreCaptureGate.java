package com.guanzhen.splatcapture;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.widget.Toast;
import com.google.ar.core.ArCoreApk;

/** Checks only on a cloud App capture tap, before opening a camera activity. */
final class ArCoreCaptureGate {
    enum Action { OPEN_GUIDE, INSTALL, UPDATE, UNSUPPORTED }

    private static final String ARCORE_PACKAGE = "com.google.ar.core";
    private static final String PLAY_WEB = "https://play.google.com/store/apps/details?id=" + ARCORE_PACKAGE;
    private static final long CHECK_TIMEOUT_MS = 2500;

    private ArCoreCaptureGate() {}

    static Action actionFor(ArCoreApk.Availability availability, boolean packageInstalled) {
        if (availability == ArCoreApk.Availability.SUPPORTED_INSTALLED) return Action.OPEN_GUIDE;
        if (availability == ArCoreApk.Availability.SUPPORTED_NOT_INSTALLED) return Action.INSTALL;
        if (availability == ArCoreApk.Availability.SUPPORTED_APK_TOO_OLD) return Action.UPDATE;
        if (availability == ArCoreApk.Availability.UNSUPPORTED_DEVICE_NOT_CAPABLE) return Action.UNSUPPORTED;
        // Compatibility checks can be inconclusive offline. The guide still
        // calls requestInstall before its AR session; do not block an installed device.
        return packageInstalled ? Action.OPEN_GUIDE : Action.INSTALL;
    }

    static void check(Activity activity, Runnable openGuide, Runnable cancel) {
        Handler main = new Handler(Looper.getMainLooper());
        new Object() {
            private boolean settled;

            private boolean usable() {
                return !activity.isFinishing() && !activity.isDestroyed();
            }

            private final Runnable timeout = () -> finishCheck(null);

            void start() {
                if (!usable()) { cancel.run(); return; }
                main.postDelayed(timeout, CHECK_TIMEOUT_MS);
                try {
                    ArCoreApk.getInstance().checkAvailabilityAsync(activity.getApplicationContext(), this::finishCheck);
                } catch (RuntimeException failure) {
                    finishCheck(null);
                }
            }

            private void finishCheck(ArCoreApk.Availability availability) {
                if (settled) return;
                settled = true;
                main.removeCallbacks(timeout);
                if (!usable()) { cancel.run(); return; }
                Action action = actionFor(availability, packageInstalled(activity));
                if (action == Action.OPEN_GUIDE) {
                    openGuide.run();
                    return;
                }
                showPrompt(activity, action, () -> openPlayStore(activity), cancel);
            }
        }.start();
    }

    // A separate UI entry lets the instrumentation suite exercise missing and
    // unsupported hardware independently of what the emulator advertises.
    static void showPrompt(Activity activity, Action action, Runnable install, Runnable dismiss) {
        AlertDialog.Builder prompt = new AlertDialog.Builder(activity);
        if (action == Action.UNSUPPORTED) {
            prompt.setTitle("This device is not supported ARCore")
                .setMessage("You can’t use the guide to shoot. You can still upload the video from the album.")
                .setPositiveButton("Got it.", null);
        } else {
            boolean updating = action == Action.UPDATE;
            prompt.setTitle(updating ? "Update required ARCore" : "Not installed ARCore")
                .setMessage("Lead the shoot. Google Play Services (%)ARCoreTo locate the cell phone."
                    + (updating ? "Update" : "Install") + "Please return after completion App More ”porn.”")
                .setPositiveButton(updating ? "Go to Update" : "Go to installation", (dialog, which) -> install.run())
                .setNegativeButton("Cancel", null);
        }
        prompt.setOnDismissListener(dialog -> dismiss.run());
        try { prompt.show(); } catch (android.view.WindowManager.BadTokenException closed) { dismiss.run(); }
    }

    @SuppressWarnings("deprecation")
    private static boolean packageInstalled(Activity activity) {
        try {
            return activity.getPackageManager().getApplicationInfo(ARCORE_PACKAGE, 0).enabled;
        } catch (PackageManager.NameNotFoundException ignored) {
            return false;
        }
    }

    private static void openPlayStore(Activity activity) {
        try {
            activity.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=" + ARCORE_PACKAGE))
                .setPackage("com.android.vending"));
        } catch (ActivityNotFoundException | SecurityException noStore) {
            try {
                activity.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(PLAY_WEB)));
            } catch (ActivityNotFoundException | SecurityException noBrowser) {
                Toast.makeText(activity, "Can’t open the store, please. Google Play Search Google Play Services (%)ARCore).", Toast.LENGTH_LONG).show();
            }
        }
    }
}
