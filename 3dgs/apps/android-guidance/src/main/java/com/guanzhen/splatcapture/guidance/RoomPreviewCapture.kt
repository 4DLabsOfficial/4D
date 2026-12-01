package com.guanzhen.splatcapture.guidance

import android.content.Context
import android.graphics.ImageFormat
import android.media.Image
import android.os.SystemClock
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.google.ar.core.Frame
import com.google.ar.core.TrackingState
import kotlinx.coroutines.*
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

internal object RoomReviewBudget {
    const val STANDARD_LIVE_POINTS = 22_000
    const val DENSE_LIVE_POINTS = 100_000
    const val REVIEW_POINTS = 1_000_000
    const val REVIEW_CELLS = 1_250_000
    const val REVIEW_VOXEL_METRES = 0.018f
}

/** The model is the only depth source; ARCore supplies RGB, camera intrinsics, and pose. */
internal class RoomPreviewCapture(context: Context, private val useMetricPreview: Boolean,
                                  private val denseReview: Boolean = false) {
    private class Scan(denseReview: Boolean) {
        val geometry = RoomMetricGeometry(denseSampling = denseReview)
        private val dense = if (denseReview)
            RoomDenseVoxelFusion(RoomReviewBudget.REVIEW_VOXEL_METRES, RoomReviewBudget.REVIEW_CELLS) else null
        private val ordinary = if (!denseReview) RoomVoxelFusion(initialSize = 0.025f, maxCells = 80_000) else null
        val liveLimit = if (denseReview) RoomReviewBudget.DENSE_LIVE_POINTS else RoomReviewBudget.STANDARD_LIVE_POINTS
        fun integrate(points: List<PreviewSample>, pose: PreviewPose) {
            if (dense != null) dense.integrate(points, pose) else ordinary?.integrate(points, pose)
        }
        fun snapshot(maximum: Int, includeCoverage: Boolean = false) =
            dense?.snapshot(maximum, includeCoverage) ?: ordinary?.snapshot(maximum, includeCoverage)
        val path = if (denseReview) RoomReviewPath() else null
        val modelNotBefore = SystemClock.elapsedRealtime() + 500L
        var lastOffered = 0L
        var lastDiagnosticMs = -4_000L
        var lastImageWarningMs = -4_000L
    }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val metric = RoomMetricWorker(context)
    private var workerBusy = false
    private var active: Scan? = null
    private var lastScan: Scan? = null
    var cloud by mutableStateOf(RoomPreviewCloud.EMPTY); private set
    var previewMessage by mutableStateOf<String?>(null); private set

    fun start() {
        cloud = RoomPreviewCloud.EMPTY
        active = if (useMetricPreview) Scan(denseReview) else null
        lastScan = if (denseReview) active else null
        previewMessage = if (useMetricPreview) "Starting AI Preview" else "Video only · No Preview"
    }
    fun stop() { active = null }
    fun clear() { stop(); lastScan = null; cloud = RoomPreviewCloud.EMPTY; previewMessage = null }

    suspend fun reviewSnapshot(): RoomReviewSnapshot? {
        val scan = lastScan ?: return null
        return withContext(Dispatchers.Default) {
            synchronized(scan) {
                scan.snapshot(RoomReviewBudget.REVIEW_POINTS, includeCoverage = true)?.let {
                    RoomReviewSnapshot(it, scan.path?.segments() ?: FloatArray(0))
                }
            }
        }
    }
    fun close() {
        clear(); scope.cancel()
        metric.close()
    }

    /** Snapshot only a CPU colour frame before passing it to the isolated model worker. */
    fun offer(frame: Frame) {
        val scan = active ?: return
        if (!metric.isAvailable) {
            previewMessage = "AI Preview not available"
            return
        }
        val now = SystemClock.elapsedRealtime()
        val ts = frame.timestamp
        if (workerBusy || now < scan.modelNotBefore || ts <= 0L ||
            (scan.lastOffered > 0 && ts - scan.lastOffered < 800_000_000L) ||
            frame.camera.trackingState != TrackingState.TRACKING) return
        scan.lastOffered = ts
        val input = try {
            val matrix = FloatArray(16)
            frame.camera.pose.toMatrix(matrix, 0)
            frame.acquireCameraImage().use { readRgb(it, frame, PreviewPose(matrix)) }
        } catch (_: Exception) { null }
        if (input == null) {
            if (now - scan.lastImageWarningMs >= 4_000) {
                scan.lastImageWarningMs = now
                Log.i(TAG, "Camera CPU image or matching intrinsics not available")
                if (cloud.points.isEmpty()) previewMessage = "Waiting for camera footage"
            }
            return
        }

        if (cloud.points.isEmpty()) previewMessage = "AI Generating preview"
        workerBusy = true
        scope.launch {
            try {
                val depth = metric.infer(input)
                if (active !== scan) return@launch
                if (depth == null) {
                    // Preserve a previously rendered preview, but never substitute sparse AR points.
                    previewMessage = "AI Preview not available"
                    return@launch
                }
                val (projected, live) = withContext(Dispatchers.Default) {
                    val result = scan.geometry.project(depth)
                    val voxels = if (result.points.size >= 32) synchronized(scan) {
                        scan.integrate(result.points, input.pose)
                        scan.path?.add(input.pose, input.timestamp)
                        scan.snapshot(scan.liveLimit)
                    } else null
                    result to voxels?.let {
                        RoomPreviewCloud.from(it.positions, it.colors, scan.liveLimit).prepareDrawing()
                    }
                }
                if (active === scan) {
                    if (live != null) {
                        cloud = live
                        previewMessage = null
                    }
                    val done = SystemClock.elapsedRealtime()
                    if (done - scan.lastDiagnosticMs >= 4_000) {
                        scan.lastDiagnosticMs = done
                        Log.i(TAG, "source=ai-only accepted=${projected.points.size} displayed=${cloud.points.size} " +
                            "overlap=${projected.overlapMatches} aiFrameMs=${done - now}")
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                Log.w(TAG, "AI preview frame skipped: ${failure.javaClass.simpleName}")
            } finally {
                workerBusy = false
            }
        }
    }

    private fun readRgb(image: Image, frame: Frame, pose: PreviewPose): PreviewRgbFrame? {
        if (image.format != ImageFormat.YUV_420_888 || image.planes.size < 3) return null
        val intrinsics = frame.camera.imageIntrinsics
        val dim = intrinsics.imageDimensions
        if (dim[0] <= 0 || dim[1] <= 0) return null
        val imageAspect = image.width.toFloat() / image.height
        val intrinsicAspect = dim[0].toFloat() / dim[1]
        if (abs(imageAspect / intrinsicAspect - 1f) > 0.015f) return null
        val focal = intrinsics.focalLength
        val center = intrinsics.principalPoint
        if (focal[0] <= 0 || focal[1] <= 0) return null
        val scale = 336f / max(image.width, image.height)
        val w = (scale * image.width).roundToInt().coerceAtLeast(16)
        val h = (scale * image.height).roundToInt().coerceAtLeast(16)
        val y = image.planes[0]; val u = image.planes[1]; val v = image.planes[2]
        val color = IntArray(w * h)
        val yBuffer = y.buffer; val uBuffer = u.buffer; val vBuffer = v.buffer
        val yBase = yBuffer.position(); val uBase = uBuffer.position(); val vBase = vBuffer.position()
        for (j in 0 until h) {
            val oj = ((j + 0.5f) * image.height / h).toInt().coerceAtMost(image.height - 1)
            for (i in 0 until w) {
                val oi = ((i + 0.5f) * image.width / w).toInt().coerceAtMost(image.width - 1)
                val l = yBuffer.get(yBase + oj * y.rowStride + oi * y.pixelStride).toInt() and 255
                val cb = (uBuffer.get(uBase + oj / 2 * u.rowStride + oi / 2 * u.pixelStride).toInt() and 255) - 128
                val cr = (vBuffer.get(vBase + oj / 2 * v.rowStride + oi / 2 * v.pixelStride).toInt() and 255) - 128
                val yValue = (l - 16).coerceAtLeast(0) * 298
                val r = ((yValue + 409 * cr + 128) shr 8).coerceIn(0, 255)
                val g = ((yValue - 100 * cb - 208 * cr + 128) shr 8).coerceIn(0, 255)
                val b = ((yValue + 516 * cb + 128) shr 8).coerceIn(0, 255)
                color[j * w + i] = (r shl 16) or (g shl 8) or b
            }
        }
        val k = PreviewIntrinsics(focal[0], focal[1], center[0], center[1])
            .scaled(w.toFloat() / dim[0], h.toFloat() / dim[1])
        return PreviewRgbFrame(frame.timestamp, w, h, k, pose, color)
    }

    companion object {
        private const val TAG = "OfflineRoomPreview"
    }
}
