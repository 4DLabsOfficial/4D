package com.guanzhen.splatcapture.guidance

import android.graphics.Paint
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.delay
import kotlin.math.*

/** Directional instructions and a separate preview of observed geometry. */
@Composable
internal fun RoomGuideHud(
    tracker: RoomGuideTracker,
    recording: Boolean,
    hasVideo: Boolean,
    enabled: Boolean,
    navigationEnabled: Boolean,
    canFinish: Boolean,
    elapsedMs: Long,
    resolution: String,
    qualities: List<CameraVideoPolicy.Quality>,
    selectedQuality: CameraVideoPolicy.Quality,
    cloud: RoomPreviewCloud,
    status: String?,
    onQuality: (CameraVideoPolicy.Quality) -> Unit,
    onStart: () -> Unit,
    onEnd: () -> Unit,
    onBack: () -> Unit,
    onRestart: () -> Unit,
    previewMessage: String? = null,
    showStepIntro: Boolean = true,
) {
    var showQuality by remember { mutableStateOf(false) }
    var showHelp by remember { mutableStateOf(false) }
    var showPreview by remember { mutableStateOf(false) }
    var previewOffset by remember { mutableStateOf(Offset.Zero) }
    val stage = tracker.stage
    val wallGuide = tracker.workflow.wallGuide
    val styledReticle = tracker.workflow.styledReticle
    val pendingIntro = tracker.stepIntro?.takeIf { recording && !hasVideo }
    val stepIntro = pendingIntro?.takeIf { showStepIntro }
    LaunchedEffect(stepIntro, enabled) {
        if (stepIntro != null && enabled) {
            delay(STEP_DEMO_MS.toLong())
            tracker.finishStepIntro(stepIntro)
        }
    }
    val wallStage = wallGuide && stage == RoomGuideWorkflow.Stage.MIDDLE
    val positioning = recording && wallStage && tracker.wallStep == RoomWallSweep.Step.POSITION
    val shifting = recording && wallStage && tracker.wallStep == RoomWallSweep.Step.SHIFT
    val wallHint = if (!recording || (!wallGuide && !styledReticle)) null else stringResource(when {
        stage == RoomGuideWorkflow.Stage.PANORAMA -> R.string.wall_guide_pan_hint
        stage == RoomGuideWorkflow.Stage.DETAIL -> R.string.wall_guide_detail_hint
        positioning -> R.string.wall_guide_position
        shifting && tracker.sweeps % 3 == 0 -> R.string.wall_guide_repeat
        shifting -> R.string.wall_guide_shift
        else -> R.string.wall_guide_tilt
    })
    val panTitle = stringResource(R.string.wall_guide_panorama)
    val wallTitle = stringResource(R.string.wall_guide_coverage)
    val detailTitle = stringResource(R.string.wall_guide_detail)
    LaunchedEffect(stage) { previewOffset = Offset.Zero }
    BoxWithConstraints(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
        val density = LocalDensity.current
        val side = (maxHeight * 0.29f).coerceIn(72.dp, 130.dp)
        val sidePixels = with(density) { side.toPx() }
        val widthPixels = constraints.maxWidth.toFloat()
        val heightPixels = constraints.maxHeight.toFloat()
        val base = Offset(widthPixels - sidePixels - with(density) { 18.dp.toPx() }, with(density) { 48.dp.toPx() })

        if (recording && pendingIntro == null && (if (styledReticle) tracker.aiming else stage == RoomGuideWorkflow.Stage.PANORAMA)) {
            Canvas(Modifier.fillMaxSize().semantics { contentDescription = "Guide ball and target ring" }) {
                val alpha = if (tracker.reliable) 1f else 0.38f
                val direction = tracker.arrow
                val projected = tracker.target ?: if (styledReticle && !wallStage) when (direction) {
                    RoomWallSweep.Arrow.LEFT -> 0.10f to 0.5f
                    RoomWallSweep.Arrow.RIGHT -> 0.90f to 0.5f
                    RoomWallSweep.Arrow.UP -> 0.5f to 0.20f
                    RoomWallSweep.Arrow.DOWN -> 0.5f to 0.75f
                    null -> null
                } else null
                val target = projected?.let { (x, y) ->
                    val insetX = if (styledReticle && !wallStage) x.coerceIn(0.07f, 0.93f) else x
                    val insetY = if (styledReticle && !wallStage) y.coerceIn(0.16f, 0.82f) else y
                    Offset(insetX * size.width, insetY * size.height)
                }
                val proximity = if (wallStage && tracker.reliable && projected != null)
                    (1f - hypot(projected.first - .5f, projected.second - .5f) / .24f).coerceIn(0f, 1f) else 0f
                val ballScale = if (tracker.touching) (if (wallStage) 1.12f else 1.06f) else 1f + .10f * proximity
                if (styledReticle) {
                    drawGuideReticle(target, direction.takeIf { tracker.reliable && !tracker.touching }, alpha,
                        tracker.touching, ballScale)
                } else {
                    val radius = size.height * 0.06f
                    target?.let {
                        drawCircle(Color.White.copy(alpha = alpha * 0.9f), radius * if (tracker.touching) 1.10f else 1.25f,
                            it, style = Stroke(1.6.dp.toPx()))
                    }
                    drawCircle(Color.White.copy(alpha = alpha), radius * ballScale, center)
                }
            }
        }
        // Timer is actual MediaRecorder elapsed time, not a coverage or upload timer.
        // Full-screen system privacy indicators can occupy the top-end corner even
        // when safeDrawing reports no inset. Keep recording chrome together centrally.
        Row(Modifier.align(Alignment.TopCenter).heightIn(min = 48.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (recording) Box(Modifier.size(5.dp).background(Color(0xFFFF4857), CircleShape))
                Text("%02d:%02d".format(elapsedMs / 60_000, elapsedMs / 1000 % 60),
                    color = Color.White, fontSize = 12.sp)
            }
            TextButton(onClick = { showQuality = true }, enabled = enabled && !recording && !hasVideo && qualities.isNotEmpty(),
                modifier = Modifier.heightIn(min = 48.dp).widthIn(min = 64.dp)
                    .semantics { contentDescription = "Video specifications" }) {
                Text(resolution, color = Color.White, fontSize = 12.sp)
            }
        }
        TextButton(onClick = onBack, modifier = Modifier.align(Alignment.TopStart).size(48.dp), enabled = navigationEnabled) {
            Text("×", color = Color.White, fontSize = 24.sp)
        }
        TextButton(onClick = { showHelp = true }, modifier = Modifier.align(Alignment.TopStart)
            .padding(start = 48.dp).size(48.dp)) { Text("?", color = Color.White, fontSize = 20.sp) }
        Column(Modifier.align(Alignment.CenterStart).padding(start = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            tracker.workflow.stages.forEachIndexed { index, item ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(Modifier.width(3.dp).height(20.dp).background(
                        if (item == stage) Color.White else Color.White.copy(alpha = 0.28f), RoundedCornerShape(2.dp)))
                    val title = if (!wallGuide) item.title else when (item) {
                        RoomGuideWorkflow.Stage.PANORAMA -> panTitle
                        RoomGuideWorkflow.Stage.DETAIL -> detailTitle
                        else -> wallTitle
                    }
                    Text("${index + 1}  $title", color = Color.White.copy(alpha = if (stage == item) 1f else 0.5f), fontSize = 12.sp)
                }
            }
        }
        if (recording && !styledReticle) Row(Modifier.align(Alignment.TopCenter).padding(top = 44.dp)
            .background(Color.Black.copy(alpha = 0.36f), RoundedCornerShape(18.dp))
            .padding(horizontal = 10.dp, vertical = 5.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Canvas(Modifier.size(32.dp).semantics { contentDescription = "Level direction log ${tracker.progress.directions}/${tracker.progress.sectors.size}, Non-Pile Completion" }) {
                tracker.progress.sectors.forEachIndexed { index, seen ->
                    val angle = index * 2 * PI / tracker.progress.sectors.size - PI / 2
                    val radius = size.minDimension * 0.41f
                    val color = if (seen) Color(0xFF8FE2BD) else Color.White.copy(alpha = 0.28f)
                    drawCircle(color.copy(alpha = color.alpha * if (tracker.reliable) 1f else 0.38f), 1.5.dp.toPx(),
                        Offset(center.x + cos(angle).toFloat() * radius, center.y + sin(angle).toFloat() * radius))
                }
            }
            Text("Directions observed ${tracker.progress.directions}/${tracker.progress.sectors.size}", color = Color.White, fontSize = 11.sp)
        }
        Box(Modifier.offset { IntOffset((base.x + previewOffset.x).roundToInt(), (base.y + previewOffset.y).roundToInt()) }
            .size(side).clip(RoundedCornerShape(18.dp)).background(Color(0xDD111313))
            .border(0.5.dp, Color.White.copy(alpha = 0.25f), RoundedCornerShape(18.dp))
            .semantics { contentDescription = "Live depth preview. Drag to move; tap to enlarge." }
            .pointerInput(base, widthPixels, heightPixels) {
                detectDragGestures { change, drag ->
                    change.consume()
                    val position = base + previewOffset + drag
                    previewOffset = Offset(position.x.coerceIn(0f, max(0f, widthPixels - sidePixels)),
                        position.y.coerceIn(0f, max(0f, heightPixels - sidePixels))) - base
                }
            }.clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {
                showPreview = true
            }) {
            RoomPointPreview(cloud, Modifier.fillMaxSize(), emptyMessage = previewMessage)
            Text("Live depth preview", color = Color.LightGray, fontSize = 9.sp,
                textAlign = TextAlign.Center,
                modifier = Modifier.align(Alignment.BottomCenter).fillMaxWidth().background(Color.Black.copy(alpha = 0.5f)).padding(3.dp))
        }
        val hint = status ?: tracker.warning ?: if (!recording && !hasVideo)
            RoomGuideInstructions.preparation else if (tracker.progress.cue == RoomGuideWorkflow.Cue.SLOW)
            tracker.instruction else wallHint ?: tracker.instruction
        val illustration = if (recording && pendingIntro == null && status == null && tracker.warning == null &&
            tracker.progress.cue != RoomGuideWorkflow.Cue.SLOW) {
            RoomGuideMotionCue.forStage(styledReticle, wallGuide, stage, tracker.wallStep, tracker.sweeps)
        } else null
        val centeredHint = positioning || shifting
        val hintModifier = Modifier.align(if (centeredHint) Alignment.Center else Alignment.BottomCenter)
            .offset(y = if (positioning && illustration != null) (-24).dp else 0.dp)
            .padding(bottom = if (centeredHint) 0.dp else 72.dp)
            .widthIn(max = maxWidth * 0.52f)
            .background(Color.Black.copy(alpha = if (centeredHint && illustration != null) 0.58f else 0.32f), RoundedCornerShape(8.dp))
            .padding(horizontal = 12.dp, vertical = 6.dp)
        if (stepIntro != null) {
            val title = when {
                stage == RoomGuideWorkflow.Stage.PANORAMA -> panTitle
                wallStage -> wallTitle
                else -> stage.title
            }
            key(stepIntro) {
                RoomGuideStepCard(
                    cue = RoomGuideMotionCue.forIntro(stepIntro.stage, wallGuide), title = title,
                    step = tracker.workflow.stages.indexOf(stepIntro.stage) + 1, steps = tracker.workflow.stages.size,
                    enabled = enabled, onContinue = { tracker.finishStepIntro(stepIntro) },
                    modifier = Modifier.align(Alignment.Center).widthIn(max = minOf(330.dp, maxWidth * .62f))
                        .heightIn(max = maxHeight * .92f),
                )
            }
        } else if (illustration == null) {
            Text(hint, modifier = hintModifier, color = Color.White, fontSize = 12.sp, lineHeight = 17.sp)
        } else if (centeredHint) {
            Column(hintModifier, horizontalAlignment = Alignment.CenterHorizontally) {
                RoomGuideIllustration(illustration, Modifier.size(width = 88.dp, height = 56.dp))
                Text(hint, color = Color.White, fontSize = 12.sp, lineHeight = 17.sp, textAlign = TextAlign.Center)
            }
        } else {
            Row(hintModifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RoomGuideIllustration(illustration, Modifier.size(width = 36.dp, height = 28.dp))
                Text(hint, color = Color.White, fontSize = 12.sp, lineHeight = 17.sp)
            }
        }
        TextButton(onClick = { if (recording || hasVideo) onRestart() else showHelp = true }, enabled = enabled,
            modifier = Modifier.align(Alignment.BottomStart).padding(start = 12.dp, bottom = 10.dp).heightIn(min = 48.dp)) {
            Text(if (recording || hasVideo) "↻  Reshoot." else "Capture guide", color = Color.White, fontSize = 12.sp)
        }
        if (recording && pendingIntro == null && stage != RoomGuideWorkflow.Stage.PANORAMA) {
            TextButton(onClick = tracker::previous, enabled = enabled && canFinish,
                modifier = Modifier.align(Alignment.BottomStart).padding(start = 94.dp, bottom = 10.dp).heightIn(min = 48.dp)) {
                Text("← Previous", color = Color.White, fontSize = 12.sp)
            }
        }
        if (pendingIntro == null) Button(
            onClick = {
                when {
                    hasVideo -> onEnd()
                    !recording -> onStart()
                    stage != RoomGuideWorkflow.Stage.DETAIL -> tracker.advance()
                    else -> onEnd()
                }
            }, enabled = enabled && if (recording || hasVideo) canFinish else tracker.canStart,
            colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFF5F5F5), contentColor = Color.Black,
                disabledContainerColor = Color(0x99F5F5F5), disabledContentColor = Color.DarkGray),
            shape = RoundedCornerShape(24.dp), contentPadding = PaddingValues(horizontal = 20.dp, vertical = 8.dp),
            modifier = Modifier.align(if (positioning) Alignment.Center else Alignment.BottomEnd)
                .padding(top = if (positioning) 94.dp else 0.dp,
                    end = if (positioning) 0.dp else 18.dp, bottom = if (positioning) 0.dp else 10.dp)
                .heightIn(min = 48.dp),
        ) { Text(when { hasVideo -> "Finish recording"; !recording -> "Start recording";
            positioning -> stringResource(R.string.wall_guide_positioned)
            wallGuide && stage == RoomGuideWorkflow.Stage.DETAIL -> stringResource(R.string.wall_guide_finish)
            wallGuide -> stringResource(R.string.wall_guide_next, tracker.workflow.stages.indexOf(stage) + 1)
            stage == RoomGuideWorkflow.Stage.DETAIL -> "■  Stop recording";
            else -> "${tracker.workflow.stages[tracker.workflow.stages.indexOf(stage) + 1].title}  →" }, fontSize = 13.sp) }
    }
    if (showQuality) AlertDialog(onDismissRequest = { showQuality = false }, title = { Text("Video Dimensions") },
        text = { Column(Modifier.heightIn(max = 160.dp).verticalScroll(rememberScrollState())) { qualities.forEach { quality ->
            TextButton(onClick = { showQuality = false; onQuality(quality) }) {
                Text((if (quality == selectedQuality) "✓  " else "") + quality.label)
            }
        } } }, confirmButton = { TextButton(onClick = { showQuality = false }) { Text("Close") } })
    if (showHelp) AlertDialog(onDismissRequest = { showHelp = false }, title = { Text("Indoor scan") },
        text = { Column(Modifier.heightIn(max = 220.dp).verticalScroll(rememberScrollState())) {
            Text(if (wallGuide) listOf(panTitle, stringResource(R.string.wall_guide_pan_hint), wallTitle,
                stringResource(R.string.wall_guide_position), stringResource(R.string.wall_guide_tilt),
                stringResource(R.string.wall_guide_shift), stringResource(R.string.wall_guide_repeat),
                detailTitle, stringResource(R.string.wall_guide_detail_hint)).joinToString("\n\n") else RoomGuideInstructions.helpText)
        } },
        confirmButton = { TextButton(onClick = { showHelp = false }) { Text("Get ready.") } })
    if (showPreview) Dialog(onDismissRequest = { showPreview = false }) {
        Surface(modifier = Modifier.fillMaxWidth().fillMaxHeight(0.90f),
            shape = RoundedCornerShape(24.dp), color = Color(0xFF111313)) {
            Column(Modifier.fillMaxSize().padding(14.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                Text("Live depth preview", color = Color.White)
                RoomPointPreview(cloud, Modifier.fillMaxWidth().weight(1f), interactive = true, emptyMessage = previewMessage)
                Text("Drag rotation · Double-finger scaling", fontSize = 11.sp, color = Color.LightGray)
                TextButton(onClick = { showPreview = false }) { Text("Return to Shoot", color = Color.White) }
            }
        }
    }
}

@Composable
private fun RoomGuideStepCard(cue: RoomGuideMotionCue, title: String, step: Int, steps: Int, enabled: Boolean,
                              onContinue: () -> Unit, modifier: Modifier = Modifier) {
    val instructions = when (cue) {
        RoomGuideMotionCue.PAN_DEMO -> "Stand in place and turn slowly. Follow each ring with the center ball."
        RoomGuideMotionCue.STATION_DEMO -> "Back up near a wall. Sweep up and down from one spot, then step sideways and repeat."
        RoomGuideMotionCue.EYE_LEVEL_WALK -> "Walk along the walls with the phone level at chest height, facing into the room."
        RoomGuideMotionCue.HIGH_WALK -> "Raise the phone near eye height. Walk along the walls with the lens tilted down."
        RoomGuideMotionCue.LOW_WALK -> "Hold the phone near knee height. Walk along the walls with the lens tilted up."
        else -> "Walk around objects and corners you missed. Include some of the area you already captured."
    }
    Surface(modifier = modifier, shape = RoundedCornerShape(18.dp), color = Color(0xED14191A),
        border = androidx.compose.foundation.BorderStroke(0.5.dp, Color.White.copy(alpha = .20f))) {
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 15.dp, vertical = 7.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text("Step $step of $steps", color = Color.LightGray, fontSize = 11.sp)
            Text(title, color = Color.White, fontSize = 17.sp, textAlign = TextAlign.Center)
            RoomGuideIllustration(cue, Modifier.size(width = 140.dp, height = 78.dp), durationMs = STEP_DEMO_MS)
            Text(instructions, color = Color.White, fontSize = 12.sp, lineHeight = 16.sp, textAlign = TextAlign.Center)
            TextButton(onClick = onContinue, enabled = enabled) { Text("Start step", color = Color(0xFF8FE2BD)) }
        }
    }
}

/** Reticle styling only; the tracker controls position, visibility and contact. */
private fun DrawScope.drawGuideReticle(target: Offset?, direction: RoomWallSweep.Arrow?, alpha: Float,
                                      touching: Boolean, ballScale: Float) {
    val radius = (size.minDimension * 0.072f).coerceIn(12.dp.toPx(), 28.dp.toPx())
    val line = (radius * 0.089f).coerceAtLeast(1.dp.toPx())
    val rim = radius * 1.18f
    if (target != null) {
        drawCircle(Color.Black.copy(alpha = alpha * 0.13f), rim, target, style = Stroke(line + 1.dp.toPx()))
        drawCircle(Color.White.copy(alpha = alpha * if (touching) 1f else 0.92f), rim, target, style = Stroke(line))
    }
    val ballRadius = radius * ballScale
    drawCircle(Color.Black.copy(alpha = alpha * 0.15f), ballRadius + 0.6.dp.toPx(), center + Offset(0f, 0.6.dp.toPx()))
    drawCircle(Color(0xFFFEFEFE).copy(alpha = alpha), ballRadius, center)
    val unit = when (direction) {
        RoomWallSweep.Arrow.LEFT -> Offset(-1f, 0f)
        RoomWallSweep.Arrow.RIGHT -> Offset(1f, 0f)
        RoomWallSweep.Arrow.UP -> Offset(0f, -1f)
        RoomWallSweep.Arrow.DOWN -> Offset(0f, 1f)
        null -> return
    }
    val cross = Offset(-unit.y, unit.x)
    val tip = center + unit * (radius * 0.36f)
    val start = center - unit * (radius * 0.36f)
    val bend = tip - unit * (radius * 0.34f)
    val wing = cross * (radius * 0.29f)
    val path = Path().apply {
        moveTo(start.x, start.y); lineTo(tip.x, tip.y)
        moveTo(bend.x + wing.x, bend.y + wing.y); lineTo(tip.x, tip.y); lineTo(bend.x - wing.x, bend.y - wing.y)
    }
    drawPath(path, Color(0xFF161616).copy(alpha = alpha), style = Stroke(radius * 0.087f,
        cap = StrokeCap.Round, join = StrokeJoin.Round))
}

private class RoomPointBatch(val color: Int, val points: List<RoomPreviewPoint>) {
    val coordinates = FloatArray(points.size * 2)
}

@Composable
private fun RoomPointPreview(cloud: RoomPreviewCloud, modifier: Modifier, interactive: Boolean = false,
                            emptyMessage: String? = null) {
    var yaw by remember { mutableFloatStateOf(0.65f) }
    var pitch by remember { mutableFloatStateOf(0.35f) }
    var zoom by remember { mutableFloatStateOf(1f) }
    // Capture prepares bounds and batches off the UI thread before publication.
    val bounds = cloud.drawingBounds
    val batches = remember(cloud) {
        cloud.drawingGroups.map { (color, group) -> RoomPointBatch(color, group) }
    }
    val painter = remember { Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeCap = Paint.Cap.ROUND } }
    Box(modifier, contentAlignment = Alignment.Center) {
        if (bounds == null) Text(emptyMessage ?: "To generate preview", color = Color.White.copy(alpha = 0.5f), fontSize = 10.sp,
            maxLines = 1, softWrap = false, textAlign = TextAlign.Center)
        else Canvas(Modifier.fillMaxSize().then(if (interactive) Modifier.pointerInput(Unit) {
            detectTransformGestures { _, pan, scale, _ ->
                yaw += pan.x * 0.012f; pitch = (pitch + pan.y * 0.012f).coerceIn(-1.3f, 1.3f)
                zoom = (zoom * scale).coerceIn(0.4f, 3f)
            }
        } else Modifier)) {
            val scale = min(size.width, size.height) * 0.72f * zoom / bounds[3]
            val cy = cos(yaw); val sy = sin(yaw); val cp = cos(pitch); val sp = sin(pitch)
            val canvas = drawContext.canvas.nativeCanvas
            painter.strokeWidth = max(1.7f, min(size.width, size.height) / 57f)
            for (batch in batches) {
                batch.points.forEachIndexed { i, point ->
                    val x = point.x - bounds[0]; val y = point.y - bounds[1]; val z = point.z - bounds[2]
                    val rx = cy * x + sy * z
                    val rz = -sy * x + cy * z
                    batch.coordinates[i * 2] = center.x + rx * scale
                    batch.coordinates[i * 2 + 1] = center.y - (cp * y - sp * rz) * scale
                }
                painter.color = batch.color
                canvas.drawPoints(batch.coordinates, painter)
            }
        }
    }
}
