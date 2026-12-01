package com.guanzhen.splatcapture.guidance

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.MediaRecorder
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.view.Surface
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import com.google.ar.core.Session
import com.google.ar.core.CameraConfigFilter
import com.google.ar.core.Config
import java.io.File
import java.util.UUID
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.*
import kotlinx.coroutines.android.asCoroutineDispatcher
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Camera2 -> MediaRecorder input Surface -> MP4. Preview rendering never enters
 * the encoder. Follows ARCore's SharedCamera callback/surface protocol:
 * https://developers.google.com/ar/develop/java/camera-sharing
 *
 * SceneView is held at CREATED until Camera2's onActive; it must not auto-resume
 * ARCore before the shared capture session is running. No setRepeatingRequest is
 * made while ARCore owns the camera. Phones that reject this stream combination
 * use the existing CameraX raw-camera activity instead, NEVER scan-video export.
 */
class SharedCameraVideo(private val activity: Activity) : LifecycleOwner {
    private val registry = LifecycleRegistry(this).apply { currentState = Lifecycle.State.CREATED }
    override val lifecycle: Lifecycle get() = registry
    private val thread = HandlerThread("original-camera-video").apply { start() }
    private val handler = Handler(thread.looper)
    private val cameraDispatcher = handler.asCoroutineDispatcher("original-camera-video")
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val commands = Mutex()
    private val generation = AtomicLong()
    private var foreground = false
    @Volatile private var closed = false
    private var arSession: Session? = null
    // These hardware objects are confined to cameraDispatcher, including callbacks.
    private var device: CameraDevice? = null
    private var captureSession: CameraCaptureSession? = null
    private var recorder: MediaRecorder? = null
    private var output: File? = null
    private var didStart = false
    private var deviceClosed: CompletableDeferred<Unit>? = null
    private var sensorOrientation = 90
    private val preferences = activity.getSharedPreferences(CameraVideoPolicy.PREFERENCE_FILE, Activity.MODE_PRIVATE)

    var quality by mutableStateOf(CameraVideoPolicy.Quality.fromStored(
        preferences.getString(CameraVideoPolicy.PREFERENCE_QUALITY, null))); private set
    var availableQualities by mutableStateOf<List<CameraVideoPolicy.Quality>>(emptyList()); private set
    var recordingProfile by mutableStateOf<CameraVideoPolicy.Profile?>(null); private set

    var ready by mutableStateOf(false); private set
    var recording by mutableStateOf(false); private set
    var busy by mutableStateOf(false); private set
    var finishedVideo by mutableStateOf<File?>(null); private set
    var error by mutableStateOf<String?>(null); private set
    var startedAt = 0L; private set
    var reviewPaused by mutableStateOf(false); private set
    private var reviewStartMs = 0L
    private var pausedReviewMs = 0L
    var rotationHint = 0; private set
    val canFinish: Boolean get() = finishedVideo != null ||
        (recording && recordedElapsedMs() >= CameraVideoPolicy.MIN_DURATION_MS)

    fun recordedElapsedMs(): Long {
        if (startedAt == 0L) return 0L
        val end = if (reviewPaused) reviewStartMs else SystemClock.elapsedRealtime()
        return (end - startedAt - pausedReviewMs).coerceAtLeast(0L)
    }

    fun attach(session: Session) {
        arSession = session
        openIfNeeded()
    }

    fun resume() { foreground = true; openIfNeeded() }

    /** Reconfigure only before recording, with ARCore paused and the old camera closed. */
    suspend fun selectQuality(selected: CameraVideoPolicy.Quality) {
        check(!closed && !busy && !recording && finishedVideo == null)
        check(selected in availableQualities)
        if (quality == selected && error == null) return
        busy = true
        try {
            commands.withLock {
                // A record-start callback can finish while we await this lock.
                // Never close a newly started recording on a stale chip tap.
                check(!closed && foreground && !recording && finishedVideo == null)
                ready = false
                error = null
                recordingProfile = null
                generation.incrementAndGet()
                registry.currentState = Lifecycle.State.CREATED
                quality = selected
                preferences.edit().putString(CameraVideoPolicy.PREFERENCE_QUALITY, selected.name).apply()
                withContext(cameraDispatcher) { releaseHardware(discard = false) }
            }
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { error = "The camera has not been released. Please exit and try again." }
        finally { busy = false }
        openIfNeeded()
    }

    fun pause() {
        if (closed) return
        foreground = false
        generation.incrementAndGet()
        registry.currentState = Lifecycle.State.CREATED // Pause ARCore BEFORE closing Camera2.
        ready = false
        scope.launch {
            if (recording) {
                // Preserve a valid clip when the user backgrounds the app; never upload a
                // partial MP4 or silently restart/append to an interrupted camera session.
                runCatching { finish() }.onFailure { error = "The shooting has been interrupted. Please reshoot or use the normal camera." }
            } else {
                runCatching {
                    commands.withLock { withContext(cameraDispatcher) { releaseHardware(discard = false) } }
                }.onFailure { error = "The camera release is not complete, please try again after closing the camera page" }
            }
            if (foreground) openIfNeeded()
        }
    }

    private fun openIfNeeded() {
        val session = arSession ?: return
        if (!foreground || closed || busy || ready || recording || finishedVideo != null || error != null) return
        busy = true
        recordingProfile = null
        val ticket = generation.get()
        scope.launch {
            try {
                commands.withLock {
                    val profile = withContext(cameraDispatcher) { openHardware(session, ticket) }
                    if (!foreground || closed || generation.get() != ticket) {
                        withContext(cameraDispatcher) { releaseHardware(discard = false) }
                    } else {
                        // onActive already fired; SceneView now resumes ARCore and renders.
                        registry.currentState = Lifecycle.State.RESUMED
                        recordingProfile = profile
                        ready = true
                    }
                }
            } catch (_: TimeoutCancellationException) {
                failOpening(ticket)
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (_: Exception) {
                failOpening(ticket)
            } finally {
                busy = false
                // Resume may arrive while an old open is being cancelled/closed.
                if (foreground && !closed && error == null && !ready && !recording && finishedVideo == null) openIfNeeded()
            }
        }
    }

    private suspend fun failOpening(ticket: Long) {
        registry.currentState = Lifecycle.State.CREATED
        val wasCurrent = generation.compareAndSet(ticket, ticket + 1)
        commands.withLock { withContext(cameraDispatcher) { runCatching { releaseHardware(discard = false) } } }
        if (foreground && wasCurrent)
            error = "Selected ${quality.label} Could not start the guide and video-sharing camera. Please select another video specification or try again; no automatic drop-off"
    }

    @Suppress("DEPRECATION")
    private suspend fun openHardware(session: Session, ticket: Long): CameraVideoPolicy.Profile {
        check(ContextCompat.checkSelfPermission(activity, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED)
        check(device == null && recorder == null)
        val manager = activity.getSystemService(CameraManager::class.java)
        val cameraId = session.cameraConfig.cameraId
        val characteristics = manager.getCameraCharacteristics(cameraId)
        check(characteristics.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK)
        sensorOrientation = characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: error("Missing sensor orientation")
        val sizes = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?.getOutputSizes(MediaRecorder::class.java)?.map { it.width to it.height } ?: emptyList()
        val profiles = NativeCameraVideoProfiles.read(cameraId, characteristics)
        withContext(Dispatchers.Main.immediate) {
            if (!closed && generation.get() == ticket) availableQualities = CameraVideoPolicy.Quality.entries.filter { selected ->
                profiles.any { CameraVideoPolicy.matchesSize(selected, it.width, it.height) }
            }
        }
        val currentConfig = session.cameraConfig
        val configs = session.getSupportedCameraConfigs(CameraConfigFilter(session)).filter { it.cameraId == cameraId }
        val compatibleFps = configs.map { it.fpsRange.upper }.toSet()
        val profile = CameraVideoPolicy.profiles(quality, profiles, sizes, compatibleFps,
            currentConfig.fpsRange.upper).firstOrNull() ?: error("No compatible native recording profile")
        // The recording SIZE comes from the user's choice and native encoder profile,
        // never ARCore textureSize. Only the sensor cadence must remain compatible.
        val arConfig = configs.firstOrNull { it.fpsRange.upper == profile.frameRate &&
            it.textureSize == currentConfig.textureSize && it.imageSize == currentConfig.imageSize }
            ?: configs.first { it.fpsRange.upper == profile.frameRate }
        if (arConfig != currentConfig) session.cameraConfig = arConfig
        // A camera profile change must not re-enable ARCore Depth for this build.
        if (session.config.depthMode != Config.DepthMode.DISABLED) {
            session.configure(session.config.apply { depthMode = Config.DepthMode.DISABLED })
        }
        val nativeFps = arConfig.fpsRange
        val directory = File(activity.externalCacheDir ?: activity.cacheDir, "guided-captures")
        check(directory.isDirectory || directory.mkdirs())
        output = File(directory, "camera_${System.currentTimeMillis()}_${UUID.randomUUID()}.mp4")
        val nativeRecorder = MediaRecorder()
        recorder = nativeRecorder // Retain ownership even if 4K/8K prepare() fails.
        nativeRecorder.apply {
            setVideoSource(MediaRecorder.VideoSource.SURFACE)
            setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            setVideoEncoder(profile.videoCodec)
            setVideoSize(profile.width, profile.height)
            setVideoFrameRate(profile.frameRate)
            setVideoEncodingBitRate(profile.bitRate)
            // Start orientation is applied losslessly AFTER recording, so rotating
            // between preview initialization and the Record tap is handled correctly.
            setOrientationHint(0)
            setOutputFile(checkNotNull(output).absolutePath)
            setOnErrorListener { _, _, _ -> reportHardwareFailure(ticket) }
            prepare()
        }
        val videoSurface = checkNotNull(recorder).surface
        val shared = session.sharedCamera
        shared.setAppSurfaces(cameraId, listOf(videoSurface))
        val configured = CompletableDeferred<Unit>()
        val closeSignal = CompletableDeferred<Unit>()
        deviceClosed = closeSignal
        val stateCallback = object : CameraDevice.StateCallback() {
            override fun onOpened(camera: CameraDevice) {
                if (closed || generation.get() != ticket) {
                    camera.close()
                    configured.completeExceptionally(IllegalStateException("Camera opening interrupted"))
                    return
                }
                device = camera
                try {
                    val surfaces = shared.arCoreSurfaces.toMutableList().apply { add(videoSurface) }
                    val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                        surfaces.forEach { addTarget(it) }
                        val ranges = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES).orEmpty()
                        if (nativeFps in ranges) set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, nativeFps)
                    }.build()
                    val callbacks = object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(capture: CameraCaptureSession) {
                            if (closed || generation.get() != ticket) {
                                capture.close()
                                configured.completeExceptionally(IllegalStateException("Camera configuration interrupted"))
                                return
                            }
                            captureSession = capture
                            try {
                                // ARCore is still paused at this point.
                                capture.setRepeatingRequest(request, null, handler)
                            } catch (exception: Exception) { configured.completeExceptionally(exception) }
                        }
                        override fun onActive(capture: CameraCaptureSession) {
                            if (closed || generation.get() != ticket) {
                                configured.completeExceptionally(IllegalStateException("Camera activation interrupted"))
                            } else configured.complete(Unit)
                        }
                        override fun onConfigureFailed(capture: CameraCaptureSession) {
                            capture.close()
                            configured.completeExceptionally(IllegalStateException("Shared stream combination rejected"))
                        }
                    }
                    camera.createCaptureSession(surfaces, shared.createARSessionStateCallback(callbacks, handler), handler)
                } catch (exception: Exception) { configured.completeExceptionally(exception) }
            }
            override fun onDisconnected(camera: CameraDevice) {
                camera.close()
                configured.completeExceptionally(IllegalStateException("Camera disconnected"))
                reportHardwareFailure(ticket)
            }
            override fun onError(camera: CameraDevice, code: Int) {
                camera.close()
                configured.completeExceptionally(IllegalStateException("Camera unavailable"))
                reportHardwareFailure(ticket)
            }
            override fun onClosed(camera: CameraDevice) { closeSignal.complete(Unit) }
        }
        manager.openCamera(cameraId, shared.createARDeviceStateCallback(stateCallback, handler), handler)
        withTimeout(10_000) { configured.await() }
        return profile
    }

    private fun reportHardwareFailure(ticket: Long) {
        scope.launch {
            // The opener handles failure/retry until onActive. This branch handles interruption afterwards.
            if (!closed && generation.get() == ticket && (ready || recording)) {
                generation.incrementAndGet()
                ready = false
                error = "Camera footage is interrupted, please re-shoot; no low frame scanning video will be used instead"
                registry.currentState = Lifecycle.State.CREATED
                if (recording) runCatching { finish() }
                else runCatching {
                    commands.withLock { withContext(cameraDispatcher) { releaseHardware(discard = false) } }
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    suspend fun start() = commands.withLock {
        check(ready && !recording && finishedVideo == null && !closed)
        val degrees = when (activity.windowManager.defaultDisplay.rotation) {
            Surface.ROTATION_90 -> 90
            Surface.ROTATION_180 -> 180
            Surface.ROTATION_270 -> 270
            else -> 0
        }
        rotationHint = CameraVideoPolicy.rotation(sensorOrientation, degrees)
        withContext(cameraDispatcher) { checkNotNull(recorder).start(); didStart = true }
        startedAt = SystemClock.elapsedRealtime()
        reviewStartMs = 0L
        pausedReviewMs = 0L
        reviewPaused = false
        recording = true
    }

    suspend fun pauseForReview() = commands.withLock {
        if (!recording || reviewPaused) return@withLock
        check(foreground && !closed)
        withContext(cameraDispatcher) { checkNotNull(recorder).pause() }
        reviewStartMs = SystemClock.elapsedRealtime()
        reviewPaused = true
    }

    suspend fun resumeAfterReview() = commands.withLock {
        if (!recording || !reviewPaused) return@withLock
        check(foreground && !closed)
        withContext(cameraDispatcher) { checkNotNull(recorder).resume() }
        pausedReviewMs += SystemClock.elapsedRealtime() - reviewStartMs
        reviewPaused = false
    }

    suspend fun finish(): File = commands.withLock {
        finishedVideo?.let { return@withLock it }
        check(recording) { "No original camera recording" }
        busy = true
        ready = false
        registry.currentState = Lifecycle.State.CREATED
        try {
            val video = withContext(cameraDispatcher) { releaseHardware(discard = false) }
            finishedVideo = checkNotNull(video) { "Camera did not produce a completed video" }
            finishedVideo!!
        } finally { recording = false; reviewPaused = false; busy = false }
    }

    suspend fun discard() = commands.withLock {
        registry.currentState = Lifecycle.State.CREATED
        ready = false
        withContext(cameraDispatcher) { releaseHardware(discard = true) }
        finishedVideo?.delete() // Only this user-discarded clip, never previous captures.
        finishedVideo = null
        recording = false
        reviewPaused = false
    }

    private suspend fun releaseHardware(discard: Boolean): File? {
        captureSession?.close()
        captureSession = null
        val camera = device
        device = null
        camera?.close()
        // Cleanup still releases the recorder if a vendor never sends onClosed.
        val cameraCloseError = if (camera == null) null else
            runCatching { withTimeout(3_000) { deviceClosed?.await() } }.exceptionOrNull()
        val file = output
        val started = didStart
        val activeRecorder = recorder
        recorder = null
        output = null
        didStart = false
        var completed = false
        try {
            if (started && activeRecorder != null) { activeRecorder.stop(); completed = true }
        } finally {
            activeRecorder?.release()
            // Unstarted placeholders and explicitly abandoned new clips are ours to remove.
            // A failed stop of a started clip is retained for recovery, never returned/uploaded.
            if (!started || discard) file?.delete()
        }
        if (cameraCloseError != null) throw cameraCloseError
        return if (completed && !discard) file else null
    }

    /** Close Camera2 before SceneView/ARCore native destruction, including activity exits. */
    fun close() {
        if (closed) return
        closed = true
        foreground = false
        generation.incrementAndGet()
        registry.currentState = Lifecycle.State.CREATED
        scope.cancel()
        runBlocking {
            withContext(cameraDispatcher) { runCatching { releaseHardware(discard = false) } }
        }
        registry.currentState = Lifecycle.State.DESTROYED
        thread.quitSafely()
    }
}
