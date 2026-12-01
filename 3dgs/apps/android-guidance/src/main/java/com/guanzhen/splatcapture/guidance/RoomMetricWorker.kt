package com.guanzhen.splatcapture.guidance

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Message
import android.os.Messenger
import android.os.RemoteException
import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Main-process bridge. One bounded RGB request, one reply; camera/pose handles never cross IPC. */
internal class RoomMetricWorker(context: Context) {
    private class Request(val id: Int, val result: CompletableDeferred<FloatArray?> = CompletableDeferred())
    private val app = context.applicationContext
    private var waiting: CompletableDeferred<Messenger?>? = null
    private var endpoint: Messenger? = null
    private var pending: Request? = null
    private var nextId = 1
    private var bound = false
    private var disabled = false
    val isAvailable get() = !disabled
    private val responses = Messenger(Handler(Looper.getMainLooper()) { message ->
        val request = pending
        if (message.what == RoomDepthWire.RESULT && message.sendingUid == app.applicationInfo.uid &&
            request != null && message.arg1 == request.id) {
            request.result.complete(message.data.getFloatArray(RoomDepthWire.DEPTH)?.takeIf {
                it.size == RoomDepthWire.OUTPUT_WIDTH * RoomDepthWire.OUTPUT_HEIGHT
            })
        }
        true
    })
    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, service: IBinder) {
            if (!bound || disabled) return
            endpoint = Messenger(service).also { waiting?.complete(it) }
        }
        override fun onServiceDisconnected(name: ComponentName) { unavailable("worker-exited") }
        override fun onBindingDied(name: ComponentName) { unavailable("worker-binding-died") }
        override fun onNullBinding(name: ComponentName) { unavailable("worker-refused-binding") }
    }

    private fun connect(): CompletableDeferred<Messenger?> {
        val ready = CompletableDeferred<Messenger?>()
        waiting = ready
        bound = try {
            app.bindService(Intent(app, RoomMetricDepthService::class.java), connection,
                Context.BIND_AUTO_CREATE or Context.BIND_WAIVE_PRIORITY)
        } catch (_: RuntimeException) { false }
        if (!bound) unavailable("worker-unavailable")
        return ready
    }

    suspend fun infer(frame: PreviewRgbFrame): RoomMetricMap? = withContext(Dispatchers.Main.immediate) {
        if (disabled || pending != null || !RoomDepthWire.validPixels(frame.width, frame.height, frame.rgb.size))
            return@withContext null
        val service = endpoint ?: withTimeoutOrNull(2_500) { (waiting ?: connect()).await() }
        if (service == null) {
            unavailable("worker-start-timeout")
            return@withContext null
        }
        val request = Request(nextId++)
        pending = request
        try {
            val message = Message.obtain(null, RoomDepthWire.REQUEST, request.id, 0).apply {
                replyTo = responses
                data = Bundle().apply {
                    putInt(RoomDepthWire.WIDTH, frame.width)
                    putInt(RoomDepthWire.HEIGHT, frame.height)
                    putIntArray(RoomDepthWire.RGB, frame.rgb)
                }
            }
            service.send(message)
            val depth = withTimeoutOrNull(7_000) { request.result.await() }
            if (depth == null) {
                unavailable("no-depth-result")
                null
            } else RoomMetricMap(RoomDepthInput(frame, RoomDepthWire.OUTPUT_WIDTH, RoomDepthWire.OUTPUT_HEIGHT), depth)
        } catch (_: RemoteException) {
            unavailable("worker-ipc-failure")
            null
        } finally {
            if (pending === request) pending = null
        }
    }

    private fun unavailable(reason: String) {
        if (!disabled) Log.w("OfflineRoomPreview", "AI preview unavailable ($reason); keeping recording")
        close()
    }

    /** Main thread only. No native calls or waits on recorder teardown. */
    fun close() {
        disabled = true
        endpoint = null
        pending?.result?.complete(null)
        waiting?.complete(null)
        if (bound) {
            bound = false
            runCatching { app.unbindService(connection) }
        }
    }
}
