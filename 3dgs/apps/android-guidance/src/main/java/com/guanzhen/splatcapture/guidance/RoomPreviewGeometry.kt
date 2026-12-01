package com.guanzhen.splatcapture.guidance

import kotlin.math.*

internal data class PreviewIntrinsics(val fx: Float, val fy: Float, val cx: Float, val cy: Float) {
    fun scaled(sx: Float, sy: Float) = PreviewIntrinsics(fx * sx, fy * sy,
        (cx + 0.5f) * sx - 0.5f, (cy + 0.5f) * sy - 0.5f)
}

/** Raw camera coordinates are OpenGL-style: the camera looks along its local -Z. */
internal class PreviewPose(matrix: FloatArray) {
    private val m = matrix.copyOf()
    val tx get() = m[12]
    val ty get() = m[13]
    val tz get() = m[14]
    fun forwardSimilarity(other: PreviewPose) = m[8] * other.m[8] + m[9] * other.m[9] + m[10] * other.m[10]
    fun baseline(other: PreviewPose) = sqrt((tx - other.tx).pow(2) + (ty - other.ty).pow(2) + (tz - other.tz).pow(2))

    fun sample(x: Float, y: Float, z: Float, rgb: Int, weight: Float) = PreviewSample(
        m[0] * x + m[4] * y + m[8] * z + tx,
        m[1] * x + m[5] * y + m[9] * z + ty,
        m[2] * x + m[6] * y + m[10] * z + tz, rgb, weight)

    fun worldToCamera(x: Float, y: Float, z: Float): FloatArray {
        val dx = x - tx; val dy = y - ty; val dz = z - tz
        return floatArrayOf(m[0] * dx + m[1] * dy + m[2] * dz,
            m[4] * dx + m[5] * dy + m[6] * dz, m[8] * dx + m[9] * dy + m[10] * dz)
    }

}

internal data class PreviewSample(val x: Float, val y: Float, val z: Float, val rgb: Int, val weight: Float)
/** Packed geometry produced by our own depth model and voxel fusion. */
internal data class RoomVoxelBuffer(val positions: FloatArray, val colors: ByteArray, val voxelSize: Float,
                                    val covered: ByteArray? = null) {
    // Existing HUD uses only positions/colors. Do not spend frame time on unused normals.
    val normals: FloatArray by lazy { estimateLocalNormals(positions, voxelSize) }
}

internal fun spatialKey(x: Int, y: Int, z: Int) =
    ((x.toLong() and 0x1fffffL) shl 42) or ((y.toLong() and 0x1fffffL) shl 21) or (z.toLong() and 0x1fffffL)

/** Local tangent normals. Isolated or collinear samples have an unknown (zero) normal. */
private fun estimateLocalNormals(points: FloatArray, size: Float): FloatArray {
    fun bin(p: Float) = floor(p / size).toInt()
    val indices = HashMap<Long, Int>(points.size / 3)
    for (i in points.indices step 3) indices[spatialKey(bin(points[i]), bin(points[i + 1]), bin(points[i + 2]))] = i
    val out = FloatArray(points.size)
    val neighbors = IntArray(26)
    for (i in points.indices step 3) {
        val x = points[i]; val y = points[i + 1]; val z = points[i + 2]
        val ix = bin(x); val iy = bin(y); val iz = bin(z)
        var count = 0
        for (dz in -1..1) for (dy in -1..1) for (dx in -1..1) {
            if (dx == 0 && dy == 0 && dz == 0) continue
            val j = indices[spatialKey(ix + dx, iy + dy, iz + dz)] ?: continue
            val d2 = (points[j] - x).pow(2) + (points[j + 1] - y).pow(2) + (points[j + 2] - z).pow(2)
            if (d2 in (size * 0.35f).pow(2)..(size * 1.8f).pow(2)) neighbors[count++] = j
        }
        var score = 0.45f * 0.45f
        var nx = 0f; var ny = 0f; var nz = 0f
        for (a in 0 until count) for (b in a + 1 until count) {
            val p = neighbors[a]; val q = neighbors[b]
            val ax = points[p] - x; val ay = points[p + 1] - y; val az = points[p + 2] - z
            val bx = points[q] - x; val by = points[q + 1] - y; val bz = points[q + 2] - z
            val cx = ay * bz - az * by; val cy = az * bx - ax * bz; val cz = ax * by - ay * bx
            val norm2 = cx * cx + cy * cy + cz * cz
            val s = norm2 / ((ax * ax + ay * ay + az * az) * (bx * bx + by * by + bz * bz))
            if (s > score) {
                score = s
                val sign = if (cx * x + cy * y + cz * z > 0f) -1f else 1f
                val scale = sign / sqrt(norm2)
                nx = cx * scale; ny = cy * scale; nz = cz * scale
            }
        }
        out[i] = nx; out[i + 1] = ny; out[i + 2] = nz
    }
    return out
}

internal data class PreviewRgbFrame(
    val timestamp: Long, val width: Int, val height: Int, val intrinsics: PreviewIntrinsics,
    val pose: PreviewPose, val rgb: IntArray,
)

/** Memory-bounded, confidence-weighted spatial fusion. Coarsen instead of dropping old rooms. */
internal class RoomVoxelFusion @JvmOverloads constructor(initialSize: Float = 0.05f, private val maxCells: Int = 32_000,
                               private val trackCoverage: Boolean = false) {
    private class Cell(var x: Float, var y: Float, var z: Float, var r: Float, var g: Float, var b: Float, var w: Float) {
        var camera: PreviewPose? = null
        var covered = false

        fun merge(incoming: Cell) {
            val a = incoming.w / (w + incoming.w)
            x += (incoming.x - x) * a; y += (incoming.y - y) * a; z += (incoming.z - z) * a
            r += (incoming.r - r) * a; g += (incoming.g - g) * a; b += (incoming.b - b) * a
            w = (w + incoming.w).coerceAtMost(64f)
            covered = covered || incoming.covered
        }

        fun observe(from: PreviewPose?) {
            if (from == null || covered) return
            val first = camera
            if (first == null) {
                camera = from
                return
            }
            if (first === from || first.baseline(from) < 0.12f) return
            val ax = first.tx - x; val ay = first.ty - y; val az = first.tz - z
            val bx = from.tx - x; val by = from.ty - y; val bz = from.tz - z
            val lengths = sqrt((ax * ax + ay * ay + az * az) * (bx * bx + by * by + bz * bz))
            if (lengths > 0f && (ax * bx + ay * by + az * bz) / lengths < 0.985f) covered = true
        }
    }
    init { require(initialSize.isFinite() && initialSize >= 0.01f && maxCells >= 8) }
    var size = initialSize; private set
    private var cells = LinkedHashMap<Long, Cell>()
    private fun key(x: Float, y: Float, z: Float): Long {
        fun bin(v: Float) = floor(v / size).toInt()
        return spatialKey(bin(x), bin(y), bin(z))
    }
    private fun add(c: Cell, from: PreviewPose? = null) {
        val id = key(c.x, c.y, c.z)
        val existing = cells[id]
        val cell = if (existing == null) c.also { cells[id] = it } else existing.also { it.merge(c) }
        if (trackCoverage) cell.observe(from)
    }
    @JvmOverloads fun integrate(samples: List<PreviewSample>, from: PreviewPose? = null) {
        for (p in samples) {
            if (!p.x.isFinite() || !p.y.isFinite() || !p.z.isFinite() ||
                maxOf(abs(p.x), abs(p.y), abs(p.z)) > 100f || !p.weight.isFinite() || p.weight <= 0f) continue
            add(Cell(p.x, p.y, p.z, ((p.rgb ushr 16) and 255).toFloat(), ((p.rgb ushr 8) and 255).toFloat(),
                (p.rgb and 255).toFloat(), p.weight.coerceAtMost(64f)), from)
        }
        while (cells.size > maxCells) {
            size *= 2f
            val previous = cells
            cells = LinkedHashMap()
            previous.values.forEach { add(it) }
        }
    }
    @JvmOverloads fun snapshot(maximum: Int = 12_000, includeCoverage: Boolean = false): RoomVoxelBuffer? {
        require(maximum > 0)
        if (cells.isEmpty()) return null
        val count = min(cells.size, maximum)
        val positions = FloatArray(count * 3)
        val colors = ByteArray(count * 4)
        val coverage = if (includeCoverage) ByteArray(count) else null
        var index = 0
        cells.values.forEachIndexed { i, c ->
            if (index < count && i.toLong() == index.toLong() * cells.size / count) {
                positions[index * 3] = c.x; positions[index * 3 + 1] = c.y; positions[index * 3 + 2] = c.z
                colors[index * 4] = c.r.roundToInt().coerceIn(0, 255).toByte()
                colors[index * 4 + 1] = c.g.roundToInt().coerceIn(0, 255).toByte()
                colors[index * 4 + 2] = c.b.roundToInt().coerceIn(0, 255).toByte()
                colors[index * 4 + 3] = 255.toByte()
                if (c.covered) coverage?.set(index, 1)
                index++
            }
        }
        return RoomVoxelBuffer(positions, colors, size, coverage)
    }
}

internal data class RoomReviewSnapshot(val cloud: RoomVoxelBuffer, val path: FloatArray)

/** Track accepted depth camera positions; do not bridge long gaps or tracking jumps. */
internal class RoomReviewPath(private val limit: Int = 2048) {
    private data class Keyframe(val pose: PreviewPose, val timestamp: Long)
    private val keyframes = ArrayList<Keyframe>()

    fun add(pose: PreviewPose, timestamp: Long) {
        val previous = keyframes.lastOrNull()
        if (keyframes.size < limit &&
            (previous == null || previous.pose.baseline(pose) >= 0.15f || timestamp - previous.timestamp > 3_000_000_000L))
            keyframes.add(Keyframe(pose, timestamp))
    }

    fun segments(): FloatArray {
        val result = FloatArray((keyframes.size - 1).coerceAtLeast(0) * 6)
        var i = 0
        keyframes.zipWithNext().forEach { (a, b) ->
            if (b.timestamp - a.timestamp <= 3_000_000_000L && a.pose.baseline(b.pose) <= 2f) {
                result[i++] = a.pose.tx; result[i++] = a.pose.ty; result[i++] = a.pose.tz
                result[i++] = b.pose.tx; result[i++] = b.pose.ty; result[i++] = b.pose.tz
            }
        }
        return result.copyOf(i)
    }
}
