package com.guanzhen.splatcapture;

import static org.junit.Assert.*;
import android.content.Context;
import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.os.Build;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import java.io.File;
import java.io.FileOutputStream;
import java.util.ArrayDeque;
import org.junit.Test;
import org.junit.runner.RunWith;

/** Emulator UI/layout test only, NOT a camera/SDK/coverage or video-quality acceptance. */
@RunWith(AndroidJUnit4.class)
public class RoomGuideLayoutTest {
    @Test public void actualComposeLayoutForAllFiveRoomStages() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        assertEquals("com.guanzhen.splatcapture.cloud.roomguide.offline", context.getPackageName());
        for (int stage = 0; stage < 5; stage++) {
            Intent intent = new Intent().setClassName(context,
                "com.guanzhen.splatcapture.guidance.RoomGuideLayoutFixtureActivity")
                .putExtra("stage", stage).putExtra("recording", true).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            try (ActivityScenario<?> scenario = ActivityScenario.launch(intent)) {
                InstrumentationRegistry.getInstrumentation().waitForIdleSync();
                Thread.sleep(1200); // Bounded orientation/layout settle, no network/model wait.
                dismissImmersiveTutorial();
                String[] titles = {"Pan in place", "Eye-level pass", "High pass", "Low pass", "Detail pass"};
                for (int i = 0; i < titles.length; i++) findExact((i + 1) + "  " + titles[i]);
                findExact(stage == 0 ? "Directions observed 0/32" : "Directions observed 0/24");
                assertControlInsideScreen(findExact(stage == 4 ? "■  Stop recording" : titles[stage + 1] + "  →"));
                if (stage > 0) assertControlInsideScreen(findExact("← Previous"));
                scenario.onActivity(activity -> {
                    assertEquals(Configuration.ORIENTATION_LANDSCAPE, activity.getResources().getConfiguration().orientation);
                    assertTrue(activity.getWindow().getDecorView().getWidth() > activity.getWindow().getDecorView().getHeight());
                });
                Bitmap bitmap = InstrumentationRegistry.getInstrumentation().getUiAutomation().takeScreenshot();
                assertNotNull(bitmap);
                try (FileOutputStream output = new FileOutputStream(new File(context.getExternalFilesDir(null), "roomguide-stage-" + stage + ".png"))) {
                    assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, output));
                } finally { bitmap.recycle(); }
            }
        }
    }

    private void assertControlInsideScreen(AccessibilityNodeInfo node) {
        android.graphics.Rect rect = new android.graphics.Rect(); node.getBoundsInScreen(rect);
        assertFalse(rect.isEmpty());
        android.util.DisplayMetrics display = InstrumentationRegistry.getInstrumentation().getTargetContext().getResources().getDisplayMetrics();
        assertTrue(rect.left >= 0 && rect.top >= 0 && rect.right <= display.widthPixels && rect.bottom <= display.heightPixels);
    }

    private AccessibilityNodeInfo findExact(String text) {
        if (Build.VERSION.SDK_INT >= 33) InstrumentationRegistry.getInstrumentation().getUiAutomation().clearCache();
        AccessibilityNodeInfo root = InstrumentationRegistry.getInstrumentation().getUiAutomation().getRootInActiveWindow();
        assertNotNull(root);
        String normalized = text.replaceAll("\\s+", " ");
        // Compose virtual nodes do not implement framework text search on all
        // versions. Traverse the actual accessibility tree rather than assume
        // that a blank search result means the control is missing.
        ArrayDeque<AccessibilityNodeInfo> nodes = new ArrayDeque<>(); nodes.add(root);
        while (!nodes.isEmpty()) {
            AccessibilityNodeInfo node = nodes.removeFirst();
            String actual = node.getText() == null ? "" : node.getText().toString().replaceAll("\\s+", " ");
            if (normalized.equals(actual)) return node;
            if (text.equals(node.getContentDescription())) return node;
            for (int i = 0; i < node.getChildCount(); i++) {
                AccessibilityNodeInfo child = node.getChild(i); if (child != null) nodes.add(child);
            }
        }
        throw new AssertionError("Missing UI: " + text + " tree=" + describe(root));
    }

    private boolean click(AccessibilityNodeInfo node) {
        for (int depth = 0; node != null && depth < 8; depth++, node = node.getParent()) {
            if (node.isClickable()) return node.performAction(AccessibilityNodeInfo.ACTION_CLICK);
        }
        return false;
    }

    private String describe(AccessibilityNodeInfo node) {
        StringBuilder result = new StringBuilder().append('[').append(node.getText()).append('|')
            .append(node.getContentDescription()).append(']');
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) result.append(describe(child));
        }
        return result.toString();
    }

    private void dismissImmersiveTutorial() throws Exception {
        // A fresh Android emulator presents the OS full-screen tutorial over
        // the Activity. This is not an App permission and must not be mistaken
        // for missing Compose controls (nor disabled in production code).
        android.app.UiAutomation automation = InstrumentationRegistry.getInstrumentation().getUiAutomation();
        AccessibilityServiceInfo info = automation.getServiceInfo();
        info.flags |= AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS; automation.setServiceInfo(info);
        for (int attempt = 0; attempt < 3; attempt++) {
            if (Build.VERSION.SDK_INT >= 33) automation.clearCache();
            ArrayDeque<AccessibilityNodeInfo> roots = new ArrayDeque<>();
            AccessibilityNodeInfo active = automation.getRootInActiveWindow(); if (active != null) roots.add(active);
            for (AccessibilityWindowInfo window : automation.getWindows()) {
                AccessibilityNodeInfo root = window.getRoot(); if (root != null) roots.add(root);
            }
            while (!roots.isEmpty()) {
                AccessibilityNodeInfo node = roots.removeFirst();
                String text = node.getText() == null ? "" : node.getText().toString();
                if (text.equals("Got it") || text.equals("Got it.") || text.equals("Understood.")) {
                    if (click(node)) {
                        InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200); return;
                    }
                }
                for (int i = 0; i < node.getChildCount(); i++) {
                    AccessibilityNodeInfo child = node.getChild(i); if (child != null) roots.add(child);
                }
            }
            Thread.sleep(250);
        }
    }

    @Test public void nextStepUsesTheActualComposeButtonAndPreviewOpens() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        Intent intent = new Intent().setClassName(context,
            "com.guanzhen.splatcapture.guidance.RoomGuideLayoutFixtureActivity").putExtra("stage", 0)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try (ActivityScenario<?> scenario = ActivityScenario.launch(intent)) {
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            dismissImmersiveTutorial();
            String[] nexts = {"Eye-level pass", "High pass", "Low pass", "Detail pass"};
            String[] hints = {"Keep your cell phone on your chest, keep your eyes open, and walk slowly inside the wall.", "Put your cell phone in front of your eyes.45°Follow the wall to the inside.",
                "Cell phone down near the knee.45°Follow the wall to the inside.", "Change of position to cover, door and missing details, and take the area taken."};
            for (int i = 0; i < nexts.length; i++) {
                assertTrue(click(findExact(nexts[i] + "  →")));
                InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
                findExact(hints[i]); findExact("Directions observed 0/24");
            }
            findExact("■  Stop recording");
            assertTrue(click(findExact("← Previous")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact(hints[2]);
            assertTrue(click(findExact("Detail pass  →")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            assertTrue("Preview must be a real clickable control",
                click(findExact("Live depth preview. Drag to move; tap to enlarge.")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact("Return to Shoot");
            assertTrue(click(findExact("Return to Shoot")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact("■  Stop recording");
        }
    }

    @Test public void helpAndResolutionDialogsKeepTheirActionsReachable() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        Intent intent = new Intent().setClassName(context,
            "com.guanzhen.splatcapture.guidance.RoomGuideLayoutFixtureActivity").putExtra("recording", false)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try (ActivityScenario<?> scenario = ActivityScenario.launch(intent)) {
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            dismissImmersiveTutorial();
            assertTrue(click(findExact("?")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact("Indoor scan"); assertControlInsideScreen(findExact("Get ready."));
            assertTrue(click(findExact("Get ready.")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            assertTrue(click(findExact("1080P")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact("Video Dimensions"); assertControlInsideScreen(findExact("Close"));
            assertTrue(click(findExact("4K")));
            InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
            findExact("4K"); findExact("Start recording");
            assertResolutionAvoidsPrivacyCorner(context, findExact("Video specifications"));
        }
    }

    private void assertResolutionAvoidsPrivacyCorner(Context context, AccessibilityNodeInfo resolution) {
        android.graphics.Rect rect = new android.graphics.Rect(); resolution.getBoundsInScreen(rect);
        android.util.DisplayMetrics display = context.getResources().getDisplayMetrics();
        float density = display.density;
        assertControlInsideScreen(resolution);
        assertTrue("Resolution must stay out of the top-end privacy indicator corner",
            rect.right <= display.widthPixels - Math.round(64 * density));
        assertTrue("Resolution remains with the central timer", rect.left < display.widthPixels * 0.65f);
        assertTrue("Quality selection retains a 48dp touch target", rect.height() >= Math.round(48 * density));
    }

    @Test public void resolutionAndRecordingTimerLeaveThePrivacyCornerClear() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        for (boolean reverse : new boolean[]{false, true}) for (boolean recording : new boolean[]{false, true}) {
            Intent intent = new Intent().setClassName(context,
                "com.guanzhen.splatcapture.guidance.RoomGuideLayoutFixtureActivity")
                .putExtra("recording", recording).putExtra("reverse_landscape", reverse)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            try (ActivityScenario<?> scenario = ActivityScenario.launch(intent)) {
                InstrumentationRegistry.getInstrumentation().waitForIdleSync(); Thread.sleep(1200);
                dismissImmersiveTutorial();
                assertResolutionAvoidsPrivacyCorner(context, findExact("Video specifications"));
                assertControlInsideScreen(findExact("00:31"));
            }
        }
    }
}
