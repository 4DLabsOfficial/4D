package com.guanzhen.splatcapture;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.Random;
import org.junit.Before;
import org.junit.Test;

public final class VisualGuidanceEngineTest {
    private static final int WIDTH = 96;
    private static final int HEIGHT = 72;
    private VisualGuidanceEngine engine;
    private byte[] scene;

    @Before
    public void setUp() {
        engine = new VisualGuidanceEngine();
        scene = texturedScene(7L);
    }

    @Test
    public void stationaryDuplicateDoesNotIncreaseEffectiveViews() {
        VisualGuidanceEngine.Result first = analyze(1_000_000_000L, true, scene, 0.0f);
        VisualGuidanceEngine.Result duplicate = analyze(2_000_000_000L, true, scene, 0.0f);

        assertTrue(first.acceptedView());
        assertFalse(duplicate.acceptedView());
        assertEquals(1, duplicate.effectiveViews());
        assertTrue(duplicate.message().contains("Overwrite"));
    }

    @Test
    public void overlappingTranslatedViewsBecomeGreen() {
        VisualGuidanceEngine.Result result = analyze(1_000_000_000L, true, scene, 0.0f);
        for (int index = 1; index <= 5; index += 1) {
            result = analyze(
                (index + 1L) * 1_000_000_000L,
                true,
                shifted(scene, index * 2, 0),
                0.0f
            );
        }

        assertTrue(result.effectiveViews() >= 4);
        assertTrue(result.expectedOverlapPercent() >= 58);
        assertTrue(result.goodFeatures() > 0);
        assertTrue(result.sceneCoveragePercent() > 0);
    }

    @Test
    public void unrelatedFrameIsRejectedForLowOverlap() {
        analyze(1_000_000_000L, true, scene, 0.0f);
        VisualGuidanceEngine.Result result = analyze(
            2_000_000_000L,
            true,
            texturedScene(99L),
            0.0f
        );

        assertFalse(result.acceptedView());
        assertEquals(VisualGuidanceEngine.Tone.WARNING, result.tone());
    }

    @Test
    public void flatFrameCannotBecomeReady() {
        byte[] flat = new byte[WIDTH * HEIGHT];
        java.util.Arrays.fill(flat, (byte) 128);
        VisualGuidanceEngine.Result result = analyze(1_000_000_000L, false, flat, 0.0f);

        assertFalse(result.acceptedView());
        assertEquals(VisualGuidanceEngine.Tone.WARNING, result.tone());
        assertEquals(0, result.visibleFeatures());
    }

    @Test
    public void fastRotationIsRejected() {
        analyze(1_000_000_000L, true, scene, 0.0f);
        VisualGuidanceEngine.Result result = analyze(
            2_000_000_000L,
            true,
            shifted(scene, 2, 0),
            120.0f
        );

        assertFalse(result.acceptedView());
        assertEquals(VisualGuidanceEngine.Tone.WARNING, result.tone());
        assertTrue(result.message().contains("It’s moving too fast."));
    }

    private VisualGuidanceEngine.Result analyze(long timestamp, boolean recording, byte[] pixels, float gyro) {
        return engine.analyze(
            timestamp,
            recording,
            new VisualGuidanceEngine.LumaFrame(WIDTH, HEIGHT, pixels),
            gyro
        );
    }

    private static byte[] texturedScene(long seed) {
        byte[] pixels = new byte[WIDTH * HEIGHT];
        Random random = new Random(seed);
        for (int y = 0; y < HEIGHT; y += 1) {
            for (int x = 0; x < WIDTH; x += 1) {
                pixels[y * WIDTH + x] = (byte) (45 + random.nextInt(171));
            }
        }
        return pixels;
    }

    private static byte[] shifted(byte[] source, int dx, int dy) {
        byte[] shifted = new byte[source.length];
        for (int y = 0; y < HEIGHT; y += 1) {
            for (int x = 0; x < WIDTH; x += 1) {
                int sourceX = x - dx;
                int sourceY = y - dy;
                shifted[y * WIDTH + x] = sourceX >= 0 && sourceX < WIDTH && sourceY >= 0 && sourceY < HEIGHT
                    ? source[sourceY * WIDTH + sourceX]
                    : (byte) 128;
            }
        }
        return shifted;
    }
}
