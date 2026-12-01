package com.guanzhen.splatcapture.guidance

import androidx.compose.runtime.*
import com.google.ar.core.*
import kotlin.math.*

/** One consumer of the existing shared session, never a second camera/VIO owner. */
internal class RoomGuideTracker(wallGuide: Boolean = false, matchWallPanorama: Boolean = false) {
    val workflow = RoomGuideWorkflow(wallGuide, matchWallPanorama, introduceSteps = matchWallPanorama)
    var stepIntro by mutableStateOf<RoomGuideWorkflow.StepIntro?>(null); private set
    var wallStep by mutableStateOf(RoomWallSweep.Step.POSITION); private set
    var arrow by mutableStateOf<RoomWallSweep.Arrow?>(null); private set
    var aiming by mutableStateOf(false); private set
    var sweeps by mutableIntStateOf(0); private set
    var stage by mutableStateOf(workflow.stage); private set
    var target by mutableStateOf<Pair<Float, Float>?>(null); private set
    var reliable by mutableStateOf(false); private set
    var touching by mutableStateOf(false); private set
    var warning by mutableStateOf<String?>(null); private set
    var covered by mutableIntStateOf(0); private set
    var progress by mutableStateOf(workflow.progress); private set
    val instruction: String get() = workflow.instruction
    private var lastSession: Session? = null
    private var lastCameraPose: Pose? = null
    private var lastHorizontalFov = PI / 2
    private var anchor: Anchor? = null
    private var retiredAnchor: Anchor? = null
    private var pendingOrigin: Pose? = null
    private var lastTimestamp = 0L
    private var lastFrameAt = 0L
    val canStart: Boolean get() = reliable && lastFrameAt > 0 &&
        android.os.SystemClock.elapsedRealtime() - lastFrameAt < 800
    private val view = FloatArray(16)
    private val projection = FloatArray(16)

    fun begin() {
        retireAnchor()
        val forward = lastCameraPose?.rotateVector(floatArrayOf(0f, 0f, -1f))
        val yaw = forward?.let { atan2(-it[0].toDouble(), -it[2].toDouble()) }
        workflow.begin(lastHorizontalFov, yaw); stage = workflow.stage; covered = 0; target = null; touching = false; lastTimestamp = 0
        // Calibrate at the actual Start tap, not later after the user raises the phone.
        pendingOrigin = lastCameraPose
        if (pendingOrigin != null) workflow.calibrateMiddleHeight(0.0)
        progress = workflow.progress
        syncAim()
    }
    private fun syncAim() {
        wallStep = workflow.wallSweep.step; arrow = workflow.arrow; aiming = workflow.aiming
        sweeps = workflow.wallSweep.sweeps
        stepIntro = workflow.stepIntro
    }
    fun finishStepIntro(intro: RoomGuideWorkflow.StepIntro) {
        workflow.finishStepIntro(intro)
        syncAim()
    }
    fun advance() { workflow.advance(); stage = workflow.stage; target = null; touching = false; covered = workflow.covered; progress = workflow.progress; syncAim() }
    fun previous() { workflow.previous(); stage = workflow.stage; target = null; touching = false; covered = workflow.covered; progress = workflow.progress; syncAim() }
    fun reset() {
        retireAnchor()
        pendingOrigin = null
        workflow.reset(); stage = workflow.stage; target = null; covered = 0
        reliable = false; touching = false; lastFrameAt = 0; lastTimestamp = 0
        progress = workflow.progress
        syncAim()
    }
    private fun retireAnchor() {
        anchor?.let { retiredAnchor = it }
        anchor = null
    }

    fun close() {
        // ARScene owns the native session and may have disposed it before
        // Activity.onDestroy. Only touch native anchors in a live frame callback.
        anchor = null; retiredAnchor = null; pendingOrigin = null
        lastSession = null; lastCameraPose = null
    }

    fun onFrame(session: Session, frame: Frame, recording: Boolean) {
        if (lastSession !== session) {
            close()
            lastSession = session
            lastTimestamp = 0
        }
        retiredAnchor?.let { it.detach() }
        retiredAnchor = null
        if (frame.timestamp <= lastTimestamp || frame.timestamp - lastTimestamp < 70_000_000) return
        lastTimestamp = frame.timestamp
        lastFrameAt = android.os.SystemClock.elapsedRealtime()
        val camera = frame.camera
        reliable = camera.trackingState == TrackingState.TRACKING
        warning = if (reliable) null else when (camera.trackingFailureReason) {
            TrackingFailureReason.INSUFFICIENT_LIGHT -> "Low light. Move towards an area with visible detail."
            TrackingFailureReason.EXCESSIVE_MOTION -> "Move more slowly."
            else -> "Recovering tracking. Move your phone slowly."
        }
        // Keep the last ring in place while dimming; never credit lost tracking.
        if (!reliable) {
            touching = false
            if (recording) { workflow.suspendObservation(); progress = workflow.progress }
            return
        }
        lastCameraPose = camera.displayOrientedPose
        camera.getViewMatrix(view, 0)
        camera.getProjectionMatrix(projection, 0, 0.05f, 100f)
        val scale = abs(projection[0].toDouble())
        if (scale.isFinite() && scale > 0) lastHorizontalFov = 2 * atan(1 / scale)
        if (!recording || !workflow.started) return
        if (anchor == null) {
            val origin = pendingOrigin ?: camera.pose
            anchor = session.createAnchor(Pose.makeTranslation(origin.translation))
            pendingOrigin = null
        }
        if (stepIntro != null) return
        val reference = anchor?.takeIf { it.trackingState == TrackingState.TRACKING }?.pose ?: run {
            reliable = false; touching = false; warning = "Recovering tracking. Move your phone slowly."
            workflow.suspendObservation(); progress = workflow.progress; return
        }
        val local = reference.inverse().compose(camera.displayOrientedPose)
        val forward = local.rotateVector(floatArrayOf(0f, 0f, -1f))
        workflow.observe(atan2(-forward[0].toDouble(), -forward[2].toDouble()),
            asin(forward[1].toDouble().coerceIn(-1.0, 1.0)), frame.timestamp, reliable, recording,
            RoomGuideWorkflow.Position(local.tx().toDouble(), local.ty().toDouble(), local.tz().toDouble()))
        covered = workflow.covered
        syncAim()
        touching = aiming && workflow.activeTouch >= 0 && frame.timestamp - workflow.activeTouch in 0..230_000_000L
        progress = workflow.progress
        target = if (workflow.wallGuide && stage == RoomGuideWorkflow.Stage.MIDDLE) {
            workflow.wallScreenTarget()
        } else {
            workflow.targetDirection()?.let { RoomGuideProjection.direction(reference.rotateVector(it), view, projection) }
        }
    }
}
