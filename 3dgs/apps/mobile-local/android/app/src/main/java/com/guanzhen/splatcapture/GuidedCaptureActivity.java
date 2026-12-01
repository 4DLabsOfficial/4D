package com.guanzhen.splatcapture;

import android.Manifest;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Size;
import android.view.Gravity;
import android.view.Surface;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import androidx.activity.OnBackPressedCallback;
import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.appcompat.app.AppCompatActivity;
import androidx.camera.core.CameraSelector;
import androidx.camera.core.ImageAnalysis;
import androidx.camera.core.ImageProxy;
import androidx.camera.core.Preview;
import androidx.camera.lifecycle.ProcessCameraProvider;
import androidx.camera.video.FallbackStrategy;
import androidx.camera.video.FileOutputOptions;
import androidx.camera.video.PendingRecording;
import androidx.camera.video.Quality;
import androidx.camera.video.QualitySelector;
import androidx.camera.video.Recorder;
import androidx.camera.video.Recording;
import androidx.camera.video.VideoCapture;
import androidx.camera.video.VideoRecordEvent;
import androidx.camera.view.PreviewView;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import com.google.common.util.concurrent.ListenableFuture;
import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Self-contained guided video capture.
 *
 * <p>Camera preview, MP4 recording and sparse visual tracking are all provided by libraries inside
 * this APK. No Google Play AR service or app-store-installed plug-in is required.</p>
 */
public final class GuidedCaptureActivity extends AppCompatActivity implements SensorEventListener {
    public static final String EXTRA_PATH = "capturePath";
    public static final String EXTRA_FILENAME = "captureFilename";
    public static final String EXTRA_SIZE = "captureSize";
    public static final String EXTRA_DURATION_MS = "captureDurationMs";
    public static final String EXTRA_COVERAGE = "captureCoverage";
    public static final String EXTRA_EFFECTIVE_VIEWS = "captureEffectiveViews";
    public static final String EXTRA_UNSUPPORTED = "captureUnsupported";
    public static final String EXTRA_REASON = "captureReason";

    private static final int CAMERA_PERMISSION_REQUEST = 4107;
    private static final long ANALYSIS_INTERVAL_NANOS = 125_000_000L;
    private static final long MIN_CAPTURE_DURATION_MS = 16_000L;
    private static final int MIN_EFFECTIVE_VIEWS = 12;
    private static final int ANALYSIS_LANDSCAPE_WIDTH = 96;
    private static final int ANALYSIS_LANDSCAPE_HEIGHT = 72;

    private final VisualGuidanceEngine guidanceEngine = new VisualGuidanceEngine();
    private final ExecutorService analysisExecutor = Executors.newSingleThreadExecutor();
    private final ExecutorService fileExecutor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean finishingCapture = new AtomicBoolean(false);

    private FrameLayout root;
    private PreviewView previewView;
    private CoverageOverlayView coverageOverlay;
    private TextView statusText;
    private TextView statsText;
    private TextView timerText;
    private ProgressBar coverageProgress;
    private Button captureButton;
    private ProcessCameraProvider cameraProvider;
    private VideoCapture<Recorder> videoCapture;
    private Recording activeRecording;
    private SensorManager sensorManager;
    private Sensor gyroscope;
    private volatile float rotationSpeedDps;
    private volatile boolean cameraStreaming;
    private volatile boolean trackingReady;
    private volatile boolean recording;
    private volatile boolean returnRecordingResult;
    private volatile VisualGuidanceEngine.Result lastResult;
    private long lastAnalysisTimestamp;
    private long recordingStartedAtMs;
    private File recordingFile;
    private boolean rawCameraOnly;

    @Override
    protected void onCreate(@Nullable Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        rawCameraOnly = getIntent().getBooleanExtra("rawCameraOnly", false);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        createUserInterface();
        sensorManager = (SensorManager) getSystemService(SENSOR_SERVICE);
        gyroscope = sensorManager == null ? null : sensorManager.getDefaultSensor(Sensor.TYPE_GYROSCOPE);
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                requestCancel();
            }
        });
    }

    private void createUserInterface() {
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        previewView = new PreviewView(this);
        // COMPATIBLE forces a TextureView. It avoids vendor SurfaceView composition bugs that
        // otherwise present as a black camera behind translucent overlays on some MIUI devices.
        previewView.setImplementationMode(PreviewView.ImplementationMode.COMPATIBLE);
        previewView.setScaleType(PreviewView.ScaleType.FILL_CENTER);
        root.addView(previewView, matchParent());

        coverageOverlay = new CoverageOverlayView(this);
        root.addView(coverageOverlay, matchParent());
        if (rawCameraOnly) coverageOverlay.setVisibility(View.GONE);

        LinearLayout topPanel = new LinearLayout(this);
        topPanel.setOrientation(LinearLayout.VERTICAL);
        topPanel.setPadding(dp(14), dp(11), dp(14), dp(11));
        topPanel.setBackground(roundRect(Color.argb(205, 7, 17, 15), dp(15), Color.argb(55, 255, 255, 255)));
        statusText = textView("Starting camera", 14, Color.WHITE, true);
        statsText = textView("Red to clean. · Yellow overlay is insufficient · Green Effective Overwrite", 11, Color.rgb(184, 204, 196), false);
        topPanel.addView(statusText, wrapMatch());
        topPanel.addView(statsText, wrapMatch());
        if (rawCameraOnly) statsText.setText("Original camera video, without screen tags");
        FrameLayout.LayoutParams topParams = new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        );
        topParams.gravity = Gravity.TOP;
        topParams.setMargins(dp(14), dp(18), dp(14), 0);
        root.addView(topPanel, topParams);

        LinearLayout bottomPanel = new LinearLayout(this);
        bottomPanel.setOrientation(LinearLayout.VERTICAL);
        bottomPanel.setGravity(Gravity.CENTER);
        bottomPanel.setPadding(dp(14), dp(12), dp(14), dp(16));
        bottomPanel.setBackground(roundRect(Color.argb(218, 7, 17, 15), dp(20), Color.argb(55, 255, 255, 255)));

        LinearLayout progressRow = new LinearLayout(this);
        progressRow.setGravity(Gravity.CENTER_VERTICAL);
        progressRow.setOrientation(LinearLayout.HORIZONTAL);
        timerText = textView("00:00", 14, Color.rgb(121, 239, 181), true);
        coverageProgress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        coverageProgress.setMax(100);
        coverageProgress.setProgress(0);
        if (rawCameraOnly) coverageProgress.setVisibility(View.GONE);
        LinearLayout.LayoutParams progressParams = new LinearLayout.LayoutParams(0, dp(6), 1.0f);
        progressParams.setMargins(dp(12), 0, 0, 0);
        progressRow.addView(timerText, new LinearLayout.LayoutParams(dp(54), ViewGroup.LayoutParams.WRAP_CONTENT));
        progressRow.addView(coverageProgress, progressParams);
        bottomPanel.addView(progressRow, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView disclosure = textView(
            "Red and yellow dots indicate that more matching perspectives are needed; filming and guidance are embedded",
            10,
            Color.rgb(151, 172, 163),
            false
        );
        LinearLayout.LayoutParams disclosureParams = new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        );
        if (rawCameraOnly) disclosure.setText("Slow mobile phone. Keep the picture clear.");
        disclosureParams.setMargins(0, dp(8), 0, dp(10));
        bottomPanel.addView(disclosure, disclosureParams);

        LinearLayout actions = new LinearLayout(this);
        actions.setGravity(Gravity.CENTER);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        Button cancelButton = actionButton("Cancel", Color.argb(190, 48, 63, 57), Color.WHITE);
        cancelButton.setOnClickListener(view -> requestCancel());
        captureButton = actionButton("Waiting for video", Color.rgb(121, 239, 181), Color.rgb(6, 34, 24));
        captureButton.setEnabled(false);
        captureButton.setOnClickListener(view -> {
            if (recording) stopCaptureWhenReady();
            else startCapture();
        });
        LinearLayout.LayoutParams actionParams = new LinearLayout.LayoutParams(0, dp(50), 1.0f);
        actionParams.setMargins(dp(5), 0, dp(5), 0);
        actions.addView(cancelButton, actionParams);
        actions.addView(captureButton, actionParams);
        bottomPanel.addView(actions, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout.LayoutParams bottomParams = new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        );
        bottomParams.gravity = Gravity.BOTTOM;
        bottomParams.setMargins(dp(12), 0, dp(12), dp(14));
        root.addView(bottomPanel, bottomParams);
        setContentView(root);
        hideSystemUi();

        previewView.getPreviewStreamState().observe(this, state -> {
            cameraStreaming = state == PreviewView.StreamState.STREAMING;
            if (rawCameraOnly && cameraStreaming && !recording) {
                trackingReady = true;
                captureButton.setEnabled(true);
                captureButton.setText("Start recording");
                statusText.setText("Cameras are ready.");
            }
            if (!cameraStreaming && !recording) {
                captureButton.setEnabled(false);
                captureButton.setText("Waiting for video");
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (sensorManager != null && gyroscope != null) {
            sensorManager.registerListener(this, gyroscope, SensorManager.SENSOR_DELAY_GAME);
        }
        if (ensureCameraPermission()) startCamera();
    }

    @Override
    protected void onPause() {
        if (sensorManager != null) sensorManager.unregisterListener(this);
        if (!isChangingConfigurations() && recording && !finishingCapture.get()) {
            finishCapture(rawCameraOnly);
        }
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (cameraProvider != null) cameraProvider.unbindAll();
        analysisExecutor.shutdownNow();
        fileExecutor.shutdownNow();
        super.onDestroy();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemUi();
    }

    private boolean ensureCameraPermission() {
        ArrayList<String> permissions = new ArrayList<>();
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            permissions.add(Manifest.permission.CAMERA);
        }
        if (
            Build.VERSION.SDK_INT <= Build.VERSION_CODES.P
                && ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE)
                    != PackageManager.PERMISSION_GRANTED
        ) {
            permissions.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
        }
        if (permissions.isEmpty()) return true;
        ActivityCompat.requestPermissions(this, permissions.toArray(new String[0]), CAMERA_PERMISSION_REQUEST);
        return false;
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, @NonNull String[] permissions, @NonNull int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != CAMERA_PERMISSION_REQUEST) return;
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            startCamera();
            return;
        }
        if (!ActivityCompat.shouldShowRequestPermissionRationale(this, Manifest.permission.CAMERA)) {
            new AlertDialog.Builder(this)
                .setTitle("Camera permission required")
                .setMessage("Please allow camera privileges in the system settings to use the guide for filming.")
                .setPositiveButton("Open Settings", (dialog, which) -> {
                    Intent settingsIntent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
                    settingsIntent.setData(Uri.parse("package:" + getPackageName()));
                    startActivity(settingsIntent);
                })
                .setNegativeButton("Cancel", (dialog, which) -> failAsUnsupported("No camera permissions obtained"))
                .show();
        } else {
            failAsUnsupported("No camera permissions obtained");
        }
    }

    private void startCamera() {
        if (cameraProvider != null || isFinishing()) return;
        if (!getPackageManager().hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)) {
            failAsUnsupported("No camera available for the current device");
            return;
        }
        ListenableFuture<ProcessCameraProvider> future = ProcessCameraProvider.getInstance(this);
        future.addListener(() -> {
            try {
                cameraProvider = future.get();
                bindCameraUseCases();
            } catch (Exception exception) {
                failAsUnsupported("Initialization of camera failed: " + readableMessage(exception));
            }
        }, ContextCompat.getMainExecutor(this));
    }

    private void bindCameraUseCases() {
        Preview preview = new Preview.Builder().setTargetRotation(displayRotation()).build();
        preview.setSurfaceProvider(previewView.getSurfaceProvider());

        QualitySelector qualitySelector = QualitySelector.fromOrderedList(
            Arrays.asList(Quality.FHD, Quality.HD, Quality.SD),
            FallbackStrategy.lowerQualityOrHigherThan(Quality.SD)
        );
        Recorder recorder = new Recorder.Builder().setQualitySelector(qualitySelector).build();
        videoCapture = VideoCapture.withOutput(recorder);
        videoCapture.setTargetRotation(displayRotation());

        ImageAnalysis analysis = createImageAnalysis(new Size(640, 480));

        cameraProvider.unbindAll();
        if (rawCameraOnly) {
            // Independent CameraX preview + encoder: no ARCore/SDK scan stream,
            // no image-analysis cadence or coverage gating limits the video.
            cameraProvider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, videoCapture);
            return;
        }
        try {
            cameraProvider.bindToLifecycle(
                this,
                CameraSelector.DEFAULT_BACK_CAMERA,
                preview,
                videoCapture,
                analysis
            );
        } catch (IllegalArgumentException firstFailure) {
            // A few legacy camera HALs accept the three-use-case combination only when analysis
            // uses a small stream. Keep the rear camera and retry with a compatibility size.
            try {
                cameraProvider.unbindAll();
                ImageAnalysis compatibilityAnalysis = createImageAnalysis(new Size(320, 240));
                cameraProvider.bindToLifecycle(
                    this,
                    CameraSelector.DEFAULT_BACK_CAMERA,
                    preview,
                    videoCapture,
                    compatibilityAnalysis
                );
            } catch (Exception secondFailure) {
                failAsUnsupported("Camera does not support simultaneous preview, recording and image analysis");
            }
        }
    }

    private ImageAnalysis createImageAnalysis(Size targetSize) {
        ImageAnalysis analysis = new ImageAnalysis.Builder()
            .setTargetResolution(targetSize)
            .setTargetRotation(displayRotation())
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
            .build();
        analysis.setAnalyzer(analysisExecutor, this::analyzeFrame);
        return analysis;
    }

    private void analyzeFrame(ImageProxy image) {
        try {
            long timestamp = image.getImageInfo().getTimestamp();
            if (timestamp <= 0L) timestamp = System.nanoTime();
            if (timestamp - lastAnalysisTimestamp < ANALYSIS_INTERVAL_NANOS) return;
            lastAnalysisTimestamp = timestamp;
            VisualGuidanceEngine.LumaFrame frame = sampleLuma(image);
            VisualGuidanceEngine.Result result = guidanceEngine.analyze(
                timestamp,
                recording,
                frame,
                rotationSpeedDps
            );
            lastResult = result;
            trackingReady = cameraStreaming
                && result.visibleFeatures() >= 32
                && result.tone() != VisualGuidanceEngine.Tone.WARNING;
            List<CoverageOverlayView.Dot> dots = mapDots(result);
            coverageOverlay.setDots(dots);
            runOnUiThread(() -> updateGuidanceUi(result));
        } catch (RuntimeException exception) {
            runOnUiThread(() -> showCaptureError("Image analysis is not available for the time being. Please reopen the camera."));
        } finally {
            image.close();
        }
    }

    private VisualGuidanceEngine.LumaFrame sampleLuma(ImageProxy image) {
        ImageProxy.PlaneProxy plane = image.getPlanes()[0];
        ByteBuffer buffer = plane.getBuffer();
        int rawWidth = image.getWidth();
        int rawHeight = image.getHeight();
        int rowStride = plane.getRowStride();
        int pixelStride = plane.getPixelStride();
        int rotation = ((image.getImageInfo().getRotationDegrees() % 360) + 360) % 360;
        boolean portrait = rotation == 90 || rotation == 270;
        int outputWidth = portrait ? ANALYSIS_LANDSCAPE_HEIGHT : ANALYSIS_LANDSCAPE_WIDTH;
        int outputHeight = portrait ? ANALYSIS_LANDSCAPE_WIDTH : ANALYSIS_LANDSCAPE_HEIGHT;
        byte[] sampled = new byte[outputWidth * outputHeight];
        for (int outputY = 0; outputY < outputHeight; outputY += 1) {
            float normalizedY = (outputY + 0.5f) / outputHeight;
            for (int outputX = 0; outputX < outputWidth; outputX += 1) {
                float normalizedX = (outputX + 0.5f) / outputWidth;
                int rawX;
                int rawY;
                if (rotation == 90) {
                    rawX = clamp(Math.round(normalizedY * (rawWidth - 1)), 0, rawWidth - 1);
                    rawY = clamp(Math.round((1.0f - normalizedX) * (rawHeight - 1)), 0, rawHeight - 1);
                } else if (rotation == 180) {
                    rawX = clamp(Math.round((1.0f - normalizedX) * (rawWidth - 1)), 0, rawWidth - 1);
                    rawY = clamp(Math.round((1.0f - normalizedY) * (rawHeight - 1)), 0, rawHeight - 1);
                } else if (rotation == 270) {
                    rawX = clamp(Math.round((1.0f - normalizedY) * (rawWidth - 1)), 0, rawWidth - 1);
                    rawY = clamp(Math.round(normalizedX * (rawHeight - 1)), 0, rawHeight - 1);
                } else {
                    rawX = clamp(Math.round(normalizedX * (rawWidth - 1)), 0, rawWidth - 1);
                    rawY = clamp(Math.round(normalizedY * (rawHeight - 1)), 0, rawHeight - 1);
                }
                int offset = rawY * rowStride + rawX * pixelStride;
                sampled[outputY * outputWidth + outputX] = offset < buffer.limit() ? buffer.get(offset) : 0;
            }
        }
        return new VisualGuidanceEngine.LumaFrame(outputWidth, outputHeight, sampled);
    }

    private List<CoverageOverlayView.Dot> mapDots(VisualGuidanceEngine.Result result) {
        int viewWidth = Math.max(1, previewView.getWidth());
        int viewHeight = Math.max(1, previewView.getHeight());
        float imageAspect = result.frameWidth() / (float) result.frameHeight();
        float viewAspect = viewWidth / (float) viewHeight;
        float scaledWidth;
        float scaledHeight;
        float offsetX;
        float offsetY;
        if (imageAspect > viewAspect) {
            scaledHeight = viewHeight;
            scaledWidth = viewHeight * imageAspect;
            offsetX = (viewWidth - scaledWidth) * 0.5f;
            offsetY = 0.0f;
        } else {
            scaledWidth = viewWidth;
            scaledHeight = viewWidth / imageAspect;
            offsetX = 0.0f;
            offsetY = (viewHeight - scaledHeight) * 0.5f;
        }
        List<CoverageOverlayView.Dot> dots = new ArrayList<>(result.dots().size());
        for (VisualGuidanceEngine.Dot dot : result.dots()) {
            dots.add(new CoverageOverlayView.Dot(
                offsetX + dot.normalizedX() * scaledWidth,
                offsetY + dot.normalizedY() * scaledHeight,
                dot.coverageLevel(),
                dot.confidence()
            ));
        }
        return dots;
    }

    private void startCapture() {
        if (!trackingReady || videoCapture == null) {
            Toast.makeText(this, "Please target the area with the details and wait for the footage to stabilize.", Toast.LENGTH_SHORT).show();
            return;
        }
        File cacheRoot = getExternalCacheDir();
        if (cacheRoot == null) cacheRoot = getCacheDir();
        File captureDirectory = new File(cacheRoot, "guided-captures");
        if (!captureDirectory.exists() && !captureDirectory.mkdirs()) {
            showCaptureError("Could not create filming cache directory");
            return;
        }
        String timestamp = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(System.currentTimeMillis());
        recordingFile = new File(captureDirectory, "scan_" + timestamp + ".mp4");
        FileOutputOptions outputOptions = new FileOutputOptions.Builder(recordingFile).build();
        try {
            PendingRecording pendingRecording = videoCapture.getOutput().prepareRecording(this, outputOptions);
            videoCapture.setTargetRotation(displayRotation());
            if (rawCameraOnly) setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_LOCKED);
            guidanceEngine.reset();
            lastResult = null;
            recordingStartedAtMs = SystemClock.elapsedRealtime();
            recording = true;
            returnRecordingResult = false;
            captureButton.setText("Scanning completed");
            captureButton.setEnabled(true);
            statusText.setText(rawCameraOnly ? "Recording original images" : "Keep moving and prioritize red and yellow areas.");
            activeRecording = pendingRecording.start(ContextCompat.getMainExecutor(this), this::handleVideoEvent);
        } catch (RuntimeException exception) {
            recording = false;
            showCaptureError("Could not close temporary folder: %s: " + readableMessage(exception));
        }
    }

    private void handleVideoEvent(VideoRecordEvent event) {
        if (rawCameraOnly && event instanceof VideoRecordEvent.Status) {
            timerText.setText(formatDuration(event.getRecordingStats().getRecordedDurationNanos() / 1_000_000L));
        }
        if (event instanceof VideoRecordEvent.Finalize finalizeEvent) {
            activeRecording = null;
            recording = false;
            if (finalizeEvent.hasError()) {
                if (recordingFile != null && recordingFile.isFile()) recordingFile.delete();
                finishingCapture.set(false);
                showCaptureError("Failed to save video, error code " + finalizeEvent.getError());
                captureButton.setText(trackingReady ? "Start scanning." : "Waiting for video");
                captureButton.setEnabled(trackingReady);
                return;
            }
            completeCapture(returnRecordingResult);
        }
    }

    private void stopCaptureWhenReady() {
        long duration = SystemClock.elapsedRealtime() - recordingStartedAtMs;
        if (rawCameraOnly) {
            if (duration < 1_000L) {
                Toast.makeText(this, "Please at least shoot.1s", Toast.LENGTH_SHORT).show();
                return;
            }
            finishCapture(true);
            return;
        }
        int effectiveViews = lastResult == null ? 0 : lastResult.effectiveViews();
        if (duration < MIN_CAPTURE_DURATION_MS) {
            long remaining = (MIN_CAPTURE_DURATION_MS - duration + 999L) / 1_000L;
            Toast.makeText(this, "At least keep shooting.16Seconds. I need some more." + remaining + "s", Toast.LENGTH_SHORT).show();
            return;
        }
        if (effectiveViews < MIN_EFFECTIVE_VIEWS) {
            Toast.makeText(this, "There’s not enough effective perspective. Please continue to move slowly to the red and yellow regions.", Toast.LENGTH_SHORT).show();
            return;
        }
        finishCapture(true);
    }

    private void finishCapture(boolean returnResult) {
        if (!finishingCapture.compareAndSet(false, true)) return;
        returnRecordingResult = returnResult;
        Recording recordingToStop = activeRecording;
        if (recordingToStop != null) {
            recordingToStop.stop();
        } else {
            completeCapture(returnResult);
        }
    }

    private void completeCapture(boolean returnResult) {
        long duration = Math.max(0L, SystemClock.elapsedRealtime() - recordingStartedAtMs);
        if (returnResult && recordingFile != null && recordingFile.isFile() && recordingFile.length() > 0L) {
            File completedFile = recordingFile;
            int coverage = lastResult == null ? 0 : lastResult.sceneCoveragePercent();
            int effectiveViews = lastResult == null ? 0 : lastResult.effectiveViews();
            captureButton.setEnabled(false);
            captureButton.setText("Saving");
            statusText.setText("Saving original video to system album");
            fileExecutor.execute(() -> {
                String albumError = null;
                try {
                    VideoGalleryStore.publish(this, completedFile);
                } catch (IOException exception) {
                    albumError = readableMessage(exception);
                }
                String finalAlbumError = albumError;
                runOnUiThread(() -> {
                    Intent result = new Intent();
                    result.putExtra(EXTRA_PATH, completedFile.getAbsolutePath());
                    result.putExtra(EXTRA_FILENAME, completedFile.getName());
                    result.putExtra(EXTRA_SIZE, completedFile.length());
                    result.putExtra(EXTRA_DURATION_MS, duration);
                    result.putExtra(EXTRA_COVERAGE, coverage);
                    result.putExtra(EXTRA_EFFECTIVE_VIEWS, effectiveViews);
                    result.putExtra("captureVideoSource", "camerax");
                    result.putExtra("captureGallerySaved", finalAlbumError == null);
                    if (finalAlbumError != null) {
                        Toast.makeText(this, "Video can be uploaded, but save to album failed: " + finalAlbumError, Toast.LENGTH_LONG).show();
                    }
                    setResult(RESULT_OK, result);
                    finish();
                });
            });
            return;
        } else {
            if (recordingFile != null && recordingFile.isFile()) recordingFile.delete();
            setResult(RESULT_CANCELED);
        }
        finish();
    }

    private void updateGuidanceUi(VisualGuidanceEngine.Result result) {
        statusText.setText(result.message());
        statusText.setTextColor(switch (result.tone()) {
            case WARNING -> Color.rgb(255, 176, 138);
            case GOOD -> Color.rgb(121, 239, 181);
            case READY -> Color.WHITE;
            case SEARCHING -> Color.rgb(255, 211, 132);
        });
        if (!recording) {
            captureButton.setEnabled(trackingReady);
            captureButton.setText(trackingReady ? "Start scanning." : "Waiting for video");
            statsText.setText(String.format(
                Locale.SIMPLIFIED_CHINESE,
                "Track Point %d · Expected adjacent overlap %d%%",
                result.visibleFeatures(),
                result.expectedOverlapPercent()
            ));
            timerText.setText(formatDuration(0L));
            coverageProgress.setProgress(0);
            return;
        }
        long duration = SystemClock.elapsedRealtime() - recordingStartedAtMs;
        timerText.setText(formatDuration(duration));
        coverageProgress.setProgress(result.sceneCoveragePercent());
        statsText.setText(String.format(
            Locale.SIMPLIFIED_CHINESE,
            "Effective perspectives %d · Override the whole process %d%% · Current %d%% · Adjacent overlap %d%%",
            result.effectiveViews(),
            result.sceneCoveragePercent(),
            result.coveragePercent(),
            result.expectedOverlapPercent()
        ));
    }

    private void requestCancel() {
        if (!recording) {
            setResult(RESULT_CANCELED);
            finish();
            return;
        }
        new AlertDialog.Builder(this)
            .setTitle("Give up this scan?")
            .setMessage("Videos not yet uploaded will be deleted.")
            .setPositiveButton("Give up.", (dialog, which) -> finishCapture(false))
            .setNegativeButton("Keep scanning.", null)
            .show();
    }

    private void failAsUnsupported(String reason) {
        if (isFinishing()) return;
        Intent result = new Intent();
        result.putExtra(EXTRA_UNSUPPORTED, true);
        result.putExtra(EXTRA_REASON, reason);
        setResult(RESULT_CANCELED, result);
        finish();
    }

    private void showCaptureError(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
        statusText.setText(message);
        statusText.setTextColor(Color.rgb(255, 141, 133));
    }

    @Override
    public void onSensorChanged(SensorEvent event) {
        if (event.sensor.getType() != Sensor.TYPE_GYROSCOPE || event.values.length < 3) return;
        float radiansPerSecond = (float) Math.sqrt(
            event.values[0] * event.values[0]
                + event.values[1] * event.values[1]
                + event.values[2] * event.values[2]
        );
        float next = (float) Math.toDegrees(radiansPerSecond);
        rotationSpeedDps = rotationSpeedDps * 0.72f + next * 0.28f;
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {
        // Gyroscope accuracy changes do not require recalibration for speed-only guidance.
    }

    private int displayRotation() {
        return previewView.getDisplay() == null ? Surface.ROTATION_0 : previewView.getDisplay().getRotation();
    }

    private static int clamp(int value, int minimum, int maximum) {
        return Math.max(minimum, Math.min(maximum, value));
    }

    private static String readableMessage(Throwable throwable) {
        Throwable current = throwable;
        while (current.getCause() != null) current = current.getCause();
        String message = current.getMessage();
        return message == null || message.isBlank() ? current.getClass().getSimpleName() : message;
    }

    private FrameLayout.LayoutParams matchParent() {
        return new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
    }

    private LinearLayout.LayoutParams wrapMatch() {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        );
        params.setMargins(0, dp(2), 0, dp(2));
        return params;
    }

    private TextView textView(String value, int sp, int color, boolean bold) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        view.setGravity(Gravity.START);
        if (bold) view.setTypeface(view.getTypeface(), android.graphics.Typeface.BOLD);
        return view;
    }

    private Button actionButton(String label, int background, int foreground) {
        Button button = new Button(this);
        button.setText(label);
        button.setTextColor(foreground);
        button.setTextSize(14);
        button.setAllCaps(false);
        button.setTypeface(button.getTypeface(), android.graphics.Typeface.BOLD);
        button.setBackground(roundRect(background, dp(14), Color.TRANSPARENT));
        return button;
    }

    private GradientDrawable roundRect(int color, int radius, int strokeColor) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(color);
        drawable.setCornerRadius(radius);
        if (strokeColor != Color.TRANSPARENT) drawable.setStroke(dp(1), strokeColor);
        return drawable;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private String formatDuration(long durationMs) {
        long seconds = durationMs / 1_000L;
        return String.format(Locale.US, "%02d:%02d", seconds / 60L, seconds % 60L);
    }

    private void hideSystemUi() {
        getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
        );
    }
}
