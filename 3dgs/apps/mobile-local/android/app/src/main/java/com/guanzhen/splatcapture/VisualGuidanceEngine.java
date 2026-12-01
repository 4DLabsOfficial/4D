package com.guanzhen.splatcapture;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Lightweight visual tracking used by the bundled CameraX capture path.
 *
 * <p>The implementation deliberately depends only on Java and camera luminance frames. It keeps
 * the capture UI usable on Android distributions where Google Play Services for AR is absent.
 * Sparse patch tracks approximate adjacent-view overlap and repeated surface observations; image
 * brightness, sharpness, flow and the phone gyroscope guard the observations that count toward
 * reconstruction coverage.</p>
 */
public final class VisualGuidanceEngine {
    public static final int COVERAGE_UNSEEN = 0;
    public static final int COVERAGE_SINGLE = 1;
    public static final int COVERAGE_PARTIAL = 2;
    public static final int COVERAGE_GOOD = 3;

    private static final int PATCH_RADIUS = 2;
    private static final int SEARCH_RADIUS = 5;
    private static final int FEATURE_CELL = 6;
    private static final int MAX_ACTIVE_FEATURES = 180;
    private static final int MAX_KNOWN_FEATURES = 2_500;
    private static final int MIN_VISIBLE_FEATURES = 32;
    private static final int MAX_PATCH_ERROR = 24;
    private static final float MIN_BRIGHTNESS = 38.0f;
    private static final float MAX_BRIGHTNESS = 220.0f;
    private static final float MIN_SHARPNESS = 3.4f;
    private static final float MIN_OVERLAP = 0.58f;
    private static final float MIN_FLOW_PIXELS = 0.65f;
    private static final float MAX_FLOW_PIXELS_PER_SECOND = 78.0f;
    private static final float MAX_ROTATION_SPEED_DPS = 78.0f;
    private static final long MIN_ACCEPT_INTERVAL_NANOS = 350_000_000L;

    public enum Tone {
        SEARCHING,
        WARNING,
        READY,
        GOOD
    }

    public record LumaFrame(int width, int height, byte[] pixels) {
        public LumaFrame {
            if (width < 16 || height < 16 || pixels.length != width * height) {
                throw new IllegalArgumentException("Invalid luminance frame");
            }
        }
    }

    public record Dot(float normalizedX, float normalizedY, int coverageLevel, float confidence) {}

    public record Result(
        Tone tone,
        String message,
        boolean acceptedView,
        int effectiveViews,
        int visibleFeatures,
        int knownFeatures,
        int goodFeatures,
        int coveragePercent,
        int sceneCoveragePercent,
        int expectedOverlapPercent,
        float brightness,
        float sharpness,
        float motionPixelsPerSecond,
        float rotationSpeed,
        int frameWidth,
        int frameHeight,
        List<Dot> dots
    ) {}

    private static final class Track {
        final int id;
        float x;
        float y;
        float confidence;
        int observations;
        int lastAcceptedView;
        float baselineEvidence;

        Track(int id, float x, float y, float confidence) {
            this.id = id;
            this.x = x;
            this.y = y;
            this.confidence = confidence;
        }

        int level() {
            if (observations >= 3 && baselineEvidence >= 1.5f) {
                return COVERAGE_GOOD;
            }
            if (observations >= 2) return COVERAGE_PARTIAL;
            return COVERAGE_SINGLE;
        }
    }

    private record Match(Track track, float dx, float dy) {}
    private record Candidate(float x, float y, float score) {}

    private final LinkedHashMap<Integer, Track> knownTracks = new LinkedHashMap<>();
    private List<Track> activeTracks = new ArrayList<>();
    private byte[] previousPixels;
    private int previousWidth;
    private int previousHeight;
    private long previousTimestampNanos;
    private long lastAcceptedTimestampNanos;
    private int nextTrackId = 1;
    private int effectiveViews;

    public synchronized void reset() {
        knownTracks.clear();
        activeTracks = new ArrayList<>();
        previousPixels = null;
        previousWidth = 0;
        previousHeight = 0;
        previousTimestampNanos = 0L;
        lastAcceptedTimestampNanos = 0L;
        nextTrackId = 1;
        effectiveViews = 0;
    }

    public synchronized Result analyze(
        long timestampNanos,
        boolean recording,
        LumaFrame frame,
        float rotationSpeedDps
    ) {
        if (frame.width() != previousWidth || frame.height() != previousHeight) {
            activeTracks = new ArrayList<>();
            previousPixels = null;
        }

        ImageQuality quality = imageQuality(frame);
        List<Match> matches = previousPixels == null
            ? Collections.emptyList()
            : matchTracks(previousPixels, frame.pixels(), frame.width(), frame.height(), activeTracks);
        int previousCount = activeTracks.size();
        List<Track> nextActive = new ArrayList<>(matches.size() + 64);
        List<Float> flows = new ArrayList<>(matches.size());
        List<Float> flowX = new ArrayList<>(matches.size());
        List<Float> flowY = new ArrayList<>(matches.size());
        for (Match match : matches) {
            Track track = match.track();
            track.x += match.dx();
            track.y += match.dy();
            nextActive.add(track);
            flows.add(hypot(match.dx(), match.dy()));
            flowX.add(match.dx());
            flowY.add(match.dy());
        }
        activeTracks = nextActive;
        addNewFeatures(frame, activeTracks);

        float retained = previousCount == 0 ? 1.0f : matches.size() / (float) previousCount;
        float medianFlow = median(flows, 0.0f);
        float medianDx = median(flowX, 0.0f);
        float medianDy = median(flowY, 0.0f);
        float residualFlow = medianResidual(matches, medianDx, medianDy);
        float seconds = previousTimestampNanos > 0L && timestampNanos > previousTimestampNanos
            ? (timestampNanos - previousTimestampNanos) / 1_000_000_000.0f
            : 0.2f;
        float motionSpeed = medianFlow / Math.max(0.05f, seconds);
        float overlap = previousCount == 0 ? 1.0f : retained;
        boolean movingEnough = effectiveViews == 0
            || medianFlow >= MIN_FLOW_PIXELS
            || rotationSpeedDps >= 3.0f;
        boolean movingTooFast = motionSpeed > MAX_FLOW_PIXELS_PER_SECOND
            || rotationSpeedDps > MAX_ROTATION_SPEED_DPS;
        boolean enoughTime = lastAcceptedTimestampNanos == 0L
            || timestampNanos - lastAcceptedTimestampNanos >= MIN_ACCEPT_INTERVAL_NANOS;

        Tone tone;
        String message;
        boolean accepted = false;
        if (activeTracks.size() < MIN_VISIBLE_FEATURES) {
            tone = Tone.WARNING;
            message = "There’s not enough texture. Please point to the area with the details and move slowly.";
        } else if (quality.brightness < MIN_BRIGHTNESS) {
            tone = Tone.WARNING;
            message = "It’s dark. We’ll get the lights up and continue the scan.";
        } else if (quality.brightness > MAX_BRIGHTNESS) {
            tone = Tone.WARNING;
            message = "Overlighted. Please avoid direct and powerful reflections.";
        } else if (quality.sharpness < MIN_SHARPNESS) {
            tone = Tone.WARNING;
            message = "The image is blurry. Please slow down and keep your cell phone stable.";
        } else if (movingTooFast) {
            tone = Tone.WARNING;
            message = "It’s moving too fast, 8 FPSThe adjacent frame will lose match. Please slow down.";
        } else if (previousCount > 0 && overlap < MIN_OVERLAP) {
            tone = Tone.WARNING;
            message = "Insufficient overlap with the previous perspective, please back to green areas and clean up continuously";
        } else if (!recording) {
            tone = Tone.READY;
            message = "We’re stable. We can start scanning.";
        } else if (!movingEnough || !enoughTime) {
            tone = Tone.READY;
            message = "Current position overwrited, please move horizontally to ungreen area";
        } else {
            accepted = true;
            effectiveViews += 1;
            lastAcceptedTimestampNanos = timestampNanos;
            float translationEvidence = Math.max(residualFlow, rotationSpeedDps < 18.0f ? medianFlow * 0.35f : 0.0f);
            for (Track track : activeTracks) {
                if (track.lastAcceptedView == effectiveViews) continue;
                track.observations += 1;
                track.lastAcceptedView = effectiveViews;
                track.baselineEvidence += translationEvidence;
            }
            tone = Tone.GOOD;
            message = translationEvidence < 0.25f && rotationSpeedDps >= 8.0f
                ? "Please move your cell phones sideways. Don’t just turn in."
                : "Effective perspectives documented, kept on track70%Overlay and Clean Yellow Areas";
        }

        int visibleKnown = 0;
        int visibleGood = 0;
        List<Dot> dots = new ArrayList<>(activeTracks.size());
        for (Track track : activeTracks) {
            visibleKnown += 1;
            int level = track.level();
            if (level == COVERAGE_GOOD) visibleGood += 1;
            dots.add(new Dot(
                track.x / Math.max(1.0f, frame.width() - 1.0f),
                track.y / Math.max(1.0f, frame.height() - 1.0f),
                level,
                track.confidence
            ));
        }
        int allGood = 0;
        for (Track track : knownTracks.values()) {
            if (track.level() == COVERAGE_GOOD) allGood += 1;
        }
        int currentCoverage = visibleKnown == 0 ? 0 : Math.round(100.0f * visibleGood / visibleKnown);
        int sceneCoverage = knownTracks.isEmpty() ? 0 : Math.round(100.0f * allGood / knownTracks.size());
        if (accepted && currentCoverage >= 70) {
            message = "Current area coverage is good. Please turn to areas without green spots.";
        }

        previousPixels = frame.pixels().clone();
        previousWidth = frame.width();
        previousHeight = frame.height();
        previousTimestampNanos = timestampNanos;
        trimKnownTracks();
        return new Result(
            tone,
            message,
            accepted,
            effectiveViews,
            activeTracks.size(),
            knownTracks.size(),
            allGood,
            currentCoverage,
            sceneCoverage,
            Math.round(overlap * 100.0f),
            quality.brightness,
            quality.sharpness,
            motionSpeed,
            rotationSpeedDps,
            frame.width(),
            frame.height(),
            List.copyOf(dots)
        );
    }

    private void addNewFeatures(LumaFrame frame, List<Track> tracks) {
        if (tracks.size() >= MAX_ACTIVE_FEATURES) return;
        List<Candidate> candidates = detectCandidates(frame);
        candidates.sort(Comparator.comparingDouble(Candidate::score).reversed());
        for (Candidate candidate : candidates) {
            if (tracks.size() >= MAX_ACTIVE_FEATURES) break;
            if (hasNearbyTrack(tracks, candidate.x(), candidate.y(), 4.5f)) continue;
            float confidence = clamp((candidate.score() - 7.0f) / 45.0f, 0.35f, 1.0f);
            Track track = new Track(nextTrackId++, candidate.x(), candidate.y(), confidence);
            tracks.add(track);
            knownTracks.put(track.id, track);
        }
    }

    private static List<Candidate> detectCandidates(LumaFrame frame) {
        List<Candidate> candidates = new ArrayList<>();
        int width = frame.width();
        int height = frame.height();
        byte[] pixels = frame.pixels();
        for (int cellY = 2; cellY < height - 2; cellY += FEATURE_CELL) {
            for (int cellX = 2; cellX < width - 2; cellX += FEATURE_CELL) {
                float bestScore = 0.0f;
                int bestX = -1;
                int bestY = -1;
                int endY = Math.min(height - 2, cellY + FEATURE_CELL);
                int endX = Math.min(width - 2, cellX + FEATURE_CELL);
                for (int y = cellY; y < endY; y += 1) {
                    for (int x = cellX; x < endX; x += 1) {
                        int gx = unsigned(pixels[y * width + x + 1]) - unsigned(pixels[y * width + x - 1]);
                        int gy = unsigned(pixels[(y + 1) * width + x]) - unsigned(pixels[(y - 1) * width + x]);
                        int d1 = unsigned(pixels[(y + 1) * width + x + 1])
                            - unsigned(pixels[(y - 1) * width + x - 1]);
                        int d2 = unsigned(pixels[(y + 1) * width + x - 1])
                            - unsigned(pixels[(y - 1) * width + x + 1]);
                        float score = Math.min(Math.abs(gx), Math.abs(gy))
                            + 0.35f * Math.min(Math.abs(d1), Math.abs(d2));
                        if (score > bestScore) {
                            bestScore = score;
                            bestX = x;
                            bestY = y;
                        }
                    }
                }
                if (bestScore >= 7.0f) candidates.add(new Candidate(bestX, bestY, bestScore));
            }
        }
        return candidates;
    }

    private static List<Match> matchTracks(
        byte[] previous,
        byte[] current,
        int width,
        int height,
        List<Track> tracks
    ) {
        List<Match> matches = new ArrayList<>(tracks.size());
        Set<Integer> occupied = new HashSet<>();
        for (Track track : tracks) {
            int sourceX = Math.round(track.x);
            int sourceY = Math.round(track.y);
            if (!patchFits(sourceX, sourceY, width, height, PATCH_RADIUS + SEARCH_RADIUS)) continue;
            int bestError = Integer.MAX_VALUE;
            int bestX = sourceX;
            int bestY = sourceY;
            for (int dy = -SEARCH_RADIUS; dy <= SEARCH_RADIUS; dy += 1) {
                for (int dx = -SEARCH_RADIUS; dx <= SEARCH_RADIUS; dx += 1) {
                    int targetX = sourceX + dx;
                    int targetY = sourceY + dy;
                    if (!patchFits(targetX, targetY, width, height, PATCH_RADIUS)) continue;
                    int error = patchError(previous, current, width, sourceX, sourceY, targetX, targetY);
                    if (error < bestError) {
                        bestError = error;
                        bestX = targetX;
                        bestY = targetY;
                    }
                }
            }
            int sampleCount = (PATCH_RADIUS * 2 + 1) * (PATCH_RADIUS * 2 + 1);
            if (bestError / sampleCount > MAX_PATCH_ERROR) continue;
            int key = bestY * width + bestX;
            if (!occupied.add(key)) continue;
            track.confidence = clamp(1.0f - bestError / (float) (sampleCount * 42), 0.35f, 1.0f);
            matches.add(new Match(track, bestX - sourceX, bestY - sourceY));
        }
        return matches;
    }

    private static int patchError(
        byte[] previous,
        byte[] current,
        int width,
        int sourceX,
        int sourceY,
        int targetX,
        int targetY
    ) {
        int error = 0;
        for (int y = -PATCH_RADIUS; y <= PATCH_RADIUS; y += 1) {
            int sourceOffset = (sourceY + y) * width + sourceX - PATCH_RADIUS;
            int targetOffset = (targetY + y) * width + targetX - PATCH_RADIUS;
            for (int x = 0; x < PATCH_RADIUS * 2 + 1; x += 1) {
                error += Math.abs(unsigned(previous[sourceOffset + x]) - unsigned(current[targetOffset + x]));
            }
        }
        return error;
    }

    private static boolean patchFits(int x, int y, int width, int height, int margin) {
        return x >= margin && y >= margin && x < width - margin && y < height - margin;
    }

    private static boolean hasNearbyTrack(List<Track> tracks, float x, float y, float radius) {
        float squared = radius * radius;
        for (Track track : tracks) {
            float dx = track.x - x;
            float dy = track.y - y;
            if (dx * dx + dy * dy <= squared) return true;
        }
        return false;
    }

    private static ImageQuality imageQuality(LumaFrame frame) {
        byte[] pixels = frame.pixels();
        int width = frame.width();
        int height = frame.height();
        long luminance = 0L;
        long gradients = 0L;
        int luminanceCount = 0;
        int gradientCount = 0;
        for (int y = 1; y < height - 1; y += 2) {
            for (int x = 1; x < width - 1; x += 2) {
                int value = unsigned(pixels[y * width + x]);
                int left = unsigned(pixels[y * width + x - 1]);
                int top = unsigned(pixels[(y - 1) * width + x]);
                luminance += value;
                luminanceCount += 1;
                gradients += Math.abs(value - left) + Math.abs(value - top);
                gradientCount += 2;
            }
        }
        return new ImageQuality(
            luminanceCount == 0 ? 0.0f : luminance / (float) luminanceCount,
            gradientCount == 0 ? 0.0f : gradients / (float) gradientCount
        );
    }

    private static float medianResidual(List<Match> matches, float medianDx, float medianDy) {
        if (matches.isEmpty()) return 0.0f;
        List<Float> residuals = new ArrayList<>(matches.size());
        for (Match match : matches) {
            residuals.add(hypot(match.dx() - medianDx, match.dy() - medianDy));
        }
        return median(residuals, 0.0f);
    }

    private void trimKnownTracks() {
        if (knownTracks.size() <= MAX_KNOWN_FEATURES) return;
        Set<Integer> activeIds = new HashSet<>();
        for (Track track : activeTracks) activeIds.add(track.id);
        Iterator<Map.Entry<Integer, Track>> iterator = knownTracks.entrySet().iterator();
        while (iterator.hasNext() && knownTracks.size() > MAX_KNOWN_FEATURES) {
            Map.Entry<Integer, Track> entry = iterator.next();
            if (!activeIds.contains(entry.getKey())) iterator.remove();
        }
    }

    private static float median(List<Float> values, float fallback) {
        if (values.isEmpty()) return fallback;
        List<Float> ordered = new ArrayList<>(values);
        Collections.sort(ordered);
        return ordered.get(ordered.size() / 2);
    }

    private static int unsigned(byte value) {
        return value & 0xff;
    }

    private static float hypot(float x, float y) {
        return (float) Math.sqrt(x * x + y * y);
    }

    private static float clamp(float value, float minimum, float maximum) {
        return Math.max(minimum, Math.min(maximum, value));
    }

    private record ImageQuality(float brightness, float sharpness) {
        @Override
        public String toString() {
            return String.format(Locale.US, "brightness=%.1f sharpness=%.1f", brightness, sharpness);
        }
    }
}
