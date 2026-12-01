package com.guanzhen.splatcapture;

import static org.junit.Assert.*;

import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.List;
import org.junit.Test;

public final class AndroidVideoFrameBestNTest {
    @Test public void emptyAndSingleFrames() {
        assertArrayEquals(new long[0], AndroidVideoFrameBestN.choose(new double[0], 1200));
        assertArrayEquals(new long[0], AndroidVideoFrameBestN.choose(new double[] {1}, 0));
        assertArrayEquals(new long[] {0}, AndroidVideoFrameBestN.choose(new double[] {1}, 1200));
    }

    @Test public void floorBudgetAndEarliestTie() {
        assertArrayEquals(new long[] {0}, AndroidVideoFrameBestN.choose(new double[2], 1));
        assertArrayEquals(new long[] {0, 4, 8, 12}, AndroidVideoFrameBestN.choose(new double[13], 1200));
        assertArrayEquals(new long[] {1, 5, 9}, AndroidVideoFrameBestN.choose(new double[12], 1200));
    }

    @Test public void capGapAndTimelineCoverage() {
        double[] scores = new double[17_973];
        for (int i = 0; i < scores.length; i++) scores[i] = Math.abs(Math.sin(0.069 * i)) * 10;
        long[] picks = AndroidVideoFrameBestN.choose(scores, 1200);
        assertEquals(1200, picks.length);
        for (int k = 1; k < picks.length; ++k) assertTrue(picks[k] - picks[k-1] >= 4);
        assertTrue(picks[0] < 15);
        assertTrue(picks[1199] >= scores.length - 16);
    }

    // Optional offline parity audit: feed shared C probe CSV and print ordered frame indices.
    public static void main(String... args) throws Exception {
        List<String> lines = Files.readAllLines(Paths.get(args[0]));
        double[] scores = lines.stream().mapToDouble(line -> Double.parseDouble(line.split(",")[4])).toArray();
        for (long pick : AndroidVideoFrameBestN.choose(scores, 1200)) System.out.println(pick);
    }
}
