package com.guanzhen.splatcapture;

import android.graphics.Bitmap;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.PixelCopy;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import com.guanzhen.splatcapture.guidance.PreviewPose;
import com.guanzhen.splatcapture.guidance.PreviewSample;
import com.guanzhen.splatcapture.guidance.RoomDenseVoxelFusion;
import com.guanzhen.splatcapture.guidance.RoomReviewSnapshot;
import com.guanzhen.splatcapture.guidance.RoomReviewSurface;
import com.guanzhen.splatcapture.guidance.RoomVoxelBuffer;
import java.util.ArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import kotlin.Unit;
import org.junit.Test;
import org.junit.runner.RunWith;

import static org.junit.Assert.*;

@RunWith(AndroidJUnit4.class)
public class RoomReviewRenderingTest {
    private static Bitmap copy(RoomReviewSurface view) throws InterruptedException {
        Bitmap bmp = Bitmap.createBitmap(view.getWidth(), view.getHeight(), Bitmap.Config.ARGB_8888);
        var done = new CountDownLatch(1);
        var ok = new AtomicBoolean();
        PixelCopy.request(view, bmp, result -> {
            ok.set(result == PixelCopy.SUCCESS);
            done.countDown();
        }, new Handler(Looper.getMainLooper()));
        if (done.await(3, TimeUnit.SECONDS) && ok.get()) return bmp;
        bmp.recycle();
        return null;
    }

    private static boolean hasBothColors(Bitmap bmp, boolean coverage) {
        int first = 0, second = 0;
        for (int y = 0; y < bmp.getHeight(); y += 3) {
            for (int x = 0; x < bmp.getWidth(); x += 3) {
                int rgb = bmp.getPixel(x, y);
                int r = (rgb >> 16) & 255, g = (rgb >> 8) & 255, b = rgb & 255;
                if (coverage) {
                    if (g > 180 && r < 145 && b < 195) first++;
                    if (r > 210 && g > 120 && b < 115) second++;
                } else {
                    if (r > 190 && g < 100 && b < 100) first++;
                    if (b > 185 && r < 100 && g < 125) second++;
                }
            }
        }
        return first > 40 && second > 40;
    }

    private static boolean rendered(RoomReviewSurface view, boolean coverage) throws InterruptedException {
        long deadline = SystemClock.elapsedRealtime() + 10_000;
        while (SystemClock.elapsedRealtime() < deadline) {
            if (view.getHolder().getSurface().isValid() && view.getWidth() > 0 && view.getHeight() > 0) {
                Bitmap bmp = copy(view);
                if (bmp != null) {
                    boolean ok = hasBothColors(bmp, coverage);
                    bmp.recycle();
                    if (ok) return true;
                }
            }
            Thread.sleep(100);
        }
        return false;
    }

    private static PreviewPose camera(float x) {
        return new PreviewPose(new float[] {1,0,0,0, 0,1,0,0, 0,0,1,0, x,14f,0,1});
    }

    @Test public void gpuRendersDenseSnapshotAndCoverage() throws Exception {
        final int count = 1_000_000, band = 10_000;
        var fusion = new RoomDenseVoxelFusion(.018f, 1_250_000);
        var first = camera(-8f);
        var second = camera(8f);
        var all = new ArrayList<PreviewSample>(band);
        var red = new ArrayList<PreviewSample>(band / 2);
        for (int start = 0; start < count; start += band) {
            for (int i = start; i < start + band; i++) {
                int row = i / 1_000, col = i % 1_000;
                var point = new PreviewSample((col - 500) * .020f, 0f, (row - 500) * .020f,
                    col < 500 ? 0xec0014 : 0x1000ec, .42f);
                all.add(point);
                if (col < 500) red.add(point);
            }
            fusion.integrate(all, first);
            fusion.integrate(red, second);
            all.clear();
            red.clear();
        }
        RoomVoxelBuffer live = fusion.snapshot(100_000, false);
        assertNotNull(live);
        assertEquals(100_000 * 3, live.getPositions().length);
        RoomVoxelBuffer finalCloud = fusion.snapshot(count, true);
        assertNotNull(finalCloud);
        assertEquals(count * 3, finalCloud.getPositions().length);
        var snapshot = new RoomReviewSnapshot(finalCloud,
            new float[] {-1f, 1f, 0f, 1f, 1f, 0f});
        var view = new AtomicReference<RoomReviewSurface>();
        var failed = new AtomicBoolean();
        try (ActivityScenario<MainActivity> scene = ActivityScenario.launch(MainActivity.class)) {
            scene.onActivity(activity -> {
                var surface = new RoomReviewSurface(activity, snapshot, () -> { failed.set(true); return Unit.INSTANCE; });
                view.set(surface);
                activity.setContentView(surface);
            });
            assertTrue("The real EGL renderer must draw both RGB point batches", rendered(view.get(), false));
            scene.onActivity(activity -> view.get().setOptions(true, true, 1));
            assertTrue("Coverage mode must replace RGB with green and yellow", rendered(view.get(), true));
            assertFalse(failed.get());
            // Keep the real fusion buffers alive while the renderer holds a million points.
            assertNotNull(fusion.snapshot(1, false));
        }
    }
}
