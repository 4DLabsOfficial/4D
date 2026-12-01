package com.guanzhen.splatcapture.guidance

import android.content.Context
import android.opengl.GLES20 as GL
import android.opengl.GLSurfaceView
import android.opengl.Matrix
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.compose.LocalLifecycleOwner
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.NumberFormat
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.*

@Composable
internal fun RoomCaptureReviewDialog(
    snapshot: RoomReviewSnapshot?, busy: Boolean, canContinue: Boolean, canUseVideo: Boolean,
    error: String?, onContinue: () -> Unit, onUseVideo: () -> Unit, onDiscard: () -> Unit,
) {
    var showCoverage by remember { mutableStateOf(false) }
    var showPath by remember { mutableStateOf(true) }
    var reset by remember { mutableIntStateOf(0) }
    var confirmDiscard by remember { mutableStateOf(false) }
    var rendererFailed by remember(snapshot) { mutableStateOf(false) }
    Dialog(onDismissRequest = { if (!busy && canContinue && !confirmDiscard) onContinue() },
        properties = DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false,
            decorFitsSystemWindows = false)) {
        Column(Modifier.fillMaxSize().background(Color(0xFF12191E))
            .windowInsetsPadding(WindowInsets.safeDrawing).padding(horizontal = 16.dp, vertical = 6.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Film Area Preview", color = Color.White, fontSize = 19.sp)
                    val count = snapshot?.cloud?.positions?.size?.div(3)
                    Text(if (count != null) "Synchronising folder · ${NumberFormat.getIntegerInstance().format(count)} Points · Non-final model"
                        else "Synchronising folder · No impact on original video.", color = Color.LightGray, fontSize = 11.sp)
                }
                if (snapshot != null && !rendererFailed) {
                    TextButton(onClick = { showCoverage = !showCoverage }) {
                        Text(if (showCoverage) "Real Color" else "Coverage", color = Color(0xFF96E5C6))
                    }
                    if (snapshot.path.isNotEmpty()) TextButton(onClick = { showPath = !showPath }) {
                        Text(if (showPath) "Hide Tracks" else "Show tracks", color = Color(0xFF96E5C6))
                    }
                    TextButton(onClick = { reset++ }) { Text("Reset Perspective", color = Color(0xFF96E5C6)) }
                }
            }
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                val owner = LocalLifecycleOwner.current
                if (snapshot != null && !rendererFailed) key(snapshot) {
                    val view = remember { mutableStateOf<RoomReviewSurface?>(null) }
                    DisposableEffect(view.value, owner) {
                        val surface = view.value
                        val observer = object : DefaultLifecycleObserver {
                            override fun onResume(owner: LifecycleOwner) { surface?.onResume() }
                            override fun onPause(owner: LifecycleOwner) { surface?.onPause() }
                        }
                        owner.lifecycle.addObserver(observer)
                        onDispose { owner.lifecycle.removeObserver(observer); surface?.onPause() }
                    }
                    AndroidView(
                        modifier = Modifier.fillMaxSize().semantics { contentDescription = "Three-dimensional clouds, drag and rotate, double-finger scaling." },
                        factory = { context ->
                            RoomReviewSurface(context, snapshot) { rendererFailed = true }.also { view.value = it }
                        },
                        update = { it.setOptions(showCoverage, showPath, reset) },
                    )
                } else if (busy) CircularProgressIndicator(color = Color(0xFF96E5C6))
                else Text("There is no space preview to display, and the video is still used properly", color = Color.LightGray)
            }
            val hint = error ?: if (showCoverage && snapshot != null && !rendererFailed)
                "Green: consistent observations from different perspectives Yellow: insufficient observations Gap: unrecognized"
            else "Drag rotation · Double-finger scaling · Preview does not represent the final reconstruction range"
            Text(hint, color = Color.LightGray, fontSize = 11.sp)
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                TextButton(enabled = !busy, onClick = { confirmDiscard = true }) {
                    Text("Give up the camera.", color = Color(0xFFFFA59A))
                }
                Spacer(Modifier.weight(1f))
                if (canContinue) OutlinedButton(enabled = !busy, onClick = onContinue) {
                    Text("Keep cleaning up.", color = Color.White)
                }
                Button(enabled = canUseVideo && !busy, onClick = onUseVideo) { Text("Use video") }
            }
        }
        if (confirmDiscard) AlertDialog(onDismissRequest = { confirmDiscard = false },
            title = { Text("Give up this shot?") }, text = { Text("Only the unused video has been discarded.") },
            confirmButton = { TextButton(onClick = { confirmDiscard = false; onDiscard() }) { Text("Give up the camera.") } },
            dismissButton = { TextButton(onClick = { confirmDiscard = false }) { Text("Return Preview") } })
    }
}

/** Draw immutable XYZ/RGBA data on the GPU; gestures only change camera uniforms. */
internal class RoomReviewSurface(context: Context, snapshot: RoomReviewSnapshot, onFailure: () -> Unit) :
    GLSurfaceView(context) {
    private val renderer = ReviewRenderer(snapshot) { post { onFailure() } }
    private var yaw = 35f
    private var elevation = 58f
    private var distance = 1f
    private var lastX = 0f
    private var lastY = 0f
    private var coverage = false
    private var path = true
    private var resetCount = 0
    private var dragging = false
    private val pinch = ScaleGestureDetector(context, object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(detector: ScaleGestureDetector): Boolean {
            distance = (distance * detector.scaleFactor).coerceIn(0.5f, 5f)
            redraw()
            return true
        }
    })

    init {
        setEGLContextClientVersion(2)
        setEGLConfigChooser(8, 8, 8, 8, 16, 0)
        setRenderer(renderer)
        renderMode = RENDERMODE_WHEN_DIRTY
        isClickable = true
    }

    fun setOptions(coverage: Boolean, path: Boolean, resetCount: Int) {
        if (this.coverage == coverage && this.path == path && this.resetCount == resetCount) return
        if (this.resetCount != resetCount) { yaw = 35f; elevation = 58f; distance = 1f }
        this.coverage = coverage; this.path = path; this.resetCount = resetCount
        redraw()
    }

    private fun redraw() {
        val state = ReviewCamera(yaw, elevation, distance, coverage, path)
        queueEvent { renderer.camera = state }
        requestRender()
    }

    override fun performClick(): Boolean = super.performClick()
    override fun onTouchEvent(event: MotionEvent): Boolean {
        pinch.onTouchEvent(event)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> { lastX = event.x; lastY = event.y; dragging = true }
            MotionEvent.ACTION_POINTER_DOWN, MotionEvent.ACTION_POINTER_UP -> dragging = false
            MotionEvent.ACTION_MOVE -> if (event.pointerCount == 1 && !pinch.isInProgress) {
                if (dragging) {
                    yaw = (yaw + (event.x - lastX) * 0.25f) % 360f
                    elevation = (elevation + (event.y - lastY) * 0.25f).coerceIn(-78f, 88f)
                    redraw()
                }
                lastX = event.x; lastY = event.y; dragging = true
            }
            MotionEvent.ACTION_UP -> { dragging = false; performClick() }
            MotionEvent.ACTION_CANCEL -> dragging = false
        }
        return true
    }
}

private data class ReviewCamera(val yaw: Float = 35f, val elevation: Float = 58f, val zoom: Float = 1f,
                                val coverage: Boolean = false, val path: Boolean = true)

private class ReviewRenderer(private val snapshot: RoomReviewSnapshot, private val onFailure: () -> Unit) :
    GLSurfaceView.Renderer {
    private fun floats(values: FloatArray) = ByteBuffer.allocateDirect(values.size * 4)
        .order(ByteOrder.nativeOrder()).asFloatBuffer().apply { put(values); position(0) }
    private fun bytes(values: ByteArray) = ByteBuffer.allocateDirect(values.size).apply { put(values); position(0) }
    private val count = snapshot.cloud.positions.size / 3
    private val buffers = IntArray(3)
    private val route by lazy { floats(snapshot.path) }
    private val bounds by lazy {
        val a = snapshot.cloud.positions
        val lo = FloatArray(3) { Float.POSITIVE_INFINITY }
        val hi = FloatArray(3) { Float.NEGATIVE_INFINITY }
        a.forEachIndexed { i, value ->
            val axis = i % 3; lo[axis] = min(lo[axis], value); hi[axis] = max(hi[axis], value)
        }
        val radius = sqrt((0..2).sumOf { (hi[it] - lo[it]).toDouble().pow(2) }).toFloat().coerceAtLeast(0.5f) * 0.5f
        floatArrayOf((hi[0] + lo[0]) / 2f, (hi[1] + lo[1]) / 2f, (hi[2] + lo[2]) / 2f, radius)
    }
    private val view = FloatArray(16)
    private val projection = FloatArray(16)
    private val combined = FloatArray(16)
    private var width = 1
    private var height = 1
    private var program = 0
    private var position = -1
    private var rgb = -1
    private var support = -1
    private var matrix = -1
    private var mode = -1
    private var pointSize = -1
    var camera = ReviewCamera()

    private fun shader(type: Int, code: String): Int {
        val shader = GL.glCreateShader(type)
        GL.glShaderSource(shader, code); GL.glCompileShader(shader)
        val status = IntArray(1)
        GL.glGetShaderiv(shader, GL.GL_COMPILE_STATUS, status, 0)
        check(status[0] == GL.GL_TRUE) { GL.glGetShaderInfoLog(shader) }
        return shader
    }

    override fun onSurfaceCreated(unused: GL10?, config: EGLConfig?) {
        program = 0
        try {
            GL.glClearColor(0.055f, 0.075f, 0.092f, 1f)
            GL.glEnable(GL.GL_DEPTH_TEST)
            val vs = shader(GL.GL_VERTEX_SHADER, """
                attribute vec3 p; attribute vec4 color; attribute float supported;
                uniform mat4 transform; uniform mediump float style; uniform float diameter;
                varying mediump vec4 col;
                void main() {
                    gl_Position = transform * vec4(p, 1.0);
                    gl_PointSize = diameter;
                    vec3 heat = mix(vec3(1.0, 0.70, 0.25), vec3(0.32, 0.88, 0.65), step(0.5, supported));
                    col = style > 1.5 ? vec4(0.24,0.78,1.0,1.0) : (style > 0.5 ? vec4(heat,1.0) : color);
                }
            """.trimIndent())
            val fs = shader(GL.GL_FRAGMENT_SHADER, """
                precision mediump float; varying mediump vec4 col; uniform mediump float style;
                void main() {
                    if (style < 1.5 && distance(gl_PointCoord, vec2(0.5)) > 0.5) discard;
                    gl_FragColor = col;
                }
            """.trimIndent())
            val linked = GL.glCreateProgram()
            GL.glAttachShader(linked, vs); GL.glAttachShader(linked, fs); GL.glLinkProgram(linked)
            GL.glDeleteShader(vs); GL.glDeleteShader(fs)
            val status = IntArray(1)
            GL.glGetProgramiv(linked, GL.GL_LINK_STATUS, status, 0)
            check(status[0] == GL.GL_TRUE) { GL.glGetProgramInfoLog(linked) }
            position = GL.glGetAttribLocation(linked, "p")
            rgb = GL.glGetAttribLocation(linked, "color")
            support = GL.glGetAttribLocation(linked, "supported")
            matrix = GL.glGetUniformLocation(linked, "transform")
            mode = GL.glGetUniformLocation(linked, "style")
            pointSize = GL.glGetUniformLocation(linked, "diameter")
            // Cache the immutable million-point snapshot on the GPU, not a
            // client-side stream sent again for every rotate or zoom event.
            GL.glGenBuffers(buffers.size, buffers, 0)
            check(buffers.all { it != 0 })
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[0])
            GL.glBufferData(GL.GL_ARRAY_BUFFER, count * 12, floats(snapshot.cloud.positions), GL.GL_STATIC_DRAW)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[1])
            GL.glBufferData(GL.GL_ARRAY_BUFFER, count * 4, bytes(snapshot.cloud.colors), GL.GL_STATIC_DRAW)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[2])
            GL.glBufferData(GL.GL_ARRAY_BUFFER, count,
                bytes(snapshot.cloud.covered ?: ByteArray(count)), GL.GL_STATIC_DRAW)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
            check(GL.glGetError() == GL.GL_NO_ERROR) { "Unable to upload the point cloud" }
            program = linked
        } catch (failure: Exception) {
            android.util.Log.w("RoomCaptureReview", "Cannot initialize the 3D preview", failure)
            onFailure()
        }
    }

    override fun onSurfaceChanged(unused: GL10?, width: Int, height: Int) {
        this.width = width.coerceAtLeast(1); this.height = height.coerceAtLeast(1)
        GL.glViewport(0, 0, width, height)
    }

    override fun onDrawFrame(unused: GL10?) {
        GL.glClear(GL.GL_COLOR_BUFFER_BIT or GL.GL_DEPTH_BUFFER_BIT)
        if (program == 0) return
        val (x, y, z, radius) = bounds
        val yaw = Math.toRadians(camera.yaw.toDouble()).toFloat()
        val elevation = Math.toRadians(camera.elevation.toDouble()).toFloat()
        val eye = radius * 3f
        Matrix.setLookAtM(view, 0, x + eye * cos(elevation) * sin(yaw), y + eye * sin(elevation),
            z + eye * cos(elevation) * cos(yaw), x, y, z, 0f, 1f, 0f)
        val half = radius * 1.06f / camera.zoom
        val aspect = width.toFloat() / height
        val w = half * max(1f, aspect)
        val h = half * max(1f, 1f / aspect)
        Matrix.orthoM(projection, 0, -w, w, -h, h, 0.01f, radius * 7f)
        Matrix.multiplyMM(combined, 0, projection, 0, view, 0)
        GL.glUseProgram(program)
        GL.glUniformMatrix4fv(matrix, 1, false, combined, 0)
        GL.glUniform1f(mode, if (camera.coverage) 1f else 0f)
        GL.glUniform1f(pointSize, (snapshot.cloud.voxelSize * height / (2f * h) * 1.55f).coerceIn(2f, 8f))
        GL.glEnableVertexAttribArray(position); GL.glEnableVertexAttribArray(rgb); GL.glEnableVertexAttribArray(support)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[0])
        GL.glVertexAttribPointer(position, 3, GL.GL_FLOAT, false, 0, 0)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[1])
        GL.glVertexAttribPointer(rgb, 4, GL.GL_UNSIGNED_BYTE, true, 0, 0)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, buffers[2])
        GL.glVertexAttribPointer(support, 1, GL.GL_UNSIGNED_BYTE, false, 0, 0)
        GL.glDrawArrays(GL.GL_POINTS, 0, count)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        GL.glDisableVertexAttribArray(rgb); GL.glDisableVertexAttribArray(support)
        if (camera.path && route.capacity() >= 6) {
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glUniform1f(mode, 2f)
            GL.glVertexAttribPointer(position, 3, GL.GL_FLOAT, false, 0, route)
            GL.glLineWidth(2f)
            GL.glDrawArrays(GL.GL_LINES, 0, route.capacity() / 3)
            GL.glEnable(GL.GL_DEPTH_TEST)
        }
        GL.glDisableVertexAttribArray(position)
    }
}
