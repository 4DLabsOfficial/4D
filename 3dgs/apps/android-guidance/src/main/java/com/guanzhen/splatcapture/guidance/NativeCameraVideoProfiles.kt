package com.guanzhen.splatcapture.guidance

import android.hardware.camera2.CameraCharacteristics
import android.media.CamcorderProfile
import android.media.EncoderProfiles
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.media.MediaRecorder
import android.os.Build
import android.util.Size
import androidx.annotation.RequiresApi

/** Public camera recording capabilities, NOT the private settings of the stock camera app. */
internal object NativeCameraVideoProfiles {
    @Suppress("DEPRECATION")
    fun read(cameraId: String, camera: CameraCharacteristics): List<CameraVideoPolicy.Profile> {
        val qualities = mutableListOf(CamcorderProfile.QUALITY_1080P, CamcorderProfile.QUALITY_2160P)
        if (Build.VERSION.SDK_INT >= 31) qualities.add(CamcorderProfile.QUALITY_8KUHD)
        val streamMap = camera.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return emptyList()
        val sizes = streamMap.getOutputSizes(MediaRecorder::class.java).orEmpty().toSet()
        return qualities.flatMap { quality ->
            val modern = if (Build.VERSION.SDK_INT >= 31) readModern(cameraId, quality) else emptyList()
            if (modern.isNotEmpty()) modern else runCatching {
                val id = cameraId.toIntOrNull() ?: return@runCatching emptyList()
                if (!CamcorderProfile.hasProfile(id, quality)) return@runCatching emptyList()
                val profile = CamcorderProfile.get(id, quality)
                listOf(CameraVideoPolicy.Profile(profile.videoFrameWidth, profile.videoFrameHeight,
                    profile.videoFrameRate, profile.videoBitRate, profile.videoCodec))
            }.getOrDefault(emptyList())
        }.distinct().filter { profile ->
            val size = Size(profile.width, profile.height)
            size in sizes && profile.bitRate > 0 &&
                CameraVideoPolicy.supportsCadence(runCatching {
                    streamMap.getOutputMinFrameDuration(MediaRecorder::class.java, size)
                }.getOrDefault(0L), profile.frameRate) && hardwareEncoderSupports(profile)
        }
    }

    @RequiresApi(31)
    private fun readModern(cameraId: String, quality: Int): List<CameraVideoPolicy.Profile> = runCatching {
        CamcorderProfile.getAll(cameraId, quality)?.videoProfiles.orEmpty().filter { profile ->
            // This recorder is SDR/8-bit. Do not accidentally select a profile requiring
            // an HDR/10-bit Camera2 dynamic-range configuration that we have not enabled.
            Build.VERSION.SDK_INT < 33 || isSdr(profile)
        }.map { CameraVideoPolicy.Profile(it.width, it.height, it.frameRate, it.bitrate, it.codec) }
    }.getOrDefault(emptyList())

    @RequiresApi(33)
    private fun isSdr(profile: EncoderProfiles.VideoProfile) =
        profile.bitDepth == 8 && profile.hdrFormat == EncoderProfiles.VideoProfile.HDR_NONE &&
            profile.chromaSubsampling == EncoderProfiles.VideoProfile.YUV_420

    private fun hardwareEncoderSupports(profile: CameraVideoPolicy.Profile): Boolean {
        val mime = when (profile.videoCodec) {
            MediaRecorder.VideoEncoder.H264 -> "video/avc"
            MediaRecorder.VideoEncoder.HEVC -> "video/hevc"
            MediaRecorder.VideoEncoder.H263 -> "video/3gpp"
            MediaRecorder.VideoEncoder.MPEG_4_SP -> "video/mp4v-es"
            else -> return false
        }
        return runCatching {
            MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos.any { encoder ->
                encoder.isEncoder && mime in encoder.supportedTypes &&
                    (if (Build.VERSION.SDK_INT >= 29) encoder.isHardwareAccelerated
                     else !encoder.name.startsWith("OMX.google.") && !encoder.name.startsWith("c2.android.")) &&
                    runCatching {
                        val caps = encoder.getCapabilitiesForType(mime)
                        MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface in caps.colorFormats &&
                            caps.videoCapabilities.areSizeAndRateSupported(profile.width, profile.height,
                                profile.frameRate.toDouble()) && caps.videoCapabilities.bitrateRange.contains(profile.bitRate)
                    }.getOrDefault(false)
            }
        }.getOrDefault(false)
    }
}
