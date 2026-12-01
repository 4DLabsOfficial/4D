package com.guanzhen.splatcapture.guidance

/** Camera2 video uses sensor coordinates, not the SDK's CPU-image/display transform. */
object CameraVideoPolicy {
    const val MIN_DURATION_MS = 1_000L
    const val PREFERENCE_FILE = "camera-video-preferences"
    const val PREFERENCE_QUALITY = "recording-quality"

    enum class Quality(val label: String, val width: Int, val height: Int) {
        FHD("1080P", 1920, 1080), UHD("4K", 3840, 2160), UHD8K("8K", 7680, 4320);

        companion object {
            // An unknown preference never silently opts the user into 8K.
            fun fromStored(value: String?) = entries.firstOrNull { it.name == value } ?: FHD
        }
    }

    data class Profile(val width: Int, val height: Int, val frameRate: Int,
        val bitRate: Int, val videoCodec: Int) {
        val dimensions get() = width to height
        val label get() = "${width}×${height} · ${frameRate} FPS"
    }

    fun matchesSize(quality: Quality, width: Int, height: Int) =
        (width == quality.width && height == quality.height) ||
        (height == quality.width && width == quality.height)

    /** Select only the requested native size. Never resize or pick a lower tier. */
    fun profiles(quality: Quality, available: List<Profile>, cameraSizes: List<Pair<Int, Int>>,
        compatibleFps: Set<Int>, preferredFps: Int): List<Profile> = available
        .filter { matchesSize(quality, it.width, it.height) && it.dimensions in cameraSizes &&
            it.frameRate > 0 && it.frameRate in compatibleFps && it.bitRate > 0 }
        .distinct()
        .sortedWith(compareByDescending<Profile> { it.frameRate == preferredFps }
            .thenByDescending { it.frameRate })

    fun supportsCadence(minFrameDurationNs: Long, fps: Int): Boolean = fps > 0 &&
        (minFrameDurationNs == 0L || (minFrameDurationNs > 0L &&
            minFrameDurationNs <= 1_000_000_000L / fps + 1_000L))

    fun rotation(sensorOrientation: Int, displayDegrees: Int): Int {
        require(sensorOrientation in listOf(0, 90, 180, 270))
        require(displayDegrees in listOf(0, 90, 180, 270))
        return (sensorOrientation - displayDegrees + 360) % 360
    }

}
