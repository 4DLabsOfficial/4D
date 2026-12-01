package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test
import kotlin.math.abs

class RoomMetricGeometryTest {
    private fun frame(time: Long, width: Int = 80, height: Int = 60): PreviewRgbFrame {
        val pose = PreviewPose(floatArrayOf(
            1f, 0f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 0f, 1f
        ))
        return PreviewRgbFrame(time, width, height, PreviewIntrinsics(65f, 65f, width / 2f, height / 2f),
            pose, IntArray(width * height) { 0x1faabe })
    }

    private fun plane(time: Long, z: Float): RoomMetricMap {
        val f = frame(time)
        return RoomMetricMap(RoomDepthInput(f, f.width, f.height), FloatArray(f.width * f.height) { z })
    }

    @Test fun letterboxUsesSameCameraCoordinatesForRgbAndDepth() {
        val fit = RoomDepthInput(frame(1000L, 80, 40), 80, 80)
        assertEquals(1f, fit.scale, 0.001f)
        assertEquals(20f, fit.yPad, 0.001f)
        val depth = FloatArray(6400) { i -> if (i / 80 in 20..59) 2f else 8f }
        val map = RoomMetricMap(fit, depth)
        assertEquals(2f, checkNotNull(map.valueAt(40f, 0f)), 0.001f)
        assertEquals(2f, checkNotNull(map.valueAt(40f, 39f)), 0.001f)
        assertNull(map.valueAt(40f, 40f))
        val tensor = FloatArray(80 * 80 * 3)
        RoomDepthRaster(fit.frame.width, fit.frame.height, fit.width, fit.height)
            .fillRgb(fit.frame.rgb) { index, value -> tensor[index] = value }
        assertEquals((31f / 255 - 0.485f) / 0.229f, tensor[100], 0.001f)
        assertEquals((170f / 255 - 0.456f) / 0.224f, tensor[6500], 0.001f)
        assertEquals((190f / 255 - 0.406f) / 0.225f, tensor[12900], 0.001f)
    }

    @Test fun coldStartCreatesGeometryWithoutMotionOrTrackedFeatures() {
        val result = RoomMetricGeometry().project(plane(1_000_000_000L, 2f))
        assertEquals(0, result.overlapMatches)
        assertTrue(result.points.size > 500)
        assertTrue(result.points.all { it.z == -2f && it.rgb == 0x1faabe })
    }

    @Test fun sameViewportDisagreementDoesNotAddASecondWall() {
        val model = RoomMetricGeometry()
        val initial = model.project(plane(1_000_000_000L, 2f))
        val inconsistent = model.project(plane(2_100_000_000L, 3.8f))
        assertTrue(initial.points.size > 500)
        assertTrue(inconsistent.points.isEmpty())
        val consistent = model.project(plane(3_200_000_000L, 2.06f))
        assertTrue(consistent.points.size > 500)
    }

    @Test fun moderatePredictionBreathingUsesOnlyModelOverlap() {
        val model = RoomMetricGeometry()
        model.project(plane(1_000_000_000L, 2f))
        val overlap = model.project(plane(2_200_000_000L, 2.40f))
        assertTrue(overlap.overlapMatches > 500)
        assertEquals(2f / 2.4f, overlap.scale, 0.001f)
        assertTrue(overlap.points.size > 500)
        assertTrue(overlap.points.all { abs(it.z + 2f) < 0.001f })
    }

    @Test fun densePredictionCreatesMoreThanTwentyThousandSamplesBeforeVoxelFusion() {
        val f = frame(1_000_000_000L, 336, 252)
        val map = RoomMetricMap(RoomDepthInput(f, f.width, f.height), FloatArray(f.width * f.height) { 2f })
        val result = RoomMetricGeometry().project(map)
        val dense = RoomMetricGeometry(denseSampling = true).project(map)
        assertTrue("Sampled only ${result.points.size} points", result.points.size > 20_000)
        assertEquals(result.points.size * 2, dense.points.size)
        assertEquals(dense.points.size, dense.points.map { it.x to it.y }.toSet().size)
        assertTrue(result.points.all { it.z == -2f })
        assertTrue(dense.points.all { it.z == -2f && it.rgb == 0x1faabe })
    }
}
