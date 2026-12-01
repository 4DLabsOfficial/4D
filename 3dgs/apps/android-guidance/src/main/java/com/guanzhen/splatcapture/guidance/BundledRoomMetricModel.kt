package com.guanzhen.splatcapture.guidance

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import android.util.Log
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.channels.FileChannel

/** Fixed-size, quantized indoor monocular depth. One local worker; no frame I/O or API calls. */
internal class BundledRoomMetricModel(context: Context) {
    private val assets = context.applicationContext.assets
    private class Engine(val session: OrtSession, val options: OrtSession.SessionOptions,
                         @Suppress("unused") val mappedModel: ByteBuffer) : AutoCloseable {
        override fun close() {
            try { session.close() } finally { options.close() }
        }
    }
    private var engine: Engine? = null
    private var attempted = false
    private var closed = false
    private val rgb by lazy { ByteBuffer.allocateDirect(3 * WIDTH * HEIGHT * Float.SIZE_BYTES)
        .order(ByteOrder.nativeOrder()).asFloatBuffer() }

    @Synchronized
    fun infer(width: Int, height: Int, pixels: IntArray): FloatArray? {
        if (closed || (attempted && engine == null)) return null
        return try {
            val environment = OrtEnvironment.getEnvironment()
            val model = engine ?: open(environment).also { engine = it }
            val input = RoomDepthRaster(width, height, WIDTH, HEIGHT)
            rgb.clear()
            input.fillRgb(pixels) { index, value -> rgb.put(index, value) }
            OnnxTensor.createTensor(environment, rgb, longArrayOf(1, 3, HEIGHT.toLong(), WIDTH.toLong())).use { tensor ->
                model.session.run(mapOf("rgb" to tensor)).use { result ->
                    val depth = (result[0] as OnnxTensor).floatBuffer
                    check(depth.remaining() == WIDTH * HEIGHT) { "Unexpected indoor depth output" }
                    FloatArray(depth.remaining()).also { depth.get(it) }
                }
            }
        } catch (failure: Exception) {
            disable(failure.javaClass.simpleName)
            null
        } catch (failure: LinkageError) {
            disable(failure.javaClass.simpleName)
            null
        }
    }

    private fun open(environment: OrtEnvironment): Engine {
        attempted = true
        val model = assets.openFd("room-metric-depth/room-depth-v2.onnx").use { asset ->
            asset.createInputStream().channel.use { channel ->
                channel.map(FileChannel.MapMode.READ_ONLY, asset.startOffset, asset.declaredLength)
            }
        }
        val options = OrtSession.SessionOptions()
        try {
            options.setIntraOpNumThreads(2)
            options.setInterOpNumThreads(1)
            options.addConfigEntry("session.intra_op.allow_spinning", "0")
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            // Keep SessionOptions and the mapped buffer alive for the entire session.
            return Engine(environment.createSession(model, options), options, model)
        } catch (failure: Throwable) {
            runCatching { options.close() }
            throw failure
        }
    }

    private fun disable(reason: String) {
        attempted = true
        Log.w("OfflineRoomPreview", "Bundled depth unavailable ($reason); recorder continues without preview")
        runCatching { engine?.close() }
        engine = null
    }

    @Synchronized
    fun close() {
        closed = true
        runCatching { engine?.close() }
        engine = null
    }

    companion object {
        private const val WIDTH = RoomDepthWire.OUTPUT_WIDTH
        private const val HEIGHT = RoomDepthWire.OUTPUT_HEIGHT
    }
}
