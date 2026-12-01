package com.guanzhen.splatcapture.guidance

import kotlin.math.*

/** Five-pass room capture. Direction records are NOT a full-room reconstruction score. */
internal class RoomGuideWorkflow(val wallGuide: Boolean = false, private val matchWallPanorama: Boolean = false,
                                 private val introduceSteps: Boolean = false) {
    enum class Stage(val title: String, val instruction: String) {
        PANORAMA("Pan in place", RoomGuideInstructions.hints[0]),
        MIDDLE("Eye-level pass", RoomGuideInstructions.hints[1]),
        HIGH("High pass", RoomGuideInstructions.hints[2]),
        LOW("Low pass", RoomGuideInstructions.hints[3]),
        DETAIL("Detail pass", RoomGuideInstructions.hints[4]),
    }
    enum class Cue { PREPARE, READY, RAISE, LOWER, CHEST, DOWN, UP, CONTEXT, LEVEL, WALK, SLOW, TRACKING, LOOP, PANORAMA_DONE }
    data class Position(val x: Double, val y: Double, val z: Double) {
        fun planar(other: Position) = hypot(x - other.x, z - other.z)
        fun distance(other: Position) = sqrt((x - other.x).pow(2) + (y - other.y).pow(2) + (z - other.z).pow(2))
        fun finite() = x.isFinite() && y.isFinite() && z.isFinite()
    }
    data class Progress(val stage: Stage, val sectors: List<Boolean>, val views: Int, val distance: Double,
        val returnedToStart: Boolean, val cue: Cue, val heightDelta: Double?) {
        val directions: Int get() = sectors.count { it }
    }
    private class Pass(count: Int = SECTOR_COUNT) {
        val seen = BooleanArray(count)
        var views = 0
        var distance = 0.0
        var start: Position? = null
        var last: Position? = null
        var returned = false
    }
    private data class Motion(val position: Position, val yaw: Double, val timestamp: Long)
    data class StepIntro(val stage: Stage, val sequence: Long)
    var stepIntro: StepIntro? = null; private set
    private var introSequence = 0L
    var stage = Stage.PANORAMA; private set
    val stages = if (wallGuide) listOf(Stage.PANORAMA, Stage.MIDDLE, Stage.DETAIL) else Stage.entries.toList()
    val wallSweep = RoomWallSweep()
    private var gazeYaw = 0.0
    private var gazePitch = 0.0
    val aiming: Boolean get() = stage == Stage.PANORAMA || (wallGuide && stage == Stage.MIDDLE && wallSweep.aim != null)
    val activeTouch: Long get() = if (wallGuide && stage == Stage.MIDDLE) wallSweep.lastTouch else lastTouch
    val styledReticle: Boolean get() = wallGuide || (matchWallPanorama && stage == Stage.PANORAMA)
    val arrow: RoomWallSweep.Arrow? get() = if (!styledReticle) null else aim()?.arrow(gazeYaw, gazePitch)
    var started = false; private set
    var panoramaTargetCount = SECTOR_COUNT; private set
    var panoramaStep = PI * 2 / SECTOR_COUNT; private set
    var lastTouch = -1L; private set
    val targetIndex: Int get() = passes[Stage.PANORAMA.ordinal].seen.count { it } + 1
    private val passes = Stage.entries.map { Pass() }.toMutableList()
    private val current: Pass get() = passes[stage.ordinal]
    private var startYaw: Double? = null
    private var middleHeight: Double? = null
    private var lastTimestamp = -1L
    private var motion: Motion? = null
    private var cue = Cue.PREPARE
    private var heightDelta: Double? = null
    val covered: Int get() = current.seen.count { it }
    val complete: Boolean get() = current.seen.all { it }
    val step = PI * 2 / SECTOR_COUNT
    val progress: Progress get() = progressFor(stage)
    fun progressFor(pass: Stage) = passes[pass.ordinal].let {
        Progress(pass, it.seen.toList(), it.views, it.distance, it.returned,
            if (stage == pass) cue else Cue.READY, if (stage == pass) heightDelta else null)
    }
    val instruction: String get() = when (cue) {
        Cue.PREPARE -> RoomGuideInstructions.preparation
        Cue.RAISE -> "Put your cell phone in front of your eyes.45°Keep the furniture and the wall corner visible."
        Cue.LOWER -> "Cell phone down near the knee.45°Be safe."
        Cue.CHEST -> "Back to the beginning of the chest height, look up and walk slowly inside the wall."
        Cue.DOWN -> "The camera is down.45°Keep the furniture and the corner of the wall, not just the ground."
        Cue.UP -> "Camera Up.45°Keep the furniture and the door frames, not just the ceiling."
        Cue.CONTEXT -> "Adjusting angles, with furniture, door frames or wall corners, not just on the ground or ceiling"
        Cue.LEVEL -> "The camera is almost flat, and continues to capture furniture, door frames and wall corners."
        Cue.WALK -> "Walk slowly inside the outer room, from different positions to the same area."
        Cue.SLOW -> "Moving or turning too fast. Slow down."
        Cue.TRACKING -> "Recovering tracking. Point at an area you have already captured."
        Cue.LOOP -> "The floor is back to the starting point, so we can proceed with the omission."
        Cue.PANORAMA_DONE -> "The sweep is complete. Keep your chest on the table and go to the middle."
        Cue.READY -> stage.instruction
    }

    /** Same FOV spacing and ordered single-target policy as the validated ARKit guide. */
    fun begin(horizontalFov: Double = PI / 2, yaw: Double? = null) {
        if (!horizontalFov.isFinite() || (yaw != null && !yaw.isFinite())) return
        reset()
        val spacing = atan(tan(horizontalFov.coerceIn(0.3, 2.6) / 2) * 0.20)
        panoramaTargetCount = (2 * PI / max(0.08, spacing)).roundToInt().coerceIn(16, 72)
        panoramaStep = 2 * PI / panoramaTargetCount
        passes[Stage.PANORAMA.ordinal] = Pass(panoramaTargetCount)
        startYaw = if (introduceSteps) null else yaw
        started = true; cue = Cue.READY
        introduceCurrentStep()
    }
    fun finishStepIntro(intro: StepIntro) {
        if (stepIntro == intro) stepIntro = null
    }
    private fun introduceCurrentStep() {
        if (introduceSteps) stepIntro = StepIntro(stage, ++introSequence)
    }
    fun calibrateMiddleHeight(value: Double) {
        if (started && middleHeight == null && value.isFinite()) middleHeight = value
    }
    fun reset() {
        stage = Stage.PANORAMA; started = false; stepIntro = null
        Stage.entries.forEach { passes[it.ordinal] = Pass() }
        startYaw = null; middleHeight = null; motion = null; lastTimestamp = -1L
        panoramaTargetCount = SECTOR_COUNT; panoramaStep = PI * 2 / SECTOR_COUNT; lastTouch = -1L
        cue = Cue.PREPARE; heightDelta = null
        wallSweep.reset(); gazeYaw = 0.0; gazePitch = 0.0
    }
    fun advance(): Boolean {
        if (!started || stepIntro != null || stage == Stage.DETAIL) return false
        if (wallGuide && stage == Stage.MIDDLE && wallSweep.step == RoomWallSweep.Step.POSITION) {
            wallSweep.confirmPosition(); return true
        }
        stage = stages[stages.indexOf(stage) + 1]
        if (wallGuide && stage == Stage.MIDDLE) wallSweep.reset()
        cue = Cue.READY; motion = null; current.last = null; current.start = null; current.distance = 0.0; current.returned = false
        introduceCurrentStep()
        return true
    }
    fun previous(): Boolean {
        if (!started || stepIntro != null || stage == Stage.PANORAMA) return false
        stage = stages[stages.indexOf(stage) - 1]
        if (wallGuide && stage == Stage.MIDDLE) wallSweep.reset()
        cue = Cue.READY; motion = null; current.last = null; current.start = null; current.distance = 0.0; current.returned = false
        introduceCurrentStep()
        return true
    }
    fun suspendObservation() {
        if (wallGuide && stage == Stage.MIDDLE) wallSweep.suspendTracking()
        motion = null; current.last = null; current.start = null; current.distance = 0.0; current.returned = false
        cue = Cue.TRACKING
    }
    /** Motion, height and pitch gate only the guide's records. They NEVER discard video frames. */
    fun observe(yaw: Double, pitch: Double, timestamp: Long, tracking: Boolean, recording: Boolean,
        position: Position = Position(0.0, 0.0, 0.0)) {
        if (!started || !recording || stepIntro != null) return
        if (!tracking) { suspendObservation(); return }
        if (!yaw.isFinite() || !pitch.isFinite() || !position.finite() || timestamp <= lastTimestamp) return
        gazeYaw = yaw; gazePitch = pitch
        if (wallGuide && stage == Stage.MIDDLE) {
            lastTimestamp = timestamp
            wallSweep.observe(yaw, pitch, timestamp, position)
            cue = if (wallSweep.movingTooFast) Cue.SLOW else Cue.READY
            return
        }
        // Overview is aiming, not a translated-view/coverage gate. Only actual
        // recorded, tracked poses can hit the one outstanding target.
        if (stage == Stage.PANORAMA) {
            lastTimestamp = timestamp
            if (middleHeight == null) middleHeight = position.y
            if (startYaw == null) startYaw = yaw
            if (complete) { cue = Cue.PANORAMA_DONE; return }
            if (abs(pitch) > PI / 6) { cue = Cue.LEVEL; return }
            val targetYaw = startYaw!! - targetIndex * panoramaStep
            if (cos(pitch) * cos(wrap(yaw - targetYaw)) >= cos(panoramaStep * 0.24)) {
                current.seen[targetIndex - 1] = true
                current.views++
                lastTouch = timestamp
            }
            cue = if (complete) Cue.PANORAMA_DONE else Cue.READY
            return
        }
        val previous = motion
        motion = Motion(position, yaw, timestamp); lastTimestamp = timestamp
        val seconds = previous?.let { (timestamp - it.timestamp) / 1e9 }
        if (previous != null && seconds != null && seconds > 0) {
            if (seconds > 2.0 || position.distance(previous.position) > max(1.0, seconds * MAX_SPEED)) {
                current.last = null; current.start = null; current.distance = 0.0; current.returned = false
                cue = Cue.TRACKING; return
            }
            if (abs(wrap(yaw - previous.yaw)) / seconds > MAX_TURN ||
                position.planar(previous.position) / seconds > MAX_SPEED) { cue = Cue.SLOW; return }
        }
        if (middleHeight == null) middleHeight = position.y
        if (startYaw == null) startYaw = yaw
        val origin = startYaw!!
        heightDelta = position.y - middleHeight!!
        val height = heightDelta!!
        val problem = when (stage) {
            Stage.HIGH -> when { height < HEIGHT_DELTA -> Cue.RAISE; pitch > 0.10 -> Cue.DOWN;
                pitch < -PI / 3 -> Cue.CONTEXT; else -> null }
            Stage.MIDDLE -> when { abs(height) > MIDDLE_TOLERANCE -> Cue.CHEST; abs(pitch) > PI / 4 -> Cue.LEVEL; else -> null }
            Stage.LOW -> when { height > -HEIGHT_DELTA -> Cue.LOWER; pitch < -0.10 -> Cue.UP;
                pitch > PI / 3 -> Cue.CONTEXT; else -> null }
            Stage.PANORAMA -> if (abs(pitch) > PI / 6) Cue.LEVEL else null
            Stage.DETAIL -> null
        }
        if (problem != null) { cue = problem; return }
        val last = current.last
        val distance = last?.planar(position) ?: 0.0
        if (last != null && distance < MIN_MOVE) { cue = Cue.WALK; return }
        if (last != null) current.distance += distance
        current.last = position
        if (current.start == null) current.start = position
        current.views++
        val index = ((wrap(yaw - origin) / step).roundToInt() % SECTOR_COUNT + SECTOR_COUNT) % SECTOR_COUNT
        if (abs(wrap(yaw - origin - index * step)) <= step * 0.40) current.seen[index] = true
        if (stage != Stage.DETAIL && current.distance >= MIN_LOOP && covered >= MIN_LOOP_SECTORS &&
            current.start!!.planar(position) <= CLOSE_DISTANCE) current.returned = true
        cue = if (current.returned) Cue.LOOP else Cue.READY
    }
    private fun aim(): RoomWallSweep.Aim? {
        if (wallGuide && stage == Stage.MIDDLE) return wallSweep.aim
        val yaw = startYaw ?: return null
        if (stage != Stage.PANORAMA || complete) return null
        val angle = yaw - targetIndex * panoramaStep
        return RoomWallSweep.Aim(angle, 0.0)
    }
    fun targetDirection(): FloatArray? = aim()?.direction()
    fun wallScreenTarget(): Pair<Float, Float>? = if (wallGuide && stage == Stage.MIDDLE)
        wallSweep.aim?.screenTarget(gazeYaw, gazePitch) else null
    companion object {
        const val SECTOR_COUNT = 24
        const val MIN_MOVE = 0.12
        const val HEIGHT_DELTA = 0.18
        const val MIDDLE_TOLERANCE = 0.15
        const val MAX_SPEED = 2.0
        const val MAX_TURN = 1.2
        const val MIN_LOOP = 4.0
        const val MIN_LOOP_SECTORS = 12
        const val CLOSE_DISTANCE = 0.6
        fun wrap(angle: Double): Double = atan2(sin(angle), cos(angle))
    }
}

/** Normalized screen coordinates from the SAME display-oriented matrices as ARScene. */
internal object RoomGuideProjection {
    fun direction(vector: FloatArray, view: FloatArray, projection: FloatArray): Pair<Float, Float>? {
        if (vector.size != 3 || view.size != 16 || projection.size != 16 ||
            !vector.all { it.isFinite() } || !view.all { it.isFinite() } || !projection.all { it.isFinite() }) return null
        val camera = FloatArray(4) { row -> (0..2).sumOf { col ->
            (view[col * 4 + row] * vector[col]).toDouble()
        }.toFloat() }
        val clip = FloatArray(4) { row -> (0..3).sumOf { col ->
            (projection[col * 4 + row] * camera[col]).toDouble()
        }.toFloat() }
        if (clip[3] <= 0.0001f) return null
        val x = clip[0] / clip[3]; val y = clip[1] / clip[3]
        if (!x.isFinite() || !y.isFinite() || abs(x) > 1.2f || abs(y) > 1.2f) return null
        return (x + 1) / 2 to (1 - y) / 2
    }
}

/** Bounded snapshot of observed geometry. No fake points or timer-based filling. */
internal data class RoomPreviewPoint(val x: Float, val y: Float, val z: Float, val argb: Int)
internal data class RoomPreviewCloud(val points: List<RoomPreviewPoint>) {
    val drawingBounds: FloatArray? by lazy {
        if (points.isEmpty()) null else {
            var minX = Float.POSITIVE_INFINITY; var maxX = Float.NEGATIVE_INFINITY
            var minY = Float.POSITIVE_INFINITY; var maxY = Float.NEGATIVE_INFINITY
            var minZ = Float.POSITIVE_INFINITY; var maxZ = Float.NEGATIVE_INFINITY
            for (p in points) {
                minX = min(minX, p.x); maxX = max(maxX, p.x)
                minY = min(minY, p.y); maxY = max(maxY, p.y)
                minZ = min(minZ, p.z); maxZ = max(maxZ, p.z)
            }
            floatArrayOf((minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2,
                maxOf(maxX - minX, maxY - minY, maxZ - minZ, 0.5f))
        }
    }
    val drawingGroups: Map<Int, List<RoomPreviewPoint>> by lazy {
        points.groupBy {
            val red = (it.argb ushr 20) and 15
            val green = (it.argb ushr 12) and 15
            val blue = (it.argb ushr 4) and 15
            0xff000000.toInt() or ((red * 17) shl 16) or ((green * 17) shl 8) or (blue * 17)
        }
    }
    fun prepareDrawing(): RoomPreviewCloud {
        drawingBounds
        drawingGroups
        return this
    }

    companion object {
        val EMPTY = RoomPreviewCloud(emptyList())
        fun from(positions: FloatArray, colors: ByteArray, maximum: Int = 12_000): RoomPreviewCloud {
            require(maximum > 0)
            val count = min(positions.size / 3, colors.size / 4)
            val stride = max(1, ceil(count.toDouble() / maximum).toInt())
            val points = (0 until count step stride).mapNotNull { index ->
                val x = positions[index * 3]; val y = positions[index * 3 + 1]; val z = positions[index * 3 + 2]
                val alpha = colors[index * 4 + 3].toInt() and 255
                if (!x.isFinite() || !y.isFinite() || !z.isFinite() || alpha == 0) null else
                    RoomPreviewPoint(x, y, z, (255 shl 24) or
                        ((colors[index * 4].toInt() and 255) shl 16) or
                        ((colors[index * 4 + 1].toInt() and 255) shl 8) or (colors[index * 4 + 2].toInt() and 255))
            }
            return RoomPreviewCloud(points)
        }
    }
}
