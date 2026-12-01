package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test

class RoomPreviewGeometryTest {
    @Test fun snapshotMatchesTheExistingXyzRgbaConsumer() {
        val fusion = RoomVoxelFusion()
        assertNull(fusion.snapshot())
        fusion.integrate(listOf(
            PreviewSample(-0.01f, 0f, -2.01f, 0xff0000, 1f),
            PreviewSample(-0.02f, 0f, -2.02f, 0x0000ff, 1f),
            PreviewSample(Float.NaN, 0f, -1f, 0x00ff00, 1f),
            PreviewSample(1f, 0f, -1f, 0x00ff00, 0f),
        ))
        val result = checkNotNull(fusion.snapshot())
        assertEquals(3, result.positions.size)
        assertEquals(4, result.colors.size)
        assertArrayEquals(byteArrayOf(128.toByte(), 0, 128.toByte(), 255.toByte()), result.colors)
        val ui = RoomPreviewCloud.from(result.positions, result.colors)
        assertEquals(1, ui.points.size)
        assertEquals(0xff800080.toInt(), ui.points.single().argb)
        assertEquals(-0.015f, ui.points.single().x, 0.001f)
    }

    @Test fun outputBoundPreservesObservationsInOlderRegions() {
        val fusion = RoomVoxelFusion(maxCells = 16)
        fusion.integrate((0..90).map { PreviewSample(-4f + it * 0.1f, 0.04f, -1.8f, 0x112233, 2f) })
        assertTrue(fusion.size > 0.05f)
        val cloud = checkNotNull(fusion.snapshot())
        val x = cloud.positions.filterIndexed { i, _ -> i % 3 == 0 }
        assertTrue(x.size <= 16)
        assertTrue(x.any { it < -3f } && x.any { it > 4f })
        val limited = checkNotNull(fusion.snapshot(maximum = 5))
        assertEquals(15, limited.positions.size)
        assertEquals(20, limited.colors.size)
    }

    @Test fun bufferHasOneNormalPerPointWhenNeighborsDefineASurface() {
        val fusion = RoomVoxelFusion(initialSize = 0.1f)
        fusion.integrate((-2..2).flatMap { y -> (-2..2).map { x ->
            PreviewSample(x * 0.1f + 0.03f, y * 0.1f + 0.03f, -1.95f, 0x123456, 1f)
        } })
        val result = checkNotNull(fusion.snapshot())
        assertEquals(25 * 3, result.normals.size)
        assertEquals(0.1f, result.voxelSize, 0.001f)
        result.normals.toList().chunked(3).forEach { (x, y, z) ->
            assertEquals(0f, x, 0.001f); assertEquals(0f, y, 0.001f); assertEquals(1f, z, 0.001f)
        }
    }

}
