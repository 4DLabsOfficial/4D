package com.guanzhen.splatcapture;

import static org.junit.Assert.*;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import java.io.File;
import java.io.IOException;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.ZipFile;
import org.junit.Test;
import org.junit.runner.RunWith;

/** Offline device harness. Place MP4 fixtures in the debug app's private files using run-as. */
@RunWith(AndroidJUnit4.class)
public final class AndroidCanonicalFrameStageTest {
    private File files() { return InstrumentationRegistry.getInstrumentation().getTargetContext().getFilesDir(); }

    @Test public void exportsOnlyCanonicalPicks() throws Exception {
        String fixture = InstrumentationRegistry.getArguments().getString("source");
        assertNotNull("Supply -e source <private MP4 fixture>", fixture);
        assertTrue(fixture.matches("[a-zA-Z0-9_-]+\\.mp4"));
        File source = new File(files(), fixture);
        assertTrue("Missing fixture " + fixture, source.isFile() && source.length() > 0);
        File output = new File(files(), fixture + ".frames.zip");
        AtomicBoolean scoring = new AtomicBoolean(), exporting = new AtomicBoolean();
        long size = source.length();
        NativeVideoFrameStage.Result result = NativeVideoFrameStage.build(source, output, 20, new AtomicBoolean(), (phase, percent) -> {
            if (phase.equals("scoring")) scoring.set(true);
            if (phase.equals("exporting") && percent == 100) exporting.set(true);
        });
        assertTrue(scoring.get());
        assertTrue(exporting.get());
        assertTrue(result.candidates >= result.selected * 4 - 3);
        assertEquals(size, source.length());
        try (ZipFile zip = new ZipFile(output)) {
            assertEquals(result.selected + 1, zip.size());
            assertNotNull(zip.getEntry("frame-timestamps.json"));
        }
        android.util.Log.i("SplatFrameStageAudit", "fixture=" + fixture + " selected=" + result.selected +
            " decoded=" + result.candidates + " scoringSeconds=" + result.scoringSeconds +
            " exportSeconds=" + result.exportSeconds + " bytes=" + output.length());
    }

    @Test public void rejectsInvalidSourceAndCancelsWithoutWriting() throws Exception {
        File source = File.createTempFile("not_video_", ".mp4", files());
        File output = File.createTempFile("frame_test_", ".zip", files());
        try {
            assertThrows(CancellationException.class, () -> NativeVideoFrameStage.build(source, output, 20,
                new AtomicBoolean(true), (phase, percent) -> {}));
            assertEquals(0, output.length());
            assertThrows(IOException.class, () -> NativeVideoFrameStage.build(source, output, 20,
                new AtomicBoolean(), (phase, percent) -> {}));
            assertEquals(0, output.length());
            assertThrows(IOException.class, () -> NativeVideoFrameStage.build(source, source, 20,
                new AtomicBoolean(), (phase, percent) -> {}));
        } finally {
            source.delete();
            output.delete();
        }
    }
}
