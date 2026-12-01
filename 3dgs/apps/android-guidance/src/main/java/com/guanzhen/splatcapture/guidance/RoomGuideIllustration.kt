package com.guanzhen.splatcapture.guidance

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

internal enum class RoomGuideMotionCue {
    PAN, BACK_TO_WALL, TILT, SIDE_STEP, NEXT_WALL, DETAIL,
    PAN_DEMO, STATION_DEMO, EYE_LEVEL_WALK, HIGH_WALK, LOW_WALK, DETAIL_DEMO;

    companion object {
        fun forIntro(stage: RoomGuideWorkflow.Stage, wallGuide: Boolean): RoomGuideMotionCue = when (stage) {
            RoomGuideWorkflow.Stage.PANORAMA -> PAN_DEMO
            RoomGuideWorkflow.Stage.MIDDLE -> if (wallGuide) STATION_DEMO else EYE_LEVEL_WALK
            RoomGuideWorkflow.Stage.HIGH -> HIGH_WALK
            RoomGuideWorkflow.Stage.LOW -> LOW_WALK
            RoomGuideWorkflow.Stage.DETAIL -> DETAIL_DEMO
        }

        fun forStage(styledReticle: Boolean, wallGuide: Boolean, stage: RoomGuideWorkflow.Stage,
                     step: RoomWallSweep.Step, sweeps: Int): RoomGuideMotionCue? = when {
            stage == RoomGuideWorkflow.Stage.PANORAMA && styledReticle -> PAN
            !wallGuide -> null
            stage == RoomGuideWorkflow.Stage.DETAIL -> DETAIL
            stage != RoomGuideWorkflow.Stage.MIDDLE -> null
            step == RoomWallSweep.Step.POSITION -> BACK_TO_WALL
            step == RoomWallSweep.Step.SHIFT -> if (sweeps > 0 && sweeps % 3 == 0) NEXT_WALL else SIDE_STEP
            else -> TILT
        }
    }
}

internal const val STEP_DEMO_MS = 3000

/** Original line art. The loop illustrates an action; it never advances the guide. */
@Composable
internal fun RoomGuideIllustration(cue: RoomGuideMotionCue, modifier: Modifier = Modifier, durationMs: Int = 2400) {
    val motion = rememberInfiniteTransition(label = "Capture action illustration")
    val phase by motion.animateFloat(0f, 1f, infiniteRepeatable(tween(durationMs, easing = LinearEasing)), label = "Action cycle")
    Canvas(modifier) {
        val angle = phase * (2.0 * PI).toFloat()
        val travel = (1f - cos(angle)) * 0.5f
        when (cue) {
            RoomGuideMotionCue.PAN, RoomGuideMotionCue.TILT -> phoneMotion(cue == RoomGuideMotionCue.TILT, travel)
            RoomGuideMotionCue.BACK_TO_WALL, RoomGuideMotionCue.SIDE_STEP, RoomGuideMotionCue.NEXT_WALL ->
                roomMotion(cue, ((phase - .10f) / .68f).coerceIn(0f, 1f))
            RoomGuideMotionCue.DETAIL -> detailMotion(angle)
            RoomGuideMotionCue.PAN_DEMO -> panDemo(angle)
            RoomGuideMotionCue.STATION_DEMO -> stationDemo(phase)
            RoomGuideMotionCue.EYE_LEVEL_WALK -> walkDemo(phase, .57f, 0f)
            RoomGuideMotionCue.HIGH_WALK -> walkDemo(phase, .86f, 45f)
            RoomGuideMotionCue.LOW_WALK -> walkDemo(phase, .23f, -45f)
            RoomGuideMotionCue.DETAIL_DEMO -> detailMotion(angle, showPerson = true)
        }
    }
}

private val ink = Color(0xFFF6F6F6)
private val faint = ink.copy(alpha = .42f)
private fun DrawScope.p(x: Float, y: Float) = Offset(size.width * x, size.height * y)
private fun DrawScope.stroke() = size.minDimension * .026f

private fun DrawScope.route(first: Offset, second: Offset, third: Offset? = null,
                            color: Color = ink, width: Float = stroke()) {
    val line = Path().apply {
        moveTo(first.x, first.y)
        lineTo(second.x, second.y)
        if (third != null) lineTo(third.x, third.y)
    }
    drawPath(line, color, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
}

private fun DrawScope.arrow(start: Offset, end: Offset, color: Color = ink, width: Float = stroke()) {
    val span = end - start
    val distance = span.getDistance()
    if (distance < .1f) return
    val unit = span / distance
    val wing = Offset(-unit.y, unit.x) * (size.minDimension * .065f)
    val head = end - unit * (size.minDimension * .095f)
    drawLine(color, start, end, width, StrokeCap.Round)
    route(head + wing, end, head - wing, color = color, width = width)
}

private fun DrawScope.phoneMotion(vertical: Boolean, travel: Float) {
    val center = if (vertical) p(.5f, .42f + .16f * travel) else p(.44f + .12f * travel, .5f)
    val body = Size(size.width * .32f, size.height * .25f)
    if (vertical) {
        arrow(p(.5f, .28f), p(.5f, .09f), faint)
        arrow(p(.5f, .72f), p(.5f, .91f), faint)
    } else {
        arrow(p(.25f, .5f), p(.06f, .5f), faint)
        arrow(p(.75f, .5f), p(.94f, .5f), faint)
    }
    rotate((travel - .5f) * if (vertical) 20f else 10f, center) {
        drawRoundRect(ink, center - Offset(body.width * .5f, body.height * .5f), body,
            CornerRadius(stroke() * 2), style = Stroke(stroke()))
        drawCircle(ink, stroke() * .55f, center + Offset(body.width * .32f, 0f))
    }
}

private fun DrawScope.plane(a: Offset, b: Offset, c: Offset, d: Offset, tone: Float) {
    val face = Path().apply { moveTo(a.x, a.y); lineTo(b.x, b.y); lineTo(c.x, c.y); lineTo(d.x, d.y); close() }
    drawPath(face, ink.copy(alpha = tone))
    drawPath(face, faint, style = Stroke(stroke() * .58f, join = StrokeJoin.Round))
}

private fun DrawScope.roomBackdrop() {
    plane(p(.12f, .63f), p(.5f, .45f), p(.88f, .63f), p(.5f, .88f), .12f)
    plane(p(.12f, .63f), p(.12f, .34f), p(.5f, .13f), p(.5f, .45f), .16f)
    plane(p(.5f, .45f), p(.5f, .13f), p(.88f, .34f), p(.88f, .63f), .075f)
}

private fun DrawScope.roomMotion(cue: RoomGuideMotionCue, travel: Float) {
    roomBackdrop()
    val a: Offset
    val b: Offset
    when (cue) {
        RoomGuideMotionCue.BACK_TO_WALL -> { a = p(.47f, .72f); b = p(.27f, .57f) }
        RoomGuideMotionCue.NEXT_WALL -> { a = p(.26f, .62f); b = p(.74f, .62f) }
        else -> { a = p(.25f, .62f); b = p(.54f, .49f) }
    }
    if (cue == RoomGuideMotionCue.NEXT_WALL) {
        val corner = p(.5f, .52f)
        route(a, corner, color = faint)
        arrow(corner, b, faint)
        if (travel < .5f) person(a + (corner - a) * (2f * travel)) else person(corner + (b - corner) * (2f * travel - 1f))
    } else {
        arrow(a, b, faint)
        person(a + (b - a) * travel)
    }
}

private fun DrawScope.person(feet: Offset, handset: Offset? = null, phonePitch: Float = 0f, h: Float = size.height * .28f) {
    val head = feet - Offset(0f, h * .95f)
    val neck = feet - Offset(0f, h * .72f)
    val waist = feet - Offset(0f, h * .42f)
    val w = size.minDimension * .045f
    drawCircle(ink, h * .12f, head)
    route(neck, waist, width = w)
    route(feet - Offset(h * .15f, 0f), waist, feet + Offset(h * .17f, 0f), width = w)
    route(neck + Offset(-h * .18f, h * .19f), neck, handset ?: neck + Offset(h * .24f, h * .1f), width = w * .85f)
    if (handset != null) {
        val body = Size(h * .30f, h * .19f)
        rotate(phonePitch, handset) {
            drawRoundRect(ink, handset - Offset(body.width * .5f, body.height * .5f), body,
                CornerRadius(stroke() * .8f))
        }
    }
}

private fun DrawScope.panDemo(angle: Float) {
    val feet = p(.50f, .76f)
    val phone = p(.50f + .15f * cos(angle), .53f + .035f * sin(angle))
    drawArc(faint, 22f, 316f, false, p(.23f, .65f), Size(size.width * .54f, size.height * .21f),
        style = Stroke(stroke(), cap = StrokeCap.Round))
    arrow(p(.73f, .70f), p(.69f, .67f), faint)
    person(feet, phone, 8f * cos(angle), h = size.height * .40f)
}

private fun DrawScope.stationDemo(phase: Float) {
    roomBackdrop()
    val start = p(.45f, .77f)
    val station = p(.23f, .66f)
    val next = p(.40f, .56f)
    arrow(start, station, faint)
    arrow(station, next, faint)
    val feet = when {
        phase < .25f -> start + (station - start) * (phase / .25f)
        phase > .76f -> station + (next - station) * ((phase - .76f) / .24f)
        else -> station
    }
    val tilt = if (phase >= .25f && phase <= .76f) sin((phase - .25f) / .51f * (PI * 2).toFloat()) else 0f
    val phone = feet + p(.077f, -.185f - tilt * .05f)
    arrow(phone + p(.035f, 0f), phone + p(.31f, -.20f * tilt), faint)
    person(feet, phone, -40f * tilt, h = size.height * .34f)
}

private fun DrawScope.walkDemo(phase: Float, phoneHeight: Float, pitch: Float) {
    roomBackdrop()
    val start = p(.18f, .68f)
    val end = p(.45f, .53f)
    arrow(start, end, faint)
    val travel = ((phase - .08f) / .80f).coerceIn(0f, 1f)
    val feet = start + (end - start) * travel
    val h = size.height * .34f
    val phone = feet + Offset(size.width * .074f, -h * phoneHeight)
    val beam = p(.28f, (pitch / 45f) * .17f)
    arrow(phone + p(.036f, 0f), phone + beam, faint)
    person(feet, phone, pitch, h)
}

private fun DrawScope.detailMotion(angle: Float, showPerson: Boolean = false) {
    drawArc(faint, 25f, 310f, false, p(.12f, .34f), Size(size.width * .76f, size.height * .49f), style = Stroke(stroke(), cap = StrokeCap.Round))
    plane(p(.39f, .36f), p(.5f, .27f), p(.62f, .36f), p(.5f, .46f), .24f)
    plane(p(.39f, .36f), p(.5f, .46f), p(.5f, .67f), p(.39f, .56f), .16f)
    plane(p(.5f, .46f), p(.62f, .36f), p(.62f, .56f), p(.5f, .67f), .1f)
    val marker = p(.5f + .38f * cos(angle), .585f + .245f * sin(angle))
    if (showPerson) {
        val h = size.height * .21f
        val aimAt = p(.5f, .5f)
        val phone = marker + Offset(size.width * .065f * if (marker.x < aimAt.x) 1f else -1f, -h * .60f)
        person(marker, phone, h = h)
    } else drawCircle(ink, size.minDimension * .06f, marker)
}
