package com.guanzhen.splatcapture.guidance

import java.io.File
import java.nio.file.Files
import java.util.zip.GZIPOutputStream
import org.apache.commons.compress.archivers.tar.TarArchiveEntry
import org.apache.commons.compress.archivers.tar.TarArchiveOutputStream
import org.junit.Assert.*
import org.junit.Test

class ScanVideoArchiveTest {
    private fun fixture(vararg entries: Pair<String, ByteArray>): Pair<File, File> {
        val directory = Files.createTempDirectory("splat-rgb-export").toFile()
        val archive = File(directory, "scan.tgz")
        TarArchiveOutputStream(GZIPOutputStream(archive.outputStream())).use { tar ->
            entries.forEach { (name, bytes) ->
                val entry = TarArchiveEntry(name).apply { size = bytes.size.toLong() }
                tar.putArchiveEntry(entry); tar.write(bytes); tar.closeArchiveEntry()
            }
        }
        return archive to File(directory, "camera.mp4")
    }

    @Test fun originalRgbBytesAreUnchanged() {
        val rgb = byteArrayOf(0, 0, 0, 24, 102, 116, 121, 112, 1, 2, 3, 4)
        val (archive, destination) = fixture("scan/metadata.json" to "{}".toByteArray(),
            "scan/depth.mp4" to byteArrayOf(9), "scan/rgb.mp4" to rgb)
        assertArrayEquals(rgb, ScanVideoArchive.extract(archive, destination).readBytes())
        assertTrue(archive.isFile)
    }

    @Test fun refusesToSilentlyDropASecondRgbVideo() {
        val (archive, destination) = fixture("rgb.mp4" to byteArrayOf(1), "part2.mp4" to byteArrayOf(2))
        assertThrows(Exception::class.java) { ScanVideoArchive.extract(archive, destination) }
        assertFalse(destination.exists())
        assertTrue(archive.exists())
    }

    @Test fun rejectsTraversalAndKeepsSource() {
        val (archive, destination) = fixture("../rgb.mp4" to byteArrayOf(1))
        assertThrows(Exception::class.java) { ScanVideoArchive.extract(archive, destination) }
        assertFalse(destination.exists())
        assertTrue(archive.exists())
    }

    @Test fun neverOverwritesAnExistingVideo() {
        val (archive, destination) = fixture("rgb.mp4" to byteArrayOf(1))
        destination.writeBytes(byteArrayOf(4, 5))
        assertThrows(Exception::class.java) { ScanVideoArchive.extract(archive, destination) }
        assertArrayEquals(byteArrayOf(4, 5), destination.readBytes())
    }

    @Test fun rejectsEmptyExports() {
        val (archive, destination) = fixture("rgb.mp4" to byteArrayOf())
        assertThrows(Exception::class.java) { ScanVideoArchive.extract(archive, destination) }
        assertFalse(destination.exists())
    }

    @Test fun ignoresNonRgbFilesWithoutExtractingPaths() {
        val (archive, destination) = fixture("confidence.mp4" to byteArrayOf(7), "meta.json" to byteArrayOf(0))
        assertThrows(Exception::class.java) { ScanVideoArchive.extract(archive, destination) }
        assertFalse(destination.exists())
        assertFalse(File(destination.parent, "confidence.mp4").exists())
    }
}
