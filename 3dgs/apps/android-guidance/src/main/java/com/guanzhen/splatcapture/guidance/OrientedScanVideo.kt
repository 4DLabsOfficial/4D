package com.guanzhen.splatcapture.guidance

import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.media.MediaMuxer
import android.os.Build
import java.io.File
import java.nio.ByteBuffer

/** Lossless remux: encoded camera samples untouched, playback matrix matches the start view. */
internal object OrientedScanVideo {
    fun prepare(source: File, clockwiseHint: Int): File {
        require(clockwiseHint in listOf(0, 90, 180, 270))
        val current = MediaMetadataRetriever().run {
            try {
                setDataSource(source.absolutePath)
                extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toIntOrNull() ?: 0
            } finally { release() }
        }
        if (current == clockwiseHint) return source
        val target = File.createTempFile("${source.nameWithoutExtension}_oriented_", ".mp4", source.parentFile)
        val extractor = MediaExtractor()
        var muxer: MediaMuxer? = null
        var success = false
        try {
            extractor.setDataSource(source.absolutePath)
            val output = MediaMuxer(target.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
            muxer = output
            output.setOrientationHint(clockwiseHint)
            val tracks = HashMap<Int, Int>()
            for (index in 0 until extractor.trackCount) {
                val format = extractor.getTrackFormat(index)
                val mime = format.getString(MediaFormat.KEY_MIME) ?: ""
                // Scans export camera RGB video; preserve any audio track too.
                if (!mime.startsWith("video/") && !mime.startsWith("audio/")) continue
                tracks[index] = output.addTrack(format)
                extractor.selectTrack(index)
            }
            check(tracks.isNotEmpty()) { "No camera video tracks" }
            output.start()
            var buffer = ByteBuffer.allocateDirect(8 * 1024 * 1024)
            val info = MediaCodec.BufferInfo()
            while (extractor.sampleTrackIndex >= 0) {
                if (Build.VERSION.SDK_INT >= 28 && extractor.sampleSize > buffer.capacity()) {
                    val size = extractor.sampleSize
                    check(size <= 64L * 1024 * 1024) { "Unexpected encoded sample size" }
                    buffer = ByteBuffer.allocateDirect(size.toInt())
                }
                buffer.clear()
                val size = extractor.readSampleData(buffer, 0)
                if (size < 0) break
                check(extractor.sampleFlags and MediaExtractor.SAMPLE_FLAG_ENCRYPTED == 0)
                val flags = if (extractor.sampleFlags and MediaExtractor.SAMPLE_FLAG_SYNC != 0)
                    MediaCodec.BUFFER_FLAG_KEY_FRAME else 0
                info.set(0, size, extractor.sampleTime, flags)
                output.writeSampleData(tracks.getValue(extractor.sampleTrackIndex), buffer, info)
                extractor.advance()
            }
            output.stop()
            check(target.length() > 0)
            MediaMetadataRetriever().run {
                try {
                    setDataSource(target.absolutePath)
                    check(extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toInt() == clockwiseHint)
                } finally { release() }
            }
            success = true
            return target
        } finally {
            extractor.release()
            muxer?.release()
            if (!success) target.delete() // Only our incomplete output; source/SDK scan remains recoverable.
        }
    }
}
