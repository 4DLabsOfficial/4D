package com.guanzhen.splatcapture;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;

/** Bounded reads; caller must first validate that the file is in its capture cache. */
final class CaptureChunkReader {
    static final int MAX_BYTES = 5 * 1024 * 1024;

    static byte[] read(File file, long offset, int length) throws IOException {
        if (offset < 0 || length < 1 || length > MAX_BYTES || offset > file.length() - length) {
            throw new IOException("Invalid capture chunk range");
        }
        byte[] bytes = new byte[length];
        try (RandomAccessFile source = new RandomAccessFile(file, "r")) {
            source.seek(offset);
            source.readFully(bytes);
        }
        return bytes;
    }
}
