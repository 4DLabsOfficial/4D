package com.guanzhen.splatcapture;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Message;
import android.os.Messenger;
import android.os.Process;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import com.guanzhen.splatcapture.guidance.PreviewIntrinsics;
import com.guanzhen.splatcapture.guidance.PreviewPose;
import com.guanzhen.splatcapture.guidance.PreviewRgbFrame;
import com.guanzhen.splatcapture.guidance.RoomDepthInput;
import com.guanzhen.splatcapture.guidance.RoomMetricDepthService;
import com.guanzhen.splatcapture.guidance.RoomMetricGeometry;
import com.guanzhen.splatcapture.guidance.RoomMetricMap;
import com.guanzhen.splatcapture.guidance.RoomPreviewCloud;
import com.guanzhen.splatcapture.guidance.RoomVoxelBuffer;
import com.guanzhen.splatcapture.guidance.RoomVoxelFusion;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;
import org.junit.runner.RunWith;
import static org.junit.Assert.*;
import static org.junit.Assume.assumeTrue;

@RunWith(AndroidJUnit4.class)
public final class OfflineMetricWorkerTest {
    @Test public void twoNativeInferencesProduceGeometryAndEmulatorWorkerExitLeavesCallerAlive() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        String packageName = context.getPackageName();
        assumeTrue("isolated test packages only",
            packageName.endsWith(".roomguide.offline") || packageName.endsWith(".scanreview"));
        int caller = Process.myPid();
        CountDownLatch online = new CountDownLatch(1);
        CountDownLatch disconnected = new CountDownLatch(1);
        AtomicReference<Messenger> server = new AtomicReference<>();
        ServiceConnection link = new ServiceConnection() {
            @Override public void onServiceConnected(ComponentName n, IBinder binder) {
                server.set(new Messenger(binder));
                online.countDown();
            }
            @Override public void onServiceDisconnected(ComponentName n) { disconnected.countDown(); }
        };
        assertTrue(context.bindService(new Intent(context, RoomMetricDepthService.class), link,
            Context.BIND_AUTO_CREATE));
        try {
            assertTrue("worker did not connect", online.await(15, TimeUnit.SECONDS));
            RoomMetricGeometry geometry = new RoomMetricGeometry();
            RoomVoxelFusion fusion = new RoomVoxelFusion(0.025f, 80_000);
            int worker = infer(server.get(), 1, geometry, fusion);
            assertTrue(worker > 0 && worker != caller);
            assertEquals(worker, infer(server.get(), 2, geometry, fusion));
            // Fault injection must not kill an active capture on a real phone.
            if (Build.HARDWARE.equals("ranchu")) {
                Process.killProcess(worker);
                assertTrue("Binder death did not reach the caller", disconnected.await(15, TimeUnit.SECONDS));
                assertEquals("camera/App process must survive", caller, Process.myPid());
            }
        } finally {
            context.unbindService(link);
        }
    }

    private int infer(Messenger server, int requestId, RoomMetricGeometry geometry, RoomVoxelFusion fusion) throws Exception {
        CountDownLatch received = new CountDownLatch(1);
        AtomicReference<float[]> prediction = new AtomicReference<>();
        AtomicReference<Integer> pid = new AtomicReference<>();
        Messenger receiver = new Messenger(new Handler(Looper.getMainLooper(), message -> {
            if (message.what == 2 && message.arg1 == requestId) {
                prediction.set(message.getData().getFloatArray("metres"));
                pid.set(message.arg2);
                received.countDown();
            }
            return true;
        }));
        int width = 336, height = 252;
        int[] rgb = new int[width * height];
        for (int i = 0; i < rgb.length; i++) {
            int scalar = 55 + (i / width + (i % width) / 3) % 160;
            rgb[i] = (scalar << 16) | (scalar << 8) | scalar;
        }
        Message msg = Message.obtain(null, 1, requestId, 0);
        msg.replyTo = receiver;
        Bundle data = new Bundle();
        data.putInt("width", width);
        data.putInt("height", height);
        data.putIntArray("rgb", rgb);
        msg.setData(data);
        server.send(msg);
        assertTrue("no inference result", received.await(30, TimeUnit.SECONDS));
        assertNotNull("depth engine rejected the frame", prediction.get());
        assertEquals(336 * 252, prediction.get().length);
        float centre = prediction.get()[prediction.get().length / 2];
        assertTrue("invalid metric range: " + centre, Float.isFinite(centre) && centre > 0 && centre < 20);
        PreviewPose pose = new PreviewPose(new float[]{
            1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1
        });
        PreviewRgbFrame frame = new PreviewRgbFrame(requestId * 1_200_000_000L, width, height,
            new PreviewIntrinsics(250f, 250f, 167.5f, 125.5f), pose, rgb);
        RoomMetricMap map = new RoomMetricMap(new RoomDepthInput(frame, 336, 252), prediction.get());
        RoomMetricGeometry.Projection projection = geometry.project(map);
        assertTrue("native AI produced too few usable samples: " + projection.getPoints().size(),
            projection.getPoints().size() > 10_000);
        if (requestId > 1) assertTrue("the second prediction did not match the first", projection.getOverlapMatches() > 10_000);
        fusion.integrate(projection.getPoints());
        RoomVoxelBuffer snapshot = fusion.snapshot(22_000);
        assertNotNull(snapshot);
        RoomPreviewCloud cloud = RoomPreviewCloud.Companion.from(snapshot.getPositions(), snapshot.getColors(), 22_000);
        assertTrue("packed prediction did not create a dense display cloud: " + cloud.getPoints().size(),
            cloud.getPoints().size() > 1_000);
        return pid.get();
    }
}
