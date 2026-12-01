package com.guanzhen.splatcapture.guidance

import kotlin.math.*

/** Color and depth share this transform; letterbox inputs without stretching the camera. */
internal class RoomDepthRaster(val sourceWidth: Int, val sourceHeight: Int, val width: Int, val height: Int) {
    val scale = min(width.toFloat() / sourceWidth, height.toFloat() / sourceHeight)
    val xPad = (width - sourceWidth * scale) / 2f
    val yPad = (height - sourceHeight * scale) / 2f

    fun fillRgb(rgb: IntArray, set: (Int, Float) -> Unit) {
        require(rgb.size == sourceWidth * sourceHeight)
        val means = floatArrayOf(0.485f, 0.456f, 0.406f)
        val std = floatArrayOf(0.229f, 0.224f, 0.225f)
        val stride = width * height
        for (y in 0 until height) for (x in 0 until width) {
            // Replicate the edge into padding, which is ignored when reading the output.
            val sx = ((x + 0.5f - xPad) / scale - 0.5f).coerceIn(0f, sourceWidth - 1f)
            val sy = ((y + 0.5f - yPad) / scale - 0.5f).coerceIn(0f, sourceHeight - 1f)
            val ix = floor(sx).toInt(); val iy = floor(sy).toInt()
            val x2 = min(ix + 1, sourceWidth - 1); val y2 = min(iy + 1, sourceHeight - 1)
            val fx = sx - ix; val fy = sy - iy
            val tl = rgb[iy * sourceWidth + ix]; val tr = rgb[iy * sourceWidth + x2]
            val bl = rgb[y2 * sourceWidth + ix]; val br = rgb[y2 * sourceWidth + x2]
            for (channel in 0..2) {
                val shift = 16 - channel * 8
                fun intensity(rgb: Int) = (rgb ushr shift and 255) / 255f
                val a = intensity(tl) * (1f - fx) + intensity(tr) * fx
                val b = intensity(bl) * (1f - fx) + intensity(br) * fx
                set(channel * stride + y * width + x, (a * (1f - fy) + b * fy - means[channel]) / std[channel])
            }
        }
    }
}

internal class RoomDepthInput(val frame: PreviewRgbFrame, val width: Int, val height: Int) {
    private val raster = RoomDepthRaster(frame.width, frame.height, width, height)
    val scale get() = raster.scale
    val xPad get() = raster.xPad
    val yPad get() = raster.yPad
}

internal class RoomMetricMap(val input: RoomDepthInput, private val depth: FloatArray) {
    init { require(depth.size == input.width * input.height) }
    val frame get() = input.frame

    fun valueAt(x: Float, y: Float): Float? {
        if (!x.isFinite() || !y.isFinite() || x < 0f || y < 0f ||
            x > frame.width - 1f || y > frame.height - 1f) return null
        val xx = ((x + 0.5f) * input.scale + input.xPad - 0.5f).coerceIn(0f, input.width - 1f)
        val yy = ((y + 0.5f) * input.scale + input.yPad - 0.5f).coerceIn(0f, input.height - 1f)
        val ix = floor(xx).toInt(); val iy = floor(yy).toInt()
        val x2 = min(ix + 1, input.width - 1); val y2 = min(iy + 1, input.height - 1)
        val fx = xx - ix; val fy = yy - iy
        val a = depth[iy * input.width + ix] * (1f - fx) + depth[iy * input.width + x2] * fx
        val b = depth[y2 * input.width + ix] * (1f - fx) + depth[y2 * input.width + x2] * fx
        return (a * (1f - fy) + b * fy).takeIf { it.isFinite() && it in 0.20f..20f }
    }
}

/** Align and fuse only predicted depths; poses constrain overlap but never supply geometry. */
internal class RoomMetricGeometry(private val denseSampling: Boolean = false) {
    private enum class Reprojection { NOT_COMPARABLE, MATCHES, CONFLICTS }
    private data class Reference(val depth: RoomMetricMap, val scale: Float)
    data class Projection(val points: List<PreviewSample>, val overlapMatches: Int, val scale: Float)
    private val references = ArrayDeque<Reference>()
    private var samplePhase = 0

    fun project(map: RoomMetricMap): Projection {
        val current = map.frame
        while (references.firstOrNull()?.let { current.timestamp - it.depth.frame.timestamp > 5_500_000_000L } == true)
            references.removeFirst()
        val reference = references.asReversed().filter { item ->
            val older = item.depth.frame
            current.timestamp > older.timestamp && current.pose.forwardSimilarity(older.pose) > 0.70f &&
                current.pose.baseline(older.pose) < 0.8f
        }.maxByOrNull { item -> current.pose.forwardSimilarity(item.depth.frame.pose) -
            0.15f * current.pose.baseline(item.depth.frame.pose) }

        // Model outputs metres. Only small breathing corrections against overlapping
        // accepted AI frames are allowed; a single wrong depth map cannot set world scale.
        val scale = reference?.let { fitOverlapScale(it, map, 1f) } ?: 1f
        val k = current.intrinsics
        val stride = max(2, max(current.width, current.height) / 168)
        // Read half of the depth-map pixels, alternating the checkerboard
        // between frames. Keep the same edge/reprojection checks and cadence.
        val checkerboard = denseSampling && stride == 2
        val phase = samplePhase
        if (checkerboard) samplePhase = 1 - phase
        val points = ArrayList<PreviewSample>()
        var matched = 0
        var conflicting = 0
        var novel = 0
        for (y in stride until current.height - stride step (if (checkerboard) 1 else stride)) {
            val startX = stride + (if (checkerboard) (y + phase) and 1 else 0)
            for (x in startX until current.width - stride step stride) {
                val px = x.toFloat(); val py = y.toFloat()
                val predictedDepth = map.valueAt(px, py) ?: continue
                val z = predictedDepth * scale
                if (z !in 0.35f..12f || !continuous(map, px, py, predictedDepth, stride)) continue
                val p = current.pose.sample((px - k.cx) * z / k.fx, (k.cy - py) * z / k.fy, -z,
                    current.rgb[y * current.width + x], 0.42f)
                when (reference?.let { compareTo(it, p) } ?: Reprojection.NOT_COMPARABLE) {
                    Reprojection.CONFLICTS -> { conflicting++; continue }
                    Reprojection.MATCHES -> matched++
                    Reprojection.NOT_COMPARABLE -> novel++
                }
                points.add(p)
            }
        }

        if (conflicting >= 32 && conflicting > matched) {
            // Small unmatched strips at the edge of a bad frame are not new coverage.
            // A broad newly visible region may extend the map, but cannot seed overlap.
            if (novel * 3 < matched + conflicting + novel) return Projection(emptyList(), matched, scale)
            return Projection(points, matched, scale)
        }
        if (points.size >= 32) {
            references.addLast(Reference(map, scale))
            while (references.size > 3) references.removeFirst()
        }
        return Projection(points, matched, scale)
    }

    private fun fitOverlapScale(reference: Reference, map: RoomMetricMap, baseline: Float): Float? {
        val old = reference.depth.frame
        val current = map.frame
        if (current.pose.forwardSimilarity(old.pose) < 0.93f || current.pose.baseline(old.pose) > 0.35f) return null
        val oldK = old.intrinsics
        val k = current.intrinsics
        val cells = Array(12) { ArrayList<Float>() }
        var pairs = 0
        val stride = max(3, max(old.width, old.height) / 20)
        for (y in stride until old.height - stride step stride) for (x in stride until old.width - stride step stride) {
            val depth = reference.depth.valueAt(x.toFloat(), y.toFloat()) ?: continue
            if (!continuous(reference.depth, x.toFloat(), y.toFloat(), depth, 2)) continue
            val z = depth * reference.scale
            val world = old.pose.sample((x - oldK.cx) * z / oldK.fx, (oldK.cy - y) * z / oldK.fy, -z, 0, 1f)
            val position = current.pose.worldToCamera(world.x, world.y, world.z)
            val distance = -position[2]
            if (distance !in 0.35f..12f) continue
            val px = k.cx + k.fx * position[0] / distance
            val py = k.cy - k.fy * position[1] / distance
            val estimate = map.valueAt(px, py) ?: continue
            if (!continuous(map, px, py, estimate, 2)) continue
            val xCell = (px * 4 / current.width).toInt().coerceIn(0, 3)
            val yCell = (py * 3 / current.height).toInt().coerceIn(0, 2)
            cells[yCell * 4 + xCell].add(distance / estimate)
            pairs++
        }
        if (pairs < 30) return null
        val votes = cells.filter { it.size >= 3 }.map { it.median() }
        if (votes.size < 5) return null
        val scale = votes.median()
        if (scale / baseline !in 0.80f..1.25f) return null
        val tileAgreement = votes.count { abs(it / scale - 1f) <= 0.10f }
        val pairsAgreement = cells.sumOf { tile -> tile.count { abs(it / scale - 1f) <= 0.14f } }
        return scale.takeIf { tileAgreement * 4 >= votes.size * 3 && pairsAgreement * 4 >= pairs * 3 }
    }

    private fun continuous(map: RoomMetricMap, x: Float, y: Float, depth: Float, stride: Int): Boolean {
        val a = map.valueAt(x - stride, y) ?: return false
        val b = map.valueAt(x + stride, y) ?: return false
        val c = map.valueAt(x, y - stride) ?: return false
        val d = map.valueAt(x, y + stride) ?: return false
        return maxOf(abs(a - depth), abs(b - depth), abs(c - depth), abs(d - depth)) <= max(0.16f, depth * 0.17f)
    }

    private fun compareTo(reference: Reference, point: PreviewSample): Reprojection {
        val older = reference.depth.frame
        val p = older.pose.worldToCamera(point.x, point.y, point.z)
        val z = -p[2]
        if (z <= 0.25f) return Reprojection.NOT_COMPARABLE
        val k = older.intrinsics
        val x = k.cx + k.fx * p[0] / z; val y = k.cy - k.fy * p[1] / z
        if (x < 3f || y < 3f || x >= older.width - 3f || y >= older.height - 3f) return Reprojection.NOT_COMPARABLE
        val predicted = reference.depth.valueAt(x, y) ?: return Reprojection.NOT_COMPARABLE
        if (!continuous(reference.depth, x, y, predicted, 2)) return Reprojection.NOT_COMPARABLE
        return if (abs(predicted * reference.scale - z) > max(0.20f, z * 0.14f))
            Reprojection.CONFLICTS else Reprojection.MATCHES
    }

    private fun List<Float>.median(): Float {
        val entries = sorted()
        return (entries[entries.size / 2] + entries[(entries.size - 1) / 2]) * 0.5f
    }
}
