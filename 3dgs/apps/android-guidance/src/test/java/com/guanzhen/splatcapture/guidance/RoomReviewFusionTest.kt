package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test

class RoomReviewFusionTest {
    private fun camera(x: Float, z: Float = 0f) = PreviewPose(floatArrayOf(
        1f, 0f, 0f, 0f, 0f, 1f, 0f, 0f, 0f, 0f, 1f, 0f, x, 0f, z, 1f
    ))

    @Test fun reviewKeepsRealVoxelsBeyondTheLiveBudget() {
        val fusion = RoomDenseVoxelFusion(RoomReviewBudget.REVIEW_VOXEL_METRES, RoomReviewBudget.REVIEW_CELLS)
        val pose = camera(0f)
        for (start in 0 until 1_060_000 step 20_000) {
            val points = List(20_000) { offset ->
                val i = start + offset
                PreviewSample((i % 1060) * 0.021f, (i / 1060) * 0.021f, -2f, 0x123456, 0.42f)
            }
            fusion.integrate(points, pose)
        }
        val live = fusion.snapshot(RoomReviewBudget.DENSE_LIVE_POINTS)!!
        val review = fusion.snapshot(RoomReviewBudget.REVIEW_POINTS, includeCoverage = true)!!
        assertEquals(100_000 * 3, live.positions.size)
        val drawable = RoomPreviewCloud.from(live.positions, live.colors, 100_000).prepareDrawing()
        assertEquals(100_000, drawable.drawingGroups.values.sumOf { it.size })
        assertNull(live.covered)
        assertEquals(1_000_000 * 3, review.positions.size)
        assertEquals(1_000_000 * 4, review.colors.size)
        assertEquals(1_000_000, review.covered!!.size)
        assertTrue(review.covered.all { it == 0.toByte() })
        assertArrayEquals(byteArrayOf(0x12, 0x34, 0x56, -1), review.colors.copyOf(4))
    }

    @Test fun greenRequiresADifferentCameraPositionAndViewAngle() {
        val fusion = RoomDenseVoxelFusion(0.025f, 10_000)
        val p = listOf(PreviewSample(0.01f, 0f, -2f, 0xffffff, 0.42f))
        repeat(10) { fusion.integrate(p, camera(0f)) }
        fusion.integrate(p, camera(0f, 1f))
        assertEquals(0, fusion.snapshot(10, includeCoverage = true)!!.covered!!.single().toInt())
        fusion.integrate(p, camera(0.7f))
        assertEquals(1, fusion.snapshot(10, includeCoverage = true)!!.covered!!.single().toInt())
    }

    @Test fun coarseningPreservesEarlierRoomsAndKeepsThePointBudget() {
        val fusion = RoomDenseVoxelFusion(0.020f, 300)
        val pose = camera(0f)
        for (offset in listOf(0f, 6f)) {
            fusion.integrate(List(210) { i ->
                PreviewSample(offset + (i % 15) * .021f, (i / 15) * .021f, -2f, 0x123456, 0.42f)
            }, pose)
        }
        val view = fusion.snapshot(500, includeCoverage = true)!!
        val x = view.positions.filterIndexed { i, _ -> i % 3 == 0 }
        assertTrue(x.size in 150..300)
        assertTrue(view.voxelSize > .020f)
        assertTrue(x.count { it < 1f } > 50)
        assertTrue(x.count { it > 6f } > 50)
        assertTrue(view.covered!!.all { it == 0.toByte() })
    }

    @Test fun pathDoesNotInventConnectionsAcrossTrackingGapsOrJumps() {
        val path = RoomReviewPath()
        path.add(camera(0f), 0L)
        path.add(camera(0.02f), 200_000_000L)
        path.add(camera(0.3f), 800_000_000L)
        path.add(camera(4f), 1_600_000_000L)
        path.add(camera(4.3f), 6_000_000_000L)
        assertArrayEquals(floatArrayOf(0f, 0f, 0f, 0.3f, 0f, 0f), path.segments(), 1e-6f)
    }
}
