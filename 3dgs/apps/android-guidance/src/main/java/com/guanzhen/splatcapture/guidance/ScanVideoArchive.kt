package com.guanzhen.splatcapture.guidance

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.util.Locale
import java.util.zip.GZIPInputStream
import org.apache.commons.compress.archivers.tar.TarArchiveInputStream

/** Extract only the SDK's original RGB video, never a screen recording or overlay. */
object ScanVideoArchive {
    private const val MAX_VIDEO_BYTES = 8L * 1024 * 1024 * 1024
    private const val MAX_ARCHIVE_BYTES = 32L * 1024 * 1024 * 1024

    fun extract(archive: File, destination: File): File {
        require(!destination.exists()) { "Video destination already exists" }
        var videos = 0
        var total = 0L
        var entries = 0
        try {
            TarArchiveInputStream(GZIPInputStream(FileInputStream(archive).buffered())).use { tar ->
                while (true) {
                    val entry = tar.nextTarEntry ?: break
                    if (++entries > 200_000) throw IOException("Too many archive entries")
                    val name = entry.name.replace('\\', '/')
                    if (name.startsWith('/') || name.split('/').contains("..")) {
                        throw IOException("Unsafe archive path")
                    }
                    if (entry.size < 0 || entry.size > MAX_ARCHIVE_BYTES - total) {
                        throw IOException("Archive size limit exceeded")
                    }
                    total += entry.size
                    val lower = name.lowercase(Locale.ROOT)
                    if (!entry.isFile || !lower.endsWith(".mp4") ||
                        listOf("depth", "confidence", "semantic").any { lower.contains(it) }) continue
                    if (++videos != 1) throw IOException("SDK returned multiple RGB videos; none will be silently omitted")
                    if (entry.size <= 0 || entry.size > MAX_VIDEO_BYTES) throw IOException("Invalid video size")
                    FileOutputStream(destination).use { output ->
                        val buffer = ByteArray(1024 * 1024)
                        var copied = 0L
                        while (true) {
                            if (Thread.currentThread().isInterrupted) throw IOException("Extraction cancelled")
                            val count = tar.read(buffer)
                            if (count < 0) break
                            copied += count
                            if (copied > entry.size) throw IOException("Video exceeds declared size")
                            output.write(buffer, 0, count)
                        }
                        if (copied != entry.size) throw IOException("Incomplete RGB video")
                        output.fd.sync()
                    }
                }
            }
            if (videos != 1 || destination.length() <= 0) throw IOException("No original RGB video in SDK export")
            return destination
        } catch (exception: Exception) {
            // Only our own newly-created incomplete output, not the user's archive.
            destination.delete()
            throw exception
        }
    }
}
