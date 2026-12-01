package com.guanzhen.splatcapture.guidance

import org.junit.Assert.*
import org.junit.Test

class CameraVideoPolicyTest {
    @Test fun rearCameraOrientationUsesSensorNotDepthImage() {
        assertEquals(90, CameraVideoPolicy.rotation(90, 0))
        assertEquals(0, CameraVideoPolicy.rotation(90, 90))
        assertEquals(270, CameraVideoPolicy.rotation(90, 180))
        assertEquals(180, CameraVideoPolicy.rotation(90, 270))
        assertEquals(270, CameraVideoPolicy.rotation(270, 0))
        assertEquals(180, CameraVideoPolicy.rotation(270, 90))
        assertEquals(90, CameraVideoPolicy.rotation(270, 180))
        assertEquals(0, CameraVideoPolicy.rotation(270, 270))
    }
    private fun profile(width: Int, height: Int, fps: Int = 30) =
        CameraVideoPolicy.Profile(width, height, fps, 30_000_000, 2)
    private val fhd = profile(1920, 1080)
    private val uhd = profile(3840, 2160)
    private val uhd8k = profile(7680, 4320)
    private val available = listOf(fhd, uhd, uhd8k)
    private val sizes = available.map { it.dimensions }

    @Test fun defaultIs1080AndNotAutomaticHighestQuality() {
        assertEquals(CameraVideoPolicy.Quality.FHD, CameraVideoPolicy.Quality.fromStored(null))
        assertEquals(CameraVideoPolicy.Quality.FHD, CameraVideoPolicy.Quality.fromStored("unknown"))
    }
    @Test fun rememberEachRequestedTier() {
        CameraVideoPolicy.Quality.entries.forEach { assertEquals(it, CameraVideoPolicy.Quality.fromStored(it.name)) }
    }
    @Test fun selecting1080DoesNotUseAvailable8k() {
        assertEquals(listOf(fhd), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.FHD, available, sizes, setOf(30), 30))
    }
    @Test fun selecting4kUsesNative4kInsteadOfPreviewSize() {
        assertEquals(listOf(uhd), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD, available, sizes, setOf(30), 30))
    }
    @Test fun selecting8kUsesNative8kWithoutResizing() {
        assertEquals(listOf(uhd8k), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD8K, available, sizes, setOf(30), 30))
    }
    @Test fun missing8kNeverFallsBackTo4kOr1080() {
        assertTrue(CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD8K, listOf(fhd, uhd), sizes, setOf(30), 30).isEmpty())
    }
    @Test fun anUnsupportedCameraOutputSizeIsRejected() {
        assertTrue(CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD, available, listOf(fhd.dimensions), setOf(30), 30).isEmpty())
    }
    @Test fun cannotInvent30fpsFromA24fpsProfile() {
        assertTrue(CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD8K, listOf(profile(7680, 4320, 24)), sizes, setOf(30, 60), 30).isEmpty())
    }
    @Test fun preserve60fpsWhenSupportedByCameraAndGuidance() {
        val sixty = profile(3840, 2160, 60)
        assertEquals(listOf(sixty), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD, listOf(sixty), sizes, setOf(30, 60), 30))
    }
    @Test fun preferExistingSensorCadenceWhenBothProfilesExist() {
        val sixty = profile(3840, 2160, 60)
        assertEquals(listOf(uhd, sixty), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD, listOf(sixty, uhd), sizes, setOf(30, 60), 30))
    }
    @Test fun invalidFpsOrBitrateNeverBecomesAnOption() {
        assertTrue(CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.FHD,
            listOf(fhd.copy(frameRate = 0), fhd.copy(bitRate = 0)), sizes, setOf(0, 30), 30).isEmpty())
    }
    @Test fun preserveNativeCodecAndBitrateAndDeduplicate() {
        assertEquals(listOf(uhd), CameraVideoPolicy.profiles(CameraVideoPolicy.Quality.UHD, listOf(uhd, uhd), sizes, setOf(30), 30))
    }
    @Test fun durationLimitsReallyRejectTooSlowAStream() {
        assertTrue(CameraVideoPolicy.supportsCadence(33_333_334L, 30))
        assertFalse(CameraVideoPolicy.supportsCadence(41_666_667L, 30))
        assertTrue(CameraVideoPolicy.supportsCadence(41_666_667L, 24))
        assertTrue(CameraVideoPolicy.supportsCadence(0L, 30))
        assertFalse(CameraVideoPolicy.supportsCadence(-1L, 30))
        assertFalse(CameraVideoPolicy.supportsCadence(0L, 0))
    }
    @Test fun validatePortraitAndLandscapeMetadataWithoutResizing() {
        assertTrue(CameraVideoPolicy.matchesSize(CameraVideoPolicy.Quality.UHD, 3840, 2160))
        assertTrue(CameraVideoPolicy.matchesSize(CameraVideoPolicy.Quality.UHD, 2160, 3840))
        assertFalse(CameraVideoPolicy.matchesSize(CameraVideoPolicy.Quality.UHD, 1920, 1080))
    }
    @Test(expected = IllegalArgumentException::class) fun rejectNonRightAngleMetadata() {
        CameraVideoPolicy.rotation(45, 0)
    }
}
