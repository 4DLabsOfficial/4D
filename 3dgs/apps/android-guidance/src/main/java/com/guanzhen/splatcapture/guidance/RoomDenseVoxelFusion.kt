package com.guanzhen.splatcapture.guidance

import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * Test-only dense fusion: primitive rows and an index avoid one boxed key,
 * map node and cell object per sample. Coarsening compacts in place.
 * Calls are serialized by the owning capture.
 */
internal class RoomDenseVoxelFusion(initialSize: Float, private val maxCells: Int) {
    init { require(initialSize.isFinite() && initialSize >= 0.01f && maxCells in 8..1_250_000) }

    private var size = initialSize
    private var count = 0
    private var keys = LongArray(minOf(8_192, maxCells + 1))
    private var values = FloatArray(keys.size * FIELDS)
    private var firstCamera = IntArray(keys.size)
    private var covered = ByteArray(keys.size)
    private var slots = IntArray(16_384)
    private val cameras = ArrayList<PreviewPose>()

    private fun key(x: Float, y: Float, z: Float) =
        spatialKey(floor(x / size).toInt(), floor(y / size).toInt(), floor(z / size).toInt())

    private fun slot(key: Long): Int {
        var hash = (key xor (key ushr 33)) * -49064778989728563L
        hash = (hash xor (hash ushr 33)) * -4265267296055464877L
        val mask = slots.size - 1
        var bucket = (hash xor (hash ushr 33)).toInt() and mask
        while (slots[bucket] != 0 && keys[slots[bucket] - 1] != key) bucket = (bucket + 1) and mask
        return bucket
    }

    private fun growRows() {
        val limit = minOf(maxCells + 1, keys.size * 2)
        keys = keys.copyOf(limit)
        values = values.copyOf(limit * FIELDS)
        firstCamera = firstCamera.copyOf(limit)
        covered = covered.copyOf(limit)
    }

    private fun merge(to: Int, x: Float, y: Float, z: Float, r: Float, g: Float, b: Float, weight: Float) {
        val k = to * FIELDS
        val a = weight / (values[k + 6] + weight)
        values[k] += (x - values[k]) * a
        values[k + 1] += (y - values[k + 1]) * a
        values[k + 2] += (z - values[k + 2]) * a
        values[k + 3] += (r - values[k + 3]) * a
        values[k + 4] += (g - values[k + 4]) * a
        values[k + 5] += (b - values[k + 5]) * a
        values[k + 6] = (values[k + 6] + weight).coerceAtMost(64f)
    }

    private fun observe(index: Int, pose: PreviewPose, cameraId: Int) {
        if (covered[index] != 0.toByte()) return
        val oldId = firstCamera[index]
        if (oldId == 0) { firstCamera[index] = cameraId; return }
        if (oldId == cameraId) return
        val first = cameras[oldId - 1]
        if (first === pose || first.baseline(pose) < 0.12f) return
        val k = index * FIELDS
        val x = values[k]; val y = values[k + 1]; val z = values[k + 2]
        val ax = first.tx - x; val ay = first.ty - y; val az = first.tz - z
        val bx = pose.tx - x; val by = pose.ty - y; val bz = pose.tz - z
        val length = sqrt((ax * ax + ay * ay + az * az) * (bx * bx + by * by + bz * bz))
        if (length > 0f && (ax * bx + ay * by + az * bz) / length < 0.985f) covered[index] = 1
    }

    private fun coarsen() {
        size *= 1.25f
        slots.fill(0)
        val end = count
        count = 0
        for (from in 0 until end) {
            val k = from * FIELDS
            val key = key(values[k], values[k + 1], values[k + 2])
            val bucket = slot(key)
            val target = slots[bucket] - 1
            if (target >= 0) {
                merge(target, values[k], values[k + 1], values[k + 2], values[k + 3], values[k + 4],
                    values[k + 5], values[k + 6])
                if (covered[from] != 0.toByte()) covered[target] = 1
                if (firstCamera[target] == 0) firstCamera[target] = firstCamera[from]
            } else {
                val to = count++
                if (to != from) {
                    values.copyInto(values, to * FIELDS, k, k + FIELDS)
                    firstCamera[to] = firstCamera[from]
                    covered[to] = covered[from]
                }
                keys[to] = key
                slots[bucket] = to + 1
            }
        }
    }

    fun integrate(points: List<PreviewSample>, pose: PreviewPose) {
        val cameraId = if (cameras.size < 4_096) { cameras.add(pose); cameras.size } else 0
        for (p in points) {
            if (!p.x.isFinite() || !p.y.isFinite() || !p.z.isFinite() ||
                maxOf(abs(p.x), abs(p.y), abs(p.z)) > 100f || !p.weight.isFinite() || p.weight <= 0f) continue
            val key = key(p.x, p.y, p.z)
            var bucket = slot(key)
            val target = slots[bucket] - 1
            val r = ((p.rgb ushr 16) and 255).toFloat()
            val g = ((p.rgb ushr 8) and 255).toFloat()
            val b = (p.rgb and 255).toFloat()
            val weight = p.weight.coerceAtMost(64f)
            if (target >= 0) {
                merge(target, p.x, p.y, p.z, r, g, b, weight)
                observe(target, pose, cameraId)
                continue
            }
            if (count == keys.size) growRows()
            if ((count + 1) * 10 > slots.size * 7) {
                slots = IntArray(slots.size * 2)
                for (i in 0 until count) slots[slot(keys[i])] = i + 1
                bucket = slot(key)
            }
            val index = count++
            val k = index * FIELDS
            values[k] = p.x; values[k + 1] = p.y; values[k + 2] = p.z
            values[k + 3] = r; values[k + 4] = g; values[k + 5] = b; values[k + 6] = weight
            keys[index] = key
            slots[bucket] = index + 1
            firstCamera[index] = cameraId
            covered[index] = 0
            while (count > maxCells) coarsen()
        }
    }

    fun snapshot(maximum: Int, includeCoverage: Boolean = false): RoomVoxelBuffer? {
        require(maximum > 0)
        if (count == 0) return null
        val n = minOf(maximum, count)
        val positions = FloatArray(n * 3)
        val colors = ByteArray(n * 4)
        val coverage = if (includeCoverage) ByteArray(n) else null
        for (i in 0 until n) {
            val index = (i.toLong() * count / n).toInt()
            val k = index * FIELDS
            positions[3 * i] = values[k]; positions[3 * i + 1] = values[k + 1]; positions[3 * i + 2] = values[k + 2]
            for (c in 0..2) colors[4 * i + c] = values[k + 3 + c].roundToInt().coerceIn(0, 255).toByte()
            colors[4 * i + 3] = 255.toByte()
            coverage?.set(i, covered[index])
        }
        return RoomVoxelBuffer(positions, colors, size, coverage)
    }

    private companion object { const val FIELDS = 7 }
}
