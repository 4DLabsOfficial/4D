package com.guanzhen.splatcapture;

import android.media.MediaMetadataRetriever;
import androidx.annotation.Keep;
import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Locale;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.CRC32;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** A100-compatible scoring and JPEG export. No hardware-decoder fallback. */
@Keep
final class NativeVideoFrameStage {
    static { System.loadLibrary("splat_canonical_video"); }

    interface Progress { void update(String phase, int percent); }

    static final class Result {
        final int selected, candidates;
        final double scoringSeconds, exportSeconds;
        Result(int selected, int candidates, double scoringSeconds, double exportSeconds) {
            this.selected = selected;
            this.candidates = candidates;
            this.scoringSeconds = scoringSeconds;
            this.exportSeconds = exportSeconds;
        }
    }

    private static native String nativeScore(byte[] path, Scan observer);
    private static native String nativeExport(byte[] path, long[] picks, Export observer);
    private static native String nativeVersion();

    static Result build(File source, File destination, int minimum, AtomicBoolean cancelled, Progress progress)
            throws IOException, JSONException {
        // The destination is a fresh caller-owned temp file. Never open the source for writing.
        if (source.getCanonicalFile().equals(destination.getCanonicalFile())) throw new IOException("Invalid output path");
        checkCancelled(cancelled);
        long started = System.nanoTime();
        byte[] path = source.getAbsolutePath().getBytes(StandardCharsets.UTF_8);
        double duration = durationSeconds(source);
        Scan scan = new Scan(cancelled, progress, duration);
        progress.update("scoring", 0);
        String failure = nativeScore(path, scan);
        checkCancelled(cancelled);
        if (failure != null) throw new IOException("Videos cannot be processed using the same frame component: " + failure);
        double[] scores = new double[scan.timeline.size()];
        for (int i = 0; i < scores.length; ++i) scores[i] = scan.timeline.get(i).score;
        long[] selected = AndroidVideoFrameBestN.choose(scores, AndroidVideoFrameBestN.MAXIMUM);
        if (selected.length < minimum) {
            throw new IOException("Cell phone’s been selected. " + selected.length + " Chang, upload at least. " + minimum + " Chang. The original film can still be uploaded alone.");
        }
        long exportStarted = System.nanoTime();
        progress.update("exporting", 0);
        try (ZipOutputStream zip = new ZipOutputStream(new BufferedOutputStream(new FileOutputStream(destination)))) {
            Export export = new Export(scan, selected, zip);
            failure = nativeExport(path, selected, export);
            checkCancelled(cancelled);
            if (failure != null || export.picks.length() != selected.length) {
                throw new IOException("Unable to export all selected frames." + (failure == null ? "" : ": " + failure));
            }
            JSONObject manifest = new JSONObject()
                .put("profile", nativeVersion()).put("durationSeconds", duration > 0 ? duration : scan.duration())
                .put("decodedFrames", scores.length).put("selected", export.picks);
            addStored(zip, "frame-timestamps.json", manifest.toString().getBytes(StandardCharsets.UTF_8));
        }
        checkCancelled(cancelled);
        return new Result(selected.length, scores.length, (exportStarted - started) / 1e9,
            (System.nanoTime() - exportStarted) / 1e9);
    }

    private static double durationSeconds(File source) {
        // Android metadata is used for progress only, never frame identity or scoring.
        MediaMetadataRetriever reader = new MediaMetadataRetriever();
        try {
            reader.setDataSource(source.getAbsolutePath());
            long ms = Long.parseLong(reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION));
            return Math.max(ms, 0) / 1000.0;
        } catch (RuntimeException unsupported) {
            return 0;
        } finally {
            try { reader.release(); } catch (IOException | RuntimeException ignored) { }
        }
    }

    private static void checkCancelled(AtomicBoolean cancelled) {
        if (cancelled.get()) throw new CancellationException();
    }

    private static void addStored(ZipOutputStream zip, String name, byte[] bytes) throws IOException {
        CRC32 crc = new CRC32();
        crc.update(bytes);
        ZipEntry entry = new ZipEntry(name);
        entry.setMethod(ZipEntry.STORED);
        entry.setSize(bytes.length);
        entry.setCompressedSize(bytes.length);
        entry.setCrc(crc.getValue());
        zip.putNextEntry(entry);
        zip.write(bytes);
        zip.closeEntry();
    }

    private static final class Frame {
        final long pts;
        final int num, den;
        final double score;
        Frame(long pts, int num, int den, double score) { this.pts = pts; this.num = num; this.den = den; this.score = score; }
        double seconds() { return (double) pts * num / den; }
    }

    @Keep
    private static final class Scan {
        final AtomicBoolean cancelled;
        final Progress progress;
        final double duration;
        final ArrayList<Frame> timeline = new ArrayList<>();
        int lastPercent;
        Scan(AtomicBoolean cancelled, Progress progress, double duration) {
            this.cancelled = cancelled; this.progress = progress; this.duration = duration;
        }
        private boolean onFrame(long index, long pts, int num, int den, double score) throws IOException {
            if (cancelled.get()) return false;
            Frame frame = new Frame(pts, num, den, score);
            if (index != timeline.size() || num <= 0 || den <= 0 || !Double.isFinite(score) || score < 0 ||
                    (!timeline.isEmpty() && timeline.get(timeline.size() - 1).seconds() > frame.seconds())) {
                throw new IOException("Invalid candidate frame or presentation timestamp.");
            }
            timeline.add(frame);
            if (duration > 0) {
                int percent = (int) (100 * Math.min(1, duration() / duration));
                if (percent != lastPercent) { lastPercent = percent; progress.update("scoring", percent); }
            }
            return true;
        }
        double duration() { return timeline.isEmpty() ? 0 : timeline.get(timeline.size()-1).seconds() - timeline.get(0).seconds(); }
    }

    @Keep
    private static final class Export {
        final Scan scan;
        final long[] indices;
        final ZipOutputStream zip;
        final JSONArray picks = new JSONArray();
        int lastPercent;
        Export(Scan scan, long[] indices, ZipOutputStream zip) { this.scan = scan; this.indices = indices; this.zip = zip; }
        private boolean onFrame(long index, long pts, int num, int den, int width, int height, byte[] jpeg)
                throws IOException, JSONException {
            if (scan.cancelled.get()) return false;
            if (picks.length() >= indices.length || index != indices[picks.length()] || jpeg.length == 0 ||
                    width <= 0 || height <= 0 || Math.max(width, height) > 1920) {
                throw new IOException("The exported frame does not match the selected source frame.");
            }
            Frame expected = scan.timeline.get((int) index);
            if (pts != expected.pts || num != expected.num || den != expected.den) throw new IOException("Exported frame timestamp does not match.");
            String name = String.format(Locale.ROOT, "frame_%010d.jpg", index);
            addStored(zip, name, jpeg);
            picks.put(new JSONObject().put("filename", name).put("sourceIndex", index).put("ptsValue", pts)
                .put("ptsNumerator", num).put("ptsTimescale", den).put("width", width).put("height", height));
            int percent = 100 * picks.length() / indices.length;
            if (percent != lastPercent) { lastPercent = percent; scan.progress.update("exporting", percent); }
            return true;
        }
    }

    private NativeVideoFrameStage() {}
}
