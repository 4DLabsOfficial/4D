package com.guanzhen.splatcapture.guidance

import android.content.Context
import android.os.SystemClock
import android.util.Log
import java.util.function.Consumer
import kotlinx.coroutines.*

/** Experimental launcher diagnostic. Never inject its test image into a real scan. */
object RoomPreviewSmokeCheck {
    @JvmStatic
    fun start(context: Context, report: Consumer<String>): AutoCloseable {
        val worker = RoomMetricWorker(context)
        val job = CoroutineScope(Dispatchers.Main).launch {
            val started = SystemClock.elapsedRealtime()
            try {
                val pose = PreviewPose(floatArrayOf(1f, 0f, 0f, 0f, 0f, 1f, 0f, 0f,
                    0f, 0f, 1f, 0f, 0f, 0f, 0f, 1f))
                val width = 336
                val height = 252
                val k = PreviewIntrinsics(250f, 250f, 167.5f, 125.5f)
                val rgb = IntArray(width * height) { i -> (55 + (i / width + i % width / 3) % 160) * 0x010101 }
                val geometry = RoomMetricGeometry()
                val fusion = RoomVoxelFusion(0.025f, 80_000)
                repeat(2) { index ->
                    val frame = PreviewRgbFrame(1_200_000_000L * (index + 1), width, height, k, pose, rgb)
                    val depth = checkNotNull(worker.infer(frame)) { "no prediction" }
                    withContext(Dispatchers.Default) {
                        val result = geometry.project(depth)
                        check(result.points.size > 10_000)
                        fusion.integrate(result.points)
                    }
                }
                val points = (fusion.snapshot(22_000)?.positions?.size ?: 0) / 3
                check(points > 1_000)
                val elapsed = SystemClock.elapsedRealtime() - started
                Log.i("OfflineRoomPreview", "AI self-test passed: 2 frames, $points points, ${elapsed}ms")
                report.accept("AI Self-censored: two successive frames generated ${points} A preview point")
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (exception: Exception) {
                Log.w("OfflineRoomPreview", "AI self-test failed (${exception.javaClass.simpleName})")
                report.accept("AI Self-checking failed. See Device Log")
            } finally {
                worker.close()
            }
        }
        return AutoCloseable { job.cancel() }
    }
}
