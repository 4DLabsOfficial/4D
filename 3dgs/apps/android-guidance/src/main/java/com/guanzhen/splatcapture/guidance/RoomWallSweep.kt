package com.guanzhen.splatcapture.guidance

import kotlin.math.*

/** A station is an ordered vertical sweep, followed by a real sideways translation. */
internal class RoomWallSweep {
    enum class Step { POSITION, LOOK_UP, LOOK_LEVEL, LOOK_DOWN, SHIFT }
    enum class Arrow { LEFT, RIGHT, UP, DOWN }
    data class Aim(val yaw: Double, val pitch: Double) {
        fun direction() = floatArrayOf((-sin(yaw)*cos(pitch)).toFloat(), sin(pitch).toFloat(), (-cos(yaw)*cos(pitch)).toFloat())

        /** A bounded screen-space cue stays responsive even when the target is outside the camera frustum. */
        fun screenTarget(yaw: Double, pitch: Double): Pair<Float, Float> {
            val horizontal = RoomGuideWorkflow.wrap(yaw - this.yaw)
            val vertical = this.pitch - pitch
            return (0.5 + 0.38 * tanh(horizontal / (PI / 4))).toFloat() to
                (0.5 - 0.34 * tanh(vertical / (PI / 4))).toFloat()
        }

        fun arrow(yaw: Double, pitch: Double): Arrow? {
            val dx = RoomGuideWorkflow.wrap(yaw - this.yaw)
            val dy = this.pitch - pitch
            if (max(abs(dx), abs(dy)) < 0.055) return null
            return if (abs(dx) >= abs(dy)) if (dx > 0) Arrow.RIGHT else Arrow.LEFT
                else if (dy > 0) Arrow.UP else Arrow.DOWN
        }
    }
    private data class Pose(val position: RoomGuideWorkflow.Position, val yaw: Double, val pitch: Double, val time: Long)
    private var previous: Pose? = null
    private var shiftOrigin: Pose? = null
    private var stationYaw: Double? = null
    private var downward = true
    private var ready = false
    var step = Step.POSITION; private set
    var sweeps = 0; private set
    var lastTouch = -1L; private set
    var movingTooFast = false; private set
    val awaitingPosition: Boolean get() = !ready
    val aim: Aim? get() = stationYaw?.let { yaw ->
        val pitch = when (step) { Step.LOOK_UP -> LIMIT; Step.LOOK_LEVEL -> 0.0; Step.LOOK_DOWN -> -LIMIT; else -> return null }
        Aim(yaw, pitch)
    }

    fun reset() {
        previous = null; shiftOrigin = null; stationYaw = null; ready = false; downward = true
        step = Step.POSITION; sweeps = 0; lastTouch = -1; movingTooFast = false
    }
    fun confirmPosition() { ready = true }
    fun suspendTracking() { previous = null; shiftOrigin = null; movingTooFast = false }

    fun observe(yaw: Double, pitch: Double, time: Long, position: RoomGuideWorkflow.Position) {
        if (!ready || !yaw.isFinite() || !pitch.isFinite() || !position.finite()) return
        val next = Pose(position, yaw, pitch, time)
        val last = previous
        if (last != null && time <= last.time) return
        previous = next
        movingTooFast = false
        if (last != null) {
            val dt = (time - last.time) / 1e9
            if (dt > 1.5 || next.position.distance(last.position) > max(0.8, dt * 2.0)) {
                shiftOrigin = null
                return
            }
            movingTooFast = abs(RoomGuideWorkflow.wrap(yaw - last.yaw)) / dt > 1.4 ||
                abs(pitch - last.pitch) / dt > 1.4 || position.planar(last.position) / dt > 1.6
            if (movingTooFast) return
        }
        if (step == Step.POSITION) {
            stationYaw = yaw; step = Step.LOOK_UP
        }
        if (step == Step.SHIFT) {
            val origin = shiftOrigin ?: next.also { shiftOrigin = it }
            val side = (position.x-origin.position.x)*cos(origin.yaw) - (position.z-origin.position.z)*sin(origin.yaw)
            val corner = abs(RoomGuideWorkflow.wrap(yaw - origin.yaw)) >= PI / 3 && position.planar(origin.position) >= 0.42
            if (abs(side) >= 0.55 || corner) {
                stationYaw = yaw; shiftOrigin = null; downward = !downward
                step = if (downward) Step.LOOK_UP else Step.LOOK_DOWN
            }
            return
        }
        val target = aim ?: return
        val angularAgreement = sin(pitch)*sin(target.pitch) + cos(pitch)*cos(target.pitch)*cos(yaw-target.yaw)
        if (angularAgreement < cos(PI / 24)) return
        lastTouch = time
        step = when (step) {
            Step.LOOK_UP -> if (downward) Step.LOOK_LEVEL else Step.SHIFT
            Step.LOOK_LEVEL -> if (downward) Step.LOOK_DOWN else Step.LOOK_UP
            Step.LOOK_DOWN -> if (downward) Step.SHIFT else Step.LOOK_LEVEL
            else -> return
        }
        if (step == Step.SHIFT) { sweeps++; shiftOrigin = next.copy(yaw = target.yaw) }
    }

    companion object { private const val LIMIT = PI / 4 }
}
