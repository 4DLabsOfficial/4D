package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test

class VideoOrientationTest {
    @Test fun fourDeviceOrientations() {
        assertEquals(0, VideoOrientation.clockwiseHint(floatArrayOf(0f, 0f, 1f, 0f)))
        assertEquals(90, VideoOrientation.clockwiseHint(floatArrayOf(1f, 0f, 1f, 1f)))
        assertEquals(180, VideoOrientation.clockwiseHint(floatArrayOf(1f, 1f, 0f, 1f)))
        assertEquals(270, VideoOrientation.clockwiseHint(floatArrayOf(0f, 1f, 0f, 0f)))
    }
    @Test fun cropAndSmallNumericalNoiseDoNotChangeOrientation() {
        assertEquals(90, VideoOrientation.clockwiseHint(floatArrayOf(-.25f, -.2f, -.24999f, 1.2f)))
        assertEquals(270, VideoOrientation.clockwiseHint(floatArrayOf(.4f, 1.1f, .40001f, -.1f)))
    }
    @Test fun unavailableOrNonFiniteGeometryRejected() {
        for (basis in listOf(floatArrayOf(0f,0f,0f,0f),floatArrayOf(0f,0f,Float.NaN,1f),floatArrayOf(1f))) {
            assertThrows(IllegalArgumentException::class.java) { VideoOrientation.clockwiseHint(basis) }
        }
    }
}
