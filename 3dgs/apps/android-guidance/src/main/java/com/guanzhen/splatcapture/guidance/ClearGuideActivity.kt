package com.guanzhen.splatcapture.guidance

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.media.MediaMetadataRetriever
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.lifecycleScope
import com.google.ar.core.ArCoreApk
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex

private object GuidanceSessionGate { val mutex = Mutex() }

/** Room guidance, depth preview, and original recording without a vendor scan session. */
class ClearGuideActivity : ComponentActivity() {
    private var runtime by mutableStateOf<GuideRuntime?>(null)
    private var resumeGeneration by mutableIntStateOf(0)
    private var sessionLockHeld = false
    private var initializationStarted = false
    private var failure by mutableStateOf<String?>(null)
    private var returned = false
    private var captureStarting by mutableStateOf(false)
    private var handingOff by mutableStateOf(false)
    private val roomGuide by lazy {
        RoomGuideTracker(wallGuide = intent.getBooleanExtra("wallSweepGuide", false),
            matchWallPanorama = intent.getBooleanExtra("matchWallPanorama", false))
    }
    private val allowOrdinaryCapture get() = intent.getBooleanExtra("allowOrdinaryCapture", true)
    private val denseCaptureReview get() = intent.getBooleanExtra("denseCaptureReview", false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, window.decorView).apply {
            hide(WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContent { MaterialTheme { GuideContent() } }
    }

    override fun onResume() { super.onResume(); resumeGeneration++ }

    private fun initialize() {
        if (initializationStarted) return
        initializationStarted = true
        lifecycleScope.launch {
            GuidanceSessionGate.mutex.lock()
            var handedOver = false
            try {
                ensureActive()
                runtime = GuideRuntime(this@ClearGuideActivity,
                    compatible = intent.getBooleanExtra("offlinePreviewCompatibility", false),
                    denseReview = denseCaptureReview).also { lifecycle.addObserver(it) }
                sessionLockHeld = true
                handedOver = true
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (_: Exception) {
                failure = "Space-led startup failed. Please try again after closing the filming page."
            } finally {
                if (!handedOver) GuidanceSessionGate.mutex.unlock()
            }
        }
    }

    @Composable
    private fun GuideContent() {
        var permitted by remember { mutableStateOf(hasPermissions()) }
        var permissionRequested by rememberSaveable { mutableStateOf(false) }
        var permissionPending by rememberSaveable { mutableStateOf(false) }
        var installRequested by remember { mutableStateOf(false) }
        var arReady by remember { mutableStateOf(false) }
        val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            permissionPending = false
            permitted = hasPermissions()
            if (!permitted) returnForMissingPermissions()
        }
        LaunchedEffect(resumeGeneration, permitted) {
            if (returned) return@LaunchedEffect
            permitted = hasPermissions()
            when (GuidancePermissionFlow.next(permitted, permissionRequested, permissionPending)) {
                GuidancePermissionFlow.Action.REQUEST -> {
                    permissionRequested = true
                    permissionPending = true
                    // Entering guided capture is the user's action. Let Android
                    // show its consent dialog directly, without an extra page.
                    try {
                        permissionLauncher.launch(arrayOf(Manifest.permission.CAMERA) + if (Build.VERSION.SDK_INT <= 28)
                            arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE) else emptyArray())
                    } catch (_: Exception) {
                        permissionPending = false
                        returnForMissingPermissions()
                    }
                    return@LaunchedEffect
                }
                GuidancePermissionFlow.Action.WAIT -> return@LaunchedEffect
                GuidancePermissionFlow.Action.RETURN -> { returnForMissingPermissions(); return@LaunchedEffect }
                GuidancePermissionFlow.Action.START -> Unit
            }
            if (permitted) {
                try {
                    val status = ArCoreApk.getInstance().requestInstall(this@ClearGuideActivity, !installRequested)
                    arReady = status == ArCoreApk.InstallStatus.INSTALLED
                    installRequested = true
                    if (arReady) initialize()
                } catch (exception: Exception) {
                    failure = if (allowOrdinaryCapture) "The current device cannot be started ARCore Space-guided. You can still return to the selected video or use the normal filming."
                        else "Cannot start ARCore . Please update ARCore , and then try again, or return to select the video from the album."
                }
            }
        }
        if (!permitted) {
            GuidePreparing()
            return
        }
        val current = runtime
        if (!arReady || current == null) {
            val startupFailure = failure
            if (startupFailure == null) {
                GuidePreparing()
            } else {
                Column(Modifier.fillMaxSize().background(Color.Black).padding(24.dp),
                    verticalArrangement = Arrangement.Center,
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(startupFailure, color = Color.White)
                    Button(onClick = { finish() }) { Text("Back") }
                    if (allowOrdinaryCapture) Button(onClick = { ordinaryCapture() }) { Text("Common shooting (no space coverage)") }
                }
            }
            return
        }
        var delivering by remember { mutableStateOf(false) }
        var showExit by remember { mutableStateOf(false) }
        var showReview by remember { mutableStateOf(false) }
        var reviewOperating by remember { mutableStateOf(false) }
        var reviewError by remember { mutableStateOf<String?>(null) }
        var reviewSnapshot by remember { mutableStateOf<RoomReviewSnapshot?>(null) }
        var elapsed by remember { mutableLongStateOf(0) }
        var startedAt by remember { mutableLongStateOf(0) }
        val scope = rememberCoroutineScope()
        val capture = current.capture
        val videoRecorder = current.video
        LaunchedEffect(current) {
            while (true) {
                if (videoRecorder.recording && startedAt != 0L) elapsed = videoRecorder.recordedElapsedMs()
                delay(300)
            }
        }
        val openReview: () -> Unit = {
            if (!delivering && !reviewOperating && !showReview) {
                if (!denseCaptureReview || !videoRecorder.canFinish) showExit = true
                else {
                    reviewOperating = true
                    reviewError = null
                    reviewSnapshot = null
                    scope.launch {
                        try {
                            videoRecorder.pauseForReview()
                            elapsed = videoRecorder.recordedElapsedMs()
                            showReview = true
                            reviewSnapshot = capture.reviewSnapshot()
                        } catch (cancelled: CancellationException) { throw cancelled }
                        catch (_: Exception) {
                            if (showReview) reviewError = "3D The preview is not available for now and the original video is still available"
                            else {
                                failure = "We can’t hold the preview for now. We can continue using the original video."
                                showExit = true
                            }
                        } finally { reviewOperating = false }
                    }
                }
            }
        }
        val continueReview: () -> Unit = {
            if (!reviewOperating && videoRecorder.recording) {
                reviewOperating = true
                scope.launch {
                    try {
                        videoRecorder.resumeAfterReview()
                        showReview = false
                        reviewSnapshot = null
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (_: Exception) { reviewError = "We can’t continue the video for now, but we can still save the original video." }
                    finally { reviewOperating = false }
                }
            }
        }
        BackHandler(enabled = videoRecorder.recording || videoRecorder.finishedVideo != null || delivering || captureStarting) {
            if (!captureStarting) openReview()
        }
        val discard: () -> Unit = {
            showExit = false
            showReview = false
            delivering = true
            scope.launch { try { capture.stop(); videoRecorder.discard() } finally { finish() } }
        }
        val complete: () -> Unit = {
            if (!delivering && videoRecorder.canFinish) {
                delivering = true
                scope.launch {
                    try {
                        capture.stop()
                        val original = videoRecorder.finish()
                        withContext(Dispatchers.IO) {
                            val video = OrientedScanVideo.prepare(original, videoRecorder.rotationHint)
                            val duration = MediaMetadataRetriever().run {
                                try {
                                    setDataSource(video.absolutePath)
                                    val width = extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull() ?: 0
                                    val height = extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull() ?: 0
                                    val ms = extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0
                                    check(width > 0 && height > 0 && ms > 0) { "Invalid original RGB video" }
                                    check(CameraVideoPolicy.matchesSize(videoRecorder.quality, width, height)) {
                                        "Recorded video size does not match the selected quality"
                                    }
                                    ms
                                } finally { release() }
                            }
                            withContext(Dispatchers.Main) {
                                if (!returned) {
                                    returned = true
                                    setResult(Activity.RESULT_OK, Intent().apply {
                                        putExtra("capturePath", video.absolutePath)
                                        putExtra("captureFilename", video.name)
                                        putExtra("captureSize", video.length())
                                        putExtra("captureDurationMs", duration)
                                        putExtra("captureGuidanceEngine", "arcore_room_guide")
                                        putExtra("captureVideoSource", "camera2")
                                    })
                                    finish()
                                }
                            }
                        }
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (exception: Exception) {
                        failure = "Camera video is not saved, please try again; no scanned exported video will be used instead"
                        delivering = false
                    }
                }
            }
        }
        val startRecording: () -> Unit = {
            val roomGeometryReady = (roomGuide.canStart &&
                window.decorView.width > window.decorView.height &&
                resources.configuration.orientation == android.content.res.Configuration.ORIENTATION_LANDSCAPE)
            if (!captureStarting && !delivering && !handingOff && videoRecorder.ready && roomGeometryReady) {
                captureStarting = true
                scope.launch {
                    try {
                        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LOCKED
                        failure = null
                        videoRecorder.start()
                        Log.i("OfflineRoomPreview", "Camera2 recorder started")
                        startedAt = videoRecorder.startedAt
                        elapsed = 0
                        roomGuide.begin()
                        capture.start()
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (error: Exception) {
                        Log.w("OfflineRoomPreview", "Cannot start guided capture", error)
                        capture.stop()
                        runCatching { videoRecorder.discard() }
                        roomGuide.reset()
                        requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                        failure = if (allowOrdinaryCapture) "The camera footage is not active, please use normal footage" else "Camera video is not started, please return to try again"
                    } finally { captureStarting = false }
                }
            }
        }
        var confirmRestart by remember { mutableStateOf(false) }
        SharedCameraGuideView(modifier = Modifier.background(Color.Black),
            video = videoRecorder, onFailure = { failure = if (allowOrdinaryCapture) "Shared camera startup failed to save original image using common camera"
                else "Shared camera startup failed, please return to try again or select video from album" },
            onFrame = { session, frame ->
                val accepting = videoRecorder.recording && !videoRecorder.reviewPaused && !reviewOperating && !showReview
                runCatching { roomGuide.onFrame(session, frame, accepting) }
                    .onFailure { failure = if (allowOrdinaryCapture) "Space positioning is not available for now. Please move slowly or return to normal filming"
                        else "Spatial positioning is not available for now. Please move your mobile phone slowly or return to retest" }
                if (accepting) capture.offer(frame)
            }) {
                RoomGuideHud(
                    tracker = roomGuide, recording = videoRecorder.recording,
                    showStepIntro = !videoRecorder.reviewPaused && !reviewOperating && !showReview && !showExit && !confirmRestart,
                    hasVideo = videoRecorder.finishedVideo != null,
                    enabled = !delivering && !captureStarting && !handingOff && !videoRecorder.busy && !reviewOperating &&
                        (videoRecorder.recording || videoRecorder.finishedVideo != null || videoRecorder.ready),
                    navigationEnabled = !delivering && !captureStarting && !handingOff && !reviewOperating,
                    canFinish = videoRecorder.canFinish,
                    elapsedMs = elapsed,
                    resolution = videoRecorder.quality.label,
                    qualities = videoRecorder.availableQualities,
                    selectedQuality = videoRecorder.quality,
                    cloud = capture.cloud,
                    previewMessage = capture.previewMessage,
                    status = failure ?: videoRecorder.error ?: when {
                        delivering -> "Saving original camera video…"
                        captureStarting -> "Starting video…"
                        !videoRecorder.ready && videoRecorder.finishedVideo == null -> "Preparing cameras.…"
                        videoRecorder.finishedVideo != null -> "Videos are saved and can be used or re-recorded"
                        else -> null
                    },
                    onQuality = { quality -> scope.launch {
                        try { failure = null; videoRecorder.selectQuality(quality) }
                        catch (cancelled: CancellationException) { throw cancelled }
                        catch (_: Exception) { failure = "Video specification not completed. Try again." }
                    } },
                    onStart = startRecording,
                    onEnd = openReview,
                    onBack = { if (videoRecorder.recording || videoRecorder.finishedVideo != null) openReview() else finish() },
                    onRestart = { confirmRestart = true },
                )
                if (confirmRestart) AlertDialog(
                    onDismissRequest = { confirmRestart = false }, title = { Text("Reshooting?") },
                    text = { Text("Only this unsubmitted video was discarded and the task was not affected.") },
                    confirmButton = { TextButton(onClick = {
                        confirmRestart = false; captureStarting = true
                        scope.launch {
                            try {
                                capture.clear(); roomGuide.reset(); videoRecorder.discard()
                                elapsed = 0; startedAt = 0
                                requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                                videoRecorder.resume()
                            } catch (cancelled: CancellationException) { throw cancelled }
                            catch (_: Exception) { failure = "Camera restart not complete, please return and try again" }
                            finally { captureStarting = false }
                        }
                    }) { Text("Reshoot.") } },
                    dismissButton = { TextButton(onClick = { confirmRestart = false }) { Text("Continue with current filming") } },
                )
            if (allowOrdinaryCapture && (videoRecorder.error != null || failure != null) && !videoRecorder.recording && videoRecorder.finishedVideo == null) {
                Button(modifier = Modifier.align(Alignment.Center), enabled = !handingOff && !captureStarting,
                    onClick = { ordinaryCapture() }) { Text("It’s a regular shooting.") }
            }
            if (showExit) EndCaptureDialog(
                canComplete = videoRecorder.canFinish,
                onComplete = { showExit = false; complete() },
                onContinue = { showExit = false },
                onDiscard = discard,
            )
            if (showReview) RoomCaptureReviewDialog(
                snapshot = reviewSnapshot, busy = reviewOperating,
                canContinue = videoRecorder.recording, canUseVideo = videoRecorder.canFinish,
                error = reviewError,
                onContinue = continueReview,
                onUseVideo = { showReview = false; reviewSnapshot = null; complete() },
                onDiscard = discard,
            )
        }
    }

    private fun hasPermissions() = ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED &&
        (Build.VERSION.SDK_INT > 28 || ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED)

    private fun returnForMissingPermissions() {
        if (returned) return
        returned = true
        // Never fake a permission grant or loop after denial. Keep the upload
        // and ordinary capture features available on the main screen.
        val message = "Space steering privileges are not allowed. Please allow the camera to retry in the system settings"
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
        setResult(Activity.RESULT_CANCELED, Intent().putExtra("captureReason", message))
        finish()
    }

    private val ordinaryLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        setResult(it.resultCode, it.data); finish()
    }

    private fun ordinaryCapture() {
        if (!allowOrdinaryCapture || handingOff) return
        handingOff = true
        // ARCore/Camera2 must release the rear camera before CameraX opens it.
        // Do not launch two owners on the same device.
        runtime?.let { current ->
            current.capture.stop()
            current.video.close()
        }
        ordinaryLauncher.launch(Intent().setClassName(this, "com.guanzhen.splatcapture.GuidedCaptureActivity")
            .putExtra("rawCameraOnly", true))
    }

    override fun onDestroy() {
        roomGuide.close()
        val closing = runtime
        try {
            closing?.let { lifecycle.removeObserver(it); it.close() }
        } finally {
            runtime = null
            if (sessionLockHeld) {
                sessionLockHeld = false
                GuidanceSessionGate.mutex.unlock()
            }
            super.onDestroy()
        }
    }
}

@Composable
private fun EndCaptureDialog(
    canComplete: Boolean,
    onComplete: () -> Unit,
    onContinue: () -> Unit,
    onDiscard: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onContinue,
        shape = RoundedCornerShape(24.dp),
        title = { Text("Finish the shoot?") },
        text = { Text("The original video will be kept after the film is finished and will not contain the guide marks on the screen.") },
        confirmButton = {
            // A single vertical action group avoids the default dialog flow row
            // squeezing three long labels together on narrow phone screens.
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(
                    enabled = canComplete,
                    onClick = onComplete,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                    shape = RoundedCornerShape(14.dp),
                ) { Text("Finish and use video") }
                OutlinedButton(
                    onClick = onContinue,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                    shape = RoundedCornerShape(14.dp),
                ) { Text("Keep shooting.") }
                TextButton(
                    onClick = onDiscard,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("Give up the camera.") }
            }
        },
    )
}

@Composable
private fun GuidePreparing() {
    Box(Modifier.fillMaxSize().background(Color.Black), contentAlignment = Alignment.Center) {
        CircularProgressIndicator(color = Color.White)
    }
}

private class GuideRuntime(activity: Activity, compatible: Boolean, denseReview: Boolean) : DefaultLifecycleObserver {
    val capture = RoomPreviewCapture(activity, useMetricPreview = !compatible, denseReview = denseReview)
    val video = SharedCameraVideo(activity)
    override fun onResume(owner: LifecycleOwner) { video.resume() }
    override fun onPause(owner: LifecycleOwner) { capture.stop(); video.pause() }
    fun close() { capture.close(); video.close() }
}
