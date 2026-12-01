package com.guanzhen.splatcapture;

/** The Android port of the same pinned Best-N used by iOS and A100. */
final class AndroidVideoFrameBestN {
    static final int MAXIMUM = 1200;
    static final int MINIMUM_GAP = 4;

    static long[] choose(double[] scores, int limit) {
        final int count = scores.length;
        if (count == 0 || limit <= 0) return new long[0];
        double low = scores[0], high = scores[0];
        for (double score : scores) {
            low = Math.min(low, score);
            high = Math.max(high, score);
        }
        final int quota = Math.min(limit, 1 + (count - 1) / MINIMUM_GAP);
        final double range = high - low;
        long[] selected = new long[quota];
        for (int slot = 0; slot < quota; ++slot) {
            int start = (int) ((long) slot * count / quota);
            int end = (int) ((long) (slot + 1) * count / quota - 1);
            int feasibleStart = slot == 0 ? 0 : (int) selected[slot - 1] + MINIMUM_GAP;
            int feasibleEnd = count - 1 - (quota - slot - 1) * MINIMUM_GAP;
            int first = Math.max(start, feasibleStart), last = Math.min(end, feasibleEnd);
            if (first > last) { first = feasibleStart; last = feasibleEnd; }
            double center = (start + (double) end) / 2;
            double scale = Math.max(1, (end - start + 1) / 2.0);
            int best = first;
            double bestValue = Double.NEGATIVE_INFINITY;
            for (int frame = first; frame <= last; ++frame) {
                double sharpness = range == 0 ? 1 : (scores[frame] - low) / range;
                double distribution = Math.max(0, 1 - Math.abs(frame - center) / scale);
                double value = 0.7 * sharpness + 0.3 * distribution;
                if (value > bestValue || (value == bestValue && scores[frame] > scores[best])) {
                    best = frame;
                    bestValue = value;
                }
            }
            selected[slot] = best;
        }
        return selected;
    }

    private AndroidVideoFrameBestN() {}
}
