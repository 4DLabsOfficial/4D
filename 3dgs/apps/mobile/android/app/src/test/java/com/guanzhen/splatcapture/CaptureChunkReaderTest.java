package com.guanzhen.splatcapture;

import static org.junit.Assert.*;
import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import org.junit.Test;

public class CaptureChunkReaderTest {
    @Test public void exactBinarySegment() throws Exception {
        File file = File.createTempFile("capture-chunk", ".mp4");
        try {
            Files.write(file.toPath(), new byte[]{0, -1, -128, 42, 1});
            assertArrayEquals(new byte[]{-1, -128, 42}, CaptureChunkReader.read(file, 1, 3));
            assertArrayEquals(new byte[]{1}, CaptureChunkReader.read(file, 4, 1));
        } finally { file.delete(); }
    }
    @Test public void rejectsOutOfBoundsAndUnboundedReads() throws Exception {
        File file = File.createTempFile("capture-chunk", ".mp4");
        try {
            Files.write(file.toPath(), new byte[]{0, 1, 2});
            long[][] invalid = {{-1,1},{0,0},{0,CaptureChunkReader.MAX_BYTES+1},{2,2},{Long.MAX_VALUE,1}};
            for (long[] range : invalid) {
                try { CaptureChunkReader.read(file, range[0], (int)range[1]); fail("invalid range accepted"); }
                catch (IOException expected) { /* rejected before allocating data */ }
            }
        } finally { file.delete(); }
    }
}
