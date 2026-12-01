package com.guanzhen.splatcapture.guidance

import android.app.Service
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Message
import android.os.Messenger
import android.os.Process
import android.os.RemoteException

internal object RoomDepthWire {
    const val REQUEST = 1
    const val RESULT = 2
    const val RGB = "rgb"
    const val WIDTH = "width"
    const val HEIGHT = "height"
    const val DEPTH = "metres"
    const val INPUT_LIMIT = 336
    const val OUTPUT_WIDTH = 336
    const val OUTPUT_HEIGHT = 252

    fun validPixels(width: Int, height: Int, size: Int) =
        width in 1..INPUT_LIMIT && height in 1..INPUT_LIMIT && size == width * height
}

/** Private :room_depth process. A native inference failure never kills the camera recorder. */
class RoomMetricDepthService : Service() {
    private lateinit var model: BundledRoomMetricModel
    private lateinit var thread: HandlerThread
    private lateinit var handler: Handler
    private lateinit var conduit: Messenger

    override fun onCreate() {
        super.onCreate()
        model = BundledRoomMetricModel(applicationContext)
        thread = HandlerThread("room-metric-inference", Process.THREAD_PRIORITY_BACKGROUND).apply { start() }
        handler = Handler(thread.looper, ::handle)
        conduit = Messenger(handler)
    }

    override fun onBind(intent: Intent?): IBinder = conduit.binder

    private fun handle(message: Message): Boolean {
        if (message.what != RoomDepthWire.REQUEST || message.sendingUid != applicationInfo.uid) return true
        val replyTo = message.replyTo ?: return true
        val input = message.data
        val width = input.getInt(RoomDepthWire.WIDTH)
        val height = input.getInt(RoomDepthWire.HEIGHT)
        val pixels = input.getIntArray(RoomDepthWire.RGB)
        val depth = if (pixels != null && RoomDepthWire.validPixels(width, height, pixels.size))
            model.infer(width, height, pixels) else null
        val response = Message.obtain(null, RoomDepthWire.RESULT, message.arg1, Process.myPid()).apply {
            data = Bundle().apply { if (depth != null) putFloatArray(RoomDepthWire.DEPTH, depth) }
        }
        try { replyTo.send(response) } catch (_: RemoteException) {
            // The activity was closed; no result or camera frame is kept on disk.
        }
        return true
    }

    override fun onDestroy() {
        handler.post { model.close() }
        thread.quitSafely()
        super.onDestroy()
    }
}
