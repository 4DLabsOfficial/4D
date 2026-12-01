package com.guanzhen.splatcapture.guidance

import kotlin.math.abs

/** IMAGE -> Android VIEW basis, both top-left origin. No model/pose/image changes. */
internal object VideoOrientation {
    fun clockwiseHint(viewBasis: FloatArray): Int {
        require(viewBasis.size == 4 && viewBasis.all { it.isFinite() })
        val dx = viewBasis[2] - viewBasis[0]
        val dy = viewBasis[3] - viewBasis[1]
        require(abs(dx) + abs(dy) > 0.0001f) { "Camera display geometry unavailable" }
        return if (abs(dx) >= abs(dy)) { if (dx > 0) 0 else 180 }
        else { if (dy > 0) 90 else 270 }
    }
}
