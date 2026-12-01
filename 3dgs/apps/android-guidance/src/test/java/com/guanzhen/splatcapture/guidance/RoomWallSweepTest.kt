package com.guanzhen.splatcapture.guidance

import kotlin.math.PI
import org.junit.Assert.*
import org.junit.Test

class RoomWallSweepTest {
    @Test fun offCameraTargetsStillMoveWithPitch() {
        val identity = FloatArray(16).also { m -> for (i in 0..3) m[i * 5] = 1f }
        val narrow = FloatArray(16).also { m -> m[0] = 1.2f; m[5] = 2.8f; m[11] = -1f }
        val aim = RoomWallSweep.Aim(0.0, PI / 4)
        val tenDegrees = PI / 18
        // Both poses used to draw the same fixed edge marker on a landscape preview.
        assertNull(RoomGuideProjection.direction(aim.direction(), identity, narrow))
        assertNull(RoomGuideProjection.direction(RoomWallSweep.Aim(0.0, PI / 4 - tenDegrees).direction(), identity, narrow))
        val atLevel = aim.screenTarget(0.0, 0.0)
        val tilted = aim.screenTarget(0.0, tenDegrees)
        assertEquals(.5f, atLevel.first, 0f)
        assertEquals(.5f, tilted.first, 0f)
        assertTrue(tilted.second > atLevel.second + .03f)
        assertTrue(tilted.second < .5f)
        assertEquals(.5f, aim.screenTarget(0.0, PI / 4).second, 0f)
        assertTrue(aim.screenTarget(0.0, PI / 2).second > .5f)
    }

    @Test fun wallCueMovesInBothDirectionsWithoutFakeTargetHits() {
        val guide = RoomGuideWorkflow(wallGuide = true)
        guide.begin(yaw = 0.0)
        assertNull(guide.wallScreenTarget())
        guide.advance()
        guide.advance()
        fun sample(time: Long, degrees: Double, height: Double = 0.0, reliable: Boolean = true) {
            guide.observe(0.0, degrees * PI / 180, time * 1_000_000_000L, reliable, true,
                RoomGuideWorkflow.Position(0.0, height, 0.0))
        }
        sample(1, 0.0)
        val top = requireNotNull(guide.wallScreenTarget()).second
        sample(2, 0.0, .16)
        assertEquals(top, guide.wallScreenTarget()!!.second, 0f)
        sample(3, 12.0, .16)
        val raised = requireNotNull(guide.wallScreenTarget()).second
        assertTrue(raised > top)
        assertEquals(RoomWallSweep.Arrow.UP, guide.arrow)
        sample(4, 30.0, .16, reliable = false)
        assertEquals(raised, guide.wallScreenTarget()!!.second, 0f)
        assertEquals(RoomWallSweep.Step.LOOK_UP, guide.wallSweep.step)
        sample(5, 45.0, .16)
        assertEquals(RoomWallSweep.Step.LOOK_LEVEL, guide.wallSweep.step)
        val bottom = requireNotNull(guide.wallScreenTarget()).second
        assertTrue(bottom > .5f)
        assertEquals(RoomWallSweep.Arrow.DOWN, guide.arrow)
        sample(6, 30.0, .16)
        assertTrue(guide.wallScreenTarget()!!.second < bottom)
        assertTrue(guide.wallScreenTarget()!!.second > .5f)
        assertEquals(0, guide.wallSweep.sweeps)
    }

    @Test fun orderedVerticalTargetsRequireLateralMotionBeforeAnotherSweep() {
        val w = RoomGuideWorkflow(wallGuide = true)
        w.begin(yaw = 0.0)
        w.advance()
        assertEquals(RoomGuideWorkflow.Stage.MIDDLE, w.stage)
        w.observe(0.0, 0.0, 1, true, true)
        assertNull(w.targetDirection())
        w.advance()
        assertEquals(RoomGuideWorkflow.Stage.MIDDLE, w.stage)
        fun pose(s: Long, pitch: Double, x: Double = 0.0, z: Double = 0.0) =
            w.observe(0.0, pitch, s * 1_000_000_000, true, true, RoomGuideWorkflow.Position(x, 0.0, z))
        pose(1, 0.0)
        assertEquals(RoomWallSweep.Arrow.UP, w.arrow)
        assertTrue(w.targetDirection()!![1] > 0)
        pose(2, PI/4)
        assertEquals(RoomWallSweep.Arrow.DOWN, w.arrow)
        pose(3, 0.0)
        assertTrue(w.targetDirection()!![1] < 0)
        pose(4, -PI/4)
        assertEquals(1, w.wallSweep.sweeps)
        assertFalse(w.aiming)
        pose(5, -PI/4, x = 0.18, z = 0.3)
        pose(6, -PI/4, x = 0.25, z = 0.55)
        assertFalse(w.aiming)
        pose(7, -PI/4, x = 0.60, z = 0.55)
        assertTrue(w.aiming)
        assertEquals(RoomWallSweep.Step.LOOK_DOWN, w.wallSweep.step)
        assertTrue(w.advance())
        assertEquals(RoomGuideWorkflow.Stage.DETAIL, w.stage)
        assertFalse(w.advance())
    }

    @Test fun badTrackingOrFastMotionDoesNotHitTheTarget() {
        val sweep = RoomWallSweep()
        sweep.confirmPosition()
        val p = RoomGuideWorkflow.Position(0.0,0.0,0.0)
        sweep.observe(0.0,0.0,1_000_000_000,p)
        sweep.observe(0.0,PI/4,1_010_000_000,p)
        assertTrue(sweep.movingTooFast)
        assertEquals(RoomWallSweep.Step.LOOK_UP,sweep.step)
        sweep.suspendTracking()
        assertEquals(RoomWallSweep.Step.LOOK_UP,sweep.step)
        assertEquals(0,sweep.sweeps)
    }
}
