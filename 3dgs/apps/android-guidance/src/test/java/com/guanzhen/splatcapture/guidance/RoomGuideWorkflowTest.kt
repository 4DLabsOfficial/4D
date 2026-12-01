package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test
import kotlin.math.*

class RoomGuideWorkflowTest {
    @Test fun bothRoutesIntroduceEveryStepBeforeCountingObservedPoses() {
        val zero = RoomGuideWorkflow.Position(0.0, 0.0, 0.0)
        for (wallGuide in listOf(true, false)) {
            val route = RoomGuideWorkflow(wallGuide, matchWallPanorama = true, introduceSteps = true)
            route.begin(yaw = 0.0)
            val cues = mutableListOf<RoomGuideMotionCue>()
            var previous: RoomGuideWorkflow.StepIntro? = null
            route.stages.forEachIndexed { index, expected ->
                val intro = requireNotNull(route.stepIntro)
                assertEquals(expected, intro.stage)
                assertEquals(expected, route.stage)
                assertFalse(route.advance())
                assertFalse(route.previous())
                previous?.let(route::finishStepIntro)
                assertEquals(intro, route.stepIntro)
                cues += RoomGuideMotionCue.forIntro(intro.stage, wallGuide)
                route.observe(-route.panoramaStep, 0.0, 1_000_000_000L, true, true, zero)
                assertEquals(0, route.progress.views)
                route.finishStepIntro(intro)
                assertNull(route.stepIntro)
                if (wallGuide && expected == RoomGuideWorkflow.Stage.MIDDLE) {
                    assertTrue(route.advance()) // Confirming position is not a new stage.
                    assertNull(route.stepIntro)
                    route.observe(0.0, 0.0, 2_000_000_000L, true, true, zero)
                    assertEquals(RoomWallSweep.Step.LOOK_UP, route.wallSweep.step)
                }
                assertEquals(index < route.stages.lastIndex, route.advance())
                previous = intro
            }
            val expected = if (wallGuide) listOf(RoomGuideMotionCue.PAN_DEMO, RoomGuideMotionCue.STATION_DEMO,
                RoomGuideMotionCue.DETAIL_DEMO) else listOf(RoomGuideMotionCue.PAN_DEMO, RoomGuideMotionCue.EYE_LEVEL_WALK,
                RoomGuideMotionCue.HIGH_WALK, RoomGuideMotionCue.LOW_WALK, RoomGuideMotionCue.DETAIL_DEMO)
            assertEquals(expected, cues)
        }
    }

    @Test fun panoramaStartsFromTheFirstTrackedPoseAfterItsDemo() {
        val route = RoomGuideWorkflow(matchWallPanorama = true, introduceSteps = true)
        val zero = RoomGuideWorkflow.Position(0.0, 0.0, 0.0)
        route.begin(yaw = 0.0)
        val initial = requireNotNull(route.stepIntro)
        route.observe(0.7, 0.0, 1_000_000_000L, true, true, zero)
        assertNull(route.targetDirection())
        route.finishStepIntro(initial)
        route.observe(0.9, 0.0, 2_000_000_000L, true, true, zero)
        assertEquals(0, route.covered)
        route.observe(0.9 - route.panoramaStep, 0.0, 3_000_000_000L, true, true, zero)
        assertEquals(1, route.covered)
        assertTrue(route.advance())
        route.finishStepIntro(requireNotNull(route.stepIntro))
        assertTrue(route.previous())
        assertEquals(RoomGuideWorkflow.Stage.PANORAMA, route.stepIntro?.stage)
        route.reset()
        assertNull(route.stepIntro)
    }

    @Test fun illustrationsFollowOnlyTheCurrentGuideAction() {
        val pan = RoomGuideWorkflow.Stage.PANORAMA
        val middle = RoomGuideWorkflow.Stage.MIDDLE
        val detail = RoomGuideWorkflow.Stage.DETAIL
        val position = RoomWallSweep.Step.POSITION
        val shift = RoomWallSweep.Step.SHIFT
        fun cue(stage: RoomGuideWorkflow.Stage, step: RoomWallSweep.Step = position, sweeps: Int = 0) =
            RoomGuideMotionCue.forStage(true, true, stage, step, sweeps)
        assertEquals(RoomGuideMotionCue.PAN, cue(pan))
        assertEquals(RoomGuideMotionCue.BACK_TO_WALL, cue(middle))
        assertEquals(RoomGuideMotionCue.TILT, cue(middle, RoomWallSweep.Step.LOOK_DOWN))
        assertEquals(RoomGuideMotionCue.SIDE_STEP, cue(middle, shift, 1))
        assertEquals(RoomGuideMotionCue.NEXT_WALL, cue(middle, shift, 3))
        assertEquals(RoomGuideMotionCue.DETAIL, cue(detail))
        assertEquals(RoomGuideMotionCue.PAN, RoomGuideMotionCue.forStage(true, false, pan, position, 0))
        assertNull(RoomGuideMotionCue.forStage(false, false, middle, position, 0))
        assertNull(RoomGuideMotionCue.forStage(false, false, pan, position, 0))
    }

    @Test fun stageRoutesSharePanoramaTargetsAndKeepSeparateFollowUpPasses() {
        val wall = RoomGuideWorkflow(wallGuide = true)
        val layered = RoomGuideWorkflow(matchWallPanorama = true)
        val legacy = RoomGuideWorkflow()
        for (route in listOf(wall, layered, legacy)) route.begin(horizontalFov = PI / 3, yaw = 0.2)
        assertFalse(legacy.styledReticle)
        val stationary = RoomGuideWorkflow.Position(0.0, 0.0, 0.0)
        for (view in 1..wall.panoramaTargetCount) {
            assertTrue(wall.styledReticle && layered.styledReticle)
            assertArrayEquals(wall.targetDirection(), layered.targetDirection(), 0f)
            assertEquals(wall.arrow, layered.arrow)
            for (route in listOf(wall, layered)) {
                route.observe(0.2 - view * wall.panoramaStep, 0.0, view * 1_000_000_000L, true, true, stationary)
            }
            assertEquals(view, wall.covered)
            assertEquals(wall.covered, layered.covered)
        }
        assertEquals(listOf(RoomGuideWorkflow.Stage.PANORAMA, RoomGuideWorkflow.Stage.MIDDLE, RoomGuideWorkflow.Stage.DETAIL), wall.stages)
        assertEquals(RoomGuideWorkflow.Stage.entries.toList(), layered.stages)
        assertTrue(wall.advance()); assertTrue(layered.advance())
        assertTrue(wall.styledReticle); assertFalse(layered.styledReticle)
        assertTrue(wall.advance()); assertEquals(RoomGuideWorkflow.Stage.MIDDLE, wall.stage)
        assertTrue(layered.advance()); assertEquals(RoomGuideWorkflow.Stage.HIGH, layered.stage)
        assertTrue(layered.advance()); assertEquals(RoomGuideWorkflow.Stage.LOW, layered.stage)
    }

    @Test fun instructionsMatchRevisedIndoorGuideAtAllEntryPoints() {
        assertEquals(5, RoomGuideInstructions.hints.size)
        assertEquals(5, RoomGuideInstructions.details.size)
        RoomGuideWorkflow.Stage.entries.forEach { stage ->
            assertEquals(RoomGuideInstructions.hints[stage.ordinal], stage.instruction)
            assertTrue(RoomGuideInstructions.helpText.contains(RoomGuideInstructions.details[stage.ordinal]))
        }
        assertTrue(RoomGuideWorkflow.Stage.HIGH.instruction.contains("down about 45"))
        assertTrue(RoomGuideWorkflow.Stage.MIDDLE.instruction.contains("chest height"))
        assertTrue(RoomGuideWorkflow.Stage.LOW.instruction.contains("knee height"))
        assertTrue(RoomGuideWorkflow.Stage.LOW.instruction.contains("up about 45"))
        assertTrue(RoomGuideInstructions.helpText.contains("does not replace translated views"))
        assertTrue(RoomGuideInstructions.helpText.contains("doorway"))
        assertTrue(RoomGuideInstructions.helpText.contains("do not prove complete surface coverage"))
    }
    private val guide = RoomGuideWorkflow()
    private fun sample(yaw: Double = 0.0, pitch: Double = 0.0, time: Long = 1_000_000_000,
        tracking: Boolean = true, recording: Boolean = true,
        x: Double = 0.0, y: Double = 0.0, z: Double = 0.0) = guide.observe(yaw, pitch, time, tracking, recording,
            RoomGuideWorkflow.Position(x, y, z))

    @Test fun previewOrInvalidTrackingNeverFills() {
        sample(); assertEquals(0, guide.covered)
        guide.begin(); sample(recording = false); sample(tracking = false)
        assertEquals(0, guide.covered); assertNull(guide.targetDirection())
    }
    @Test fun sampleMustBeNewAndRecorded() {
        guide.begin(); sample(); sample(-guide.panoramaStep)
        sample(-guide.panoramaStep, time = 2_000_000_000, recording = false)
        assertEquals(0, guide.covered)
        sample(-guide.panoramaStep, time = 2_000_000_000)
        assertEquals(1, guide.covered)
    }
    @Test fun oneOutstandingTargetStaysFixedUntilItIsHit() {
        guide.begin(yaw = 0.0)
        val first = guide.targetDirection()!!
        sample(guide.panoramaStep)
        assertEquals(0, guide.covered); assertArrayEquals(first, guide.targetDirection(), 0f)
        sample(-guide.panoramaStep * 2, time = 2_000_000_000)
        assertEquals(0, guide.covered); assertArrayEquals(first, guide.targetDirection(), 0f)
        sample(-guide.panoramaStep, time = 3_000_000_000)
        assertEquals(1, guide.covered); assertEquals(3_000_000_000L, guide.lastTouch)
        assertFalse(first.contentEquals(guide.targetDirection()!!))
    }
    @Test fun ceilingOrSkippedTargetsCannotFillPanorama() {
        guide.begin(); sample()
        sample(guide.step, pitch = PI / 2, time = 2_000_000_000)
        assertEquals(0, guide.covered)
        sample(guide.step * 4, time = 2_010_000_000)
        assertEquals(0, guide.covered)
    }
    @Test fun fullCircleWrapsWithoutDoubleCountingAndKeepsManualNext() {
        guide.begin(yaw = 0.0)
        repeat(guide.panoramaTargetCount) { index -> sample(RoomGuideWorkflow.wrap(-(index + 1) * guide.panoramaStep),
            time = (index + 1) * 1_000_000_000L) }
        assertTrue(guide.complete); assertEquals(guide.panoramaTargetCount, guide.covered)
        sample(time = (guide.panoramaTargetCount + 1) * 1_000_000_000L)
        assertEquals(guide.panoramaTargetCount, guide.covered)
        assertEquals(RoomGuideWorkflow.Stage.PANORAMA, guide.stage)
        assertNull(guide.targetDirection())
        assertEquals("The sweep is complete. Keep your chest on the table and go to the middle.", guide.instruction)
        assertTrue(guide.advance()); assertEquals(RoomGuideWorkflow.Stage.MIDDLE, guide.stage)
        sample(time = (guide.panoramaTargetCount + 2) * 1_000_000_000L)
        assertEquals(RoomGuideWorkflow.Cue.READY, guide.progress.cue)
        assertEquals(1, guide.covered) // No height or pitch change after panorama.
    }
    @Test fun allOtherPassesHidePanoramaRingAndKeepManualSkip() {
        guide.begin(); sample(); assertNotNull(guide.targetDirection())
        for (expected in listOf(RoomGuideWorkflow.Stage.MIDDLE, RoomGuideWorkflow.Stage.HIGH,
            RoomGuideWorkflow.Stage.LOW, RoomGuideWorkflow.Stage.DETAIL)) {
            assertTrue(guide.advance()); assertEquals(expected, guide.stage); assertNull(guide.targetDirection())
            assertEquals(0, guide.covered)
        }
        assertEquals("Detail pass", guide.stage.title)
        assertFalse(guide.advance())
    }
    @Test fun restartClearsOnlyCurrentGuidanceState() {
        guide.begin(); sample(); guide.advance(); guide.begin()
        assertEquals(0, guide.covered); assertEquals(RoomGuideWorkflow.Stage.PANORAMA, guide.stage)
        assertNull(guide.targetDirection()); assertTrue(guide.started)
    }
    @Test fun noAdvancingBeforeActualRecorderStarted() {
        assertFalse(guide.advance()); assertEquals(RoomGuideWorkflow.Stage.PANORAMA, guide.stage)
    }
    @Test fun nanOrDuplicateFrameCannotMoveRing() {
        guide.begin(); sample(Double.NaN); sample(pitch = Double.NaN)
        assertEquals(0, guide.covered)
        sample(); val before = guide.targetDirection()!!
        sample(guide.step); assertArrayEquals(before, guide.targetDirection(), 0f)
    }
    @Test fun panoramaRotationDoesNotRequireTranslation() {
        guide.begin(yaw = 0.0)
        for (i in 1..guide.panoramaTargetCount)
            sample(-i * guide.panoramaStep, time = i * 1_000_000_000L)
        assertEquals(guide.panoramaTargetCount, guide.covered)
        assertTrue(guide.complete); assertNull(guide.targetDirection())
        assertEquals(RoomGuideWorkflow.Cue.PANORAMA_DONE, guide.progress.cue)
        assertEquals(0.0, guide.progress.distance, 0.0)
        assertFalse(guide.progress.returnedToStart)
    }
    @Test fun translationAloneCannotHitPanoramaTarget() {
        guide.begin(yaw = 0.0)
        for (i in 1..8) sample(time = i * 1_000_000_000L, x = i * .2)
        assertEquals(0, guide.covered)
    }
    @Test fun panoramaRequiresVerticalAndHorizontalAlignment() {
        guide.begin(yaw = 0.0)
        sample(-guide.panoramaStep, pitch = .12)
        assertEquals(0, guide.covered)
        sample(-guide.panoramaStep, time = 2_000_000_000)
        assertEquals(1, guide.covered)
    }
    @Test fun panoramaSpacingUsesActualCameraFovAndOtherPassesRemain24() {
        guide.begin(horizontalFov = PI / 2); val wide = guide.panoramaTargetCount
        guide.begin(horizontalFov = PI / 3)
        assertEquals(32, wide); assertEquals(55, guide.panoramaTargetCount)
        assertTrue(guide.advance()); assertEquals(24, guide.progress.sectors.size)
    }
    @Test fun highPassStillRequiresWalking() {
        guide.begin(); guide.calibrateMiddleHeight(0.0); guide.advance(); guide.advance()
        repeat(24) { i -> sample(i * guide.step, pitch = -.25, y = .3,
            time = (i + 1) * 1_000_000_000L) }
        assertEquals(1, guide.covered); assertEquals(RoomGuideWorkflow.Cue.WALK, guide.progress.cue)
    }
    @Test fun heightAndTiltCuesAreActionableAndDoNotShareCoverage() {
        guide.begin(); guide.calibrateMiddleHeight(0.0); guide.advance()
        sample(y = .3); assertEquals(RoomGuideWorkflow.Cue.CHEST, guide.progress.cue)
        sample(y = 0.0, time = 2_000_000_000); assertEquals(1, guide.covered)
        guide.advance(); assertEquals(0, guide.covered)
        sample(y = 0.0, time = 3_000_000_000); assertEquals(RoomGuideWorkflow.Cue.RAISE, guide.progress.cue)
        sample(y = .3, pitch = .2, time = 4_000_000_000); assertEquals(RoomGuideWorkflow.Cue.DOWN, guide.progress.cue)
        sample(y = .3, pitch = -.25, time = 5_000_000_000); assertEquals(1, guide.covered)
        guide.advance(); assertEquals(0, guide.covered)
        sample(time = 6_000_000_000); assertEquals(RoomGuideWorkflow.Cue.LOWER, guide.progress.cue)
        sample(y = -.3, pitch = -.2, time = 7_000_000_000); assertEquals(RoomGuideWorkflow.Cue.UP, guide.progress.cue)
        sample(y = -.3, pitch = .25, time = 8_000_000_000); assertEquals(1, guide.covered)
        assertEquals(0, guide.progressFor(RoomGuideWorkflow.Stage.PANORAMA).directions)
        assertEquals(1, guide.progressFor(RoomGuideWorkflow.Stage.HIGH).directions)
        assertEquals(1, guide.progressFor(RoomGuideWorkflow.Stage.MIDDLE).directions)
        assertEquals(1, guide.progressFor(RoomGuideWorkflow.Stage.LOW).directions)
    }
    @Test fun calibrationIsAtStartAndDoesNotDriftToNewHeight() {
        guide.begin(); guide.calibrateMiddleHeight(1.5); guide.calibrateMiddleHeight(1.8); guide.advance(); guide.advance()
        sample(y = 1.8, pitch = -.2)
        assertEquals(1, guide.covered); assertEquals(.3, guide.progress.heightDelta!!, 1e-8)
    }
    @Test fun continuousTranslatedCircleHintsLoopButDoesNotAdvance() {
        guide.begin(); guide.calibrateMiddleHeight(0.0); guide.advance()
        repeat(25) { i -> sample(i * guide.step,
            time = (i + 1) * 1_000_000_000L, x = cos(i * guide.step), z = sin(i * guide.step)) }
        assertEquals(24, guide.covered); assertTrue(guide.progress.returnedToStart)
        assertEquals(RoomGuideWorkflow.Cue.LOOP, guide.progress.cue)
        assertEquals(RoomGuideWorkflow.Stage.MIDDLE, guide.stage)
        assertEquals(0, guide.progressFor(RoomGuideWorkflow.Stage.HIGH).directions)
    }
    @Test fun previousRetainsDirectionsButNeverInventsACompletedLayer() {
        guide.begin(yaw = 0.0); sample(-guide.panoramaStep); guide.advance(); guide.advance()
        assertTrue(guide.previous()); assertEquals(RoomGuideWorkflow.Stage.MIDDLE, guide.stage); assertEquals(0, guide.covered)
        assertTrue(guide.previous()); assertEquals(1, guide.covered); assertFalse(guide.previous())
        guide.begin(); assertEquals(0, guide.covered)
        assertTrue(RoomGuideWorkflow.Stage.entries.all { guide.progressFor(it).directions == 0 })
    }
    @Test fun invalidCoordinatesAndFastMotionOrLongGapGiveNoCredit() {
        guide.begin(); guide.calibrateMiddleHeight(0.0); guide.advance(); guide.advance()
        sample(x = Double.NaN); assertEquals(0, guide.covered)
        sample(y = .3, pitch = -.25); sample(guide.step, y = .3, pitch = -.25, time = 1_010_000_000, x = .9)
        assertEquals(1, guide.covered); assertEquals(RoomGuideWorkflow.Cue.SLOW, guide.progress.cue)
        sample(guide.step * 2, y = .3, pitch = -.25, time = 5_000_000_000, x = 5.0)
        assertEquals(1, guide.covered); assertEquals(RoomGuideWorkflow.Cue.TRACKING, guide.progress.cue)
        assertEquals(0.0, guide.progress.distance, 0.0)
    }
    @Test fun trackingLossFreezesMasksAndClearsContinuousLoopSpan() {
        guide.begin(); guide.calibrateMiddleHeight(0.0); guide.advance(); guide.advance()
        sample(y = .3, pitch = -.25); sample(guide.step, y = .3, pitch = -.25, time = 2_000_000_000, x = .3)
        assertTrue(guide.progress.distance > 0)
        sample(guide.step * 2, time = 3_000_000_000, tracking = false, x = .6)
        assertEquals(2, guide.covered); assertEquals(0.0, guide.progress.distance, 0.0)
        assertFalse(guide.progress.returnedToStart)
    }

    private fun identity() = FloatArray(16) { if (it % 5 == 0) 1f else 0f }
    private fun projection() = FloatArray(16).apply { this[0] = 1f; this[5] = 1f; this[10] = -1f; this[11] = -1f }
    @Test fun forwardDirectionIsAtDisplayCenter() {
        assertEquals(0.5f to 0.5f, RoomGuideProjection.direction(floatArrayOf(0f, 0f, -1f), identity(), projection()))
    }
    @Test fun screenYIsDownAndScreenXIsRight() {
        val point = RoomGuideProjection.direction(floatArrayOf(0.5f, 0.5f, -1f), identity(), projection())!!
        assertEquals(0.75f, point.first, 1e-6f); assertEquals(0.25f, point.second, 1e-6f)
    }
    @Test fun directionProjectionIsTranslationInvariant() {
        val moved = identity().apply { this[12] = 20f; this[13] = 30f; this[14] = 40f }
        assertEquals(0.5f to 0.5f, RoomGuideProjection.direction(floatArrayOf(0f, 0f, -1f), moved, projection()))
    }
    @Test fun displayRotationUsesMatricesNotHardcodedPortrait() {
        val rotated = identity().apply { this[0] = 0f; this[1] = -1f; this[4] = 1f; this[5] = 0f }
        val point = RoomGuideProjection.direction(floatArrayOf(0.5f, 0f, -1f), rotated, projection())!!
        assertEquals(0.5f, point.first, 1e-6f); assertEquals(0.75f, point.second, 1e-6f)
    }
    @Test fun behindCameraMalformedAndNonfiniteMatricesRejected() {
        assertNull(RoomGuideProjection.direction(floatArrayOf(0f, 0f, 1f), identity(), projection()))
        assertNull(RoomGuideProjection.direction(floatArrayOf(0f), identity(), projection()))
        assertNull(RoomGuideProjection.direction(floatArrayOf(0f, 0f, -1f), identity().apply { this[4] = Float.NaN }, projection()))
    }
    @Test fun voxelColorsAreUnsignedRgbaAndPositionsAreReal() {
        val cloud = RoomPreviewCloud.from(floatArrayOf(1f, 2f, 3f), byteArrayOf(255.toByte(), 128.toByte(), 7, 255.toByte()))
        assertEquals(RoomPreviewPoint(1f, 2f, 3f, 0xFFFF8007.toInt()), cloud.points.single())
    }
    @Test fun invalidVoxelsAreNotInventedOrFilled() {
        assertEquals(0, RoomPreviewCloud.from(floatArrayOf(0f, 0f, Float.NaN), ByteArray(4) { 255.toByte() }).points.size)
        assertEquals(0, RoomPreviewCloud.from(floatArrayOf(0f, 0f, 0f), ByteArray(4)).points.size)
        assertEquals(0, RoomPreviewCloud.from(floatArrayOf(0f, 0f, 0f), byteArrayOf(1)).points.size)
    }
    @Test fun voxelSnapshotMemoryIsBoundedForLargeRooms() {
        val points = FloatArray(300_000) { it.toFloat() }
        val colors = ByteArray(400_000) { 255.toByte() }
        val cloud = RoomPreviewCloud.from(points, colors)
        assertTrue(cloud.points.size in 1..12_000)
    }
}
