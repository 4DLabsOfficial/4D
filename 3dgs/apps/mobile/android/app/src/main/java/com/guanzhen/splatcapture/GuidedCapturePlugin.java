package com.guanzhen.splatcapture;

import android.app.Activity;
import android.content.ContentResolver;
import android.content.ClipData;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.SystemClock;
import android.provider.DocumentsContract;
import android.provider.OpenableColumns;
import android.util.Base64;
import androidx.activity.result.ActivityResult;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Map;
import java.util.ArrayList;
import java.util.List;
import java.util.HashSet;
import java.util.Set;
import java.util.Locale;
import java.util.TreeMap;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import okhttp3.Call;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okio.BufferedSink;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Capacitor bridge for bundled guided recording and resumable native-file upload. */
@CapacitorPlugin(name = "GuidedCapture")
public final class GuidedCapturePlugin extends Plugin {
    private static final String TUS_VERSION = "1.0.0";
    private static final int CHUNK_BYTES = 10 * 1024 * 1024;
    private final ExecutorService uploadExecutor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean uploadCancelled = new AtomicBoolean(false);
    private final ExecutorService frameExecutor = Executors.newSingleThreadExecutor();
    private final AtomicReference<AtomicBoolean> frameOperation = new AtomicReference<>();
    private final OkHttpClient httpClient = new OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(0, TimeUnit.SECONDS)
        .build();
    private volatile Call activeCall;
    private boolean captureSetupPending;

    @PluginMethod
    public void configureGuidance(PluginCall call) {
        // Compatibility with a cached web bundle, or an older hosted client.
        // The offline guide does not consume or persist vendor credentials.
        call.resolve();
    }

    @PluginMethod
    public void clearGuidanceAuthorization(PluginCall call) {
        call.resolve();
    }

    @PluginMethod
    public void prepareVideoFrames(PluginCall call) {
        if (!BuildConfig.LOCAL_FRAME_STAGE) {
            call.reject("On-device frame selection is not enabled in this build.");
            return;
        }
        final File source;
        final int minimum = Math.max(20, call.getInt("minImages", 20));
        try {
            source = checkedCaptureFile(call.getString("path", ""));
            if (!source.getName().toLowerCase(Locale.ROOT).endsWith(".mp4") || source.length() <= 0 ||
                    minimum > AndroidVideoFrameBestN.MAXIMUM) throw new IOException("Invalid MP4 or frame count");
        } catch (IOException invalid) {
            call.reject("Please select non-empty MP4 Video");
            return;
        }
        AtomicBoolean cancelled = new AtomicBoolean(false);
        if (!frameOperation.compareAndSet(null, cancelled)) {
            call.reject("Already video selection is underway");
            return;
        }
        frameExecutor.execute(() -> {
            File output = null;
            boolean keep = false;
            try {
                output = File.createTempFile("video_frames_", ".zip", captureCacheDirectory());
                NativeVideoFrameStage.Result archive = NativeVideoFrameStage.build(source, output, minimum, cancelled, (phase, percent) -> {
                    JSObject event = new JSObject();
                    event.put("phase", phase);
                    event.put("percent", percent);
                    notifyListeners("videoFrameProgress", event);
                });
                if (cancelled.get()) throw new CancellationException();
                JSObject result = new JSObject();
                result.put("path", output.getAbsolutePath());
                result.put("size", output.length());
                result.put("lastModified", output.lastModified());
                result.put("contentType", "application/zip");
                result.put("frameCount", archive.selected);
                result.put("candidateCount", archive.candidates);
                result.put("scoringSeconds", archive.scoringSeconds);
                result.put("exportSeconds", archive.exportSeconds);
                keep = true;
                call.resolve(result);
            } catch (CancellationException stopped) {
                resolveCaptureCancelled(call);
            } catch (LinkageError missing) {
                call.reject("This build is missing the canonical selector. You can still upload the original video.");
            } catch (Exception failure) {
                call.reject(failure.getMessage() == null ? "Cell phone frame failed, original video was not modified" : failure.getMessage());
            } finally {
                if (output != null && !keep) output.delete();
                frameOperation.compareAndSet(cancelled, null);
            }
        });
    }

    @PluginMethod
    public void cancelVideoFrames(PluginCall call) {
        AtomicBoolean active = frameOperation.get();
        if (active != null) active.set(true);
        call.resolve();
    }

    @PluginMethod
    public void startCapture(PluginCall call) {
        Activity activity = getActivity();
        if (activity == null) { resolveCaptureCancelled(call); return; }
        final boolean wallSweep = BuildConfig.LOCAL_FRAME_STAGE && !"multi_height".equals(call.getString("guideMode"));
        activity.runOnUiThread(() -> {
            if (captureSetupPending) { resolveCaptureCancelled(call); return; }
            captureSetupPending = true;
            ArCoreCaptureGate.check(activity, () -> {
                Intent intent = new Intent(getContext(), com.guanzhen.splatcapture.guidance.ClearGuideActivity.class)
                    .putExtra("allowOrdinaryCapture", false)
                    .putExtra("wallSweepGuide", wallSweep)
                    .putExtra("matchWallPanorama", BuildConfig.LOCAL_FRAME_STAGE)
                    .putExtra("denseCaptureReview", BuildConfig.DENSE_CAPTURE_REVIEW);
                startActivityForResult(call, intent, "captureFinished");
            }, () -> cancelCaptureSetup(call));
        });
    }

    private void cancelCaptureSetup(PluginCall call) {
        captureSetupPending = false;
        resolveCaptureCancelled(call);
    }

    private void resolveCaptureCancelled(PluginCall call) {
        JSObject result = new JSObject();
        result.put("cancelled", true);
        result.put("unsupported", false);
        call.resolve(result);
    }

    @PluginMethod
    public void selectVideo(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("video/mp4");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        startActivityForResult(call, intent, "videoSelected");
    }

    @ActivityCallback
    private void videoSelected(PluginCall call, ActivityResult activityResult) {
        if (call == null) return;
        Intent data = activityResult.getData();
        Uri uri = data == null ? null : data.getData();
        if (activityResult.getResultCode() != Activity.RESULT_OK || uri == null) {
            JSObject cancelled = new JSObject();
            cancelled.put("cancelled", true);
            call.resolve(cancelled);
            return;
        }
        uploadExecutor.execute(() -> {
            try {
                call.resolve(copySelectedFile(uri, false));
            } catch (Exception exception) {
                call.reject("Can not get message: %s %s: " + exception.getMessage(), "VIDEO_SELECTION_FAILED", exception);
            }
        });
    }

    @PluginMethod
    public void selectImages(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("image/*");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, call.getBoolean("jpegPngOnly", false)
            ? new String[]{"image/jpeg", "image/png"} : new String[]{"image/jpeg", "image/png", "image/webp"});
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        startActivityForResult(call, intent, "imagesSelected");
    }

    @PluginMethod
    public void selectImageArchive(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/zip");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"application/zip", "application/x-zip-compressed"});
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        startActivityForResult(call, intent, "archiveSelected");
    }

    @ActivityCallback
    private void archiveSelected(PluginCall call, ActivityResult activityResult) {
        if (call == null) return;
        Intent data = activityResult.getData();
        Uri uri = data == null ? null : data.getData();
        if (activityResult.getResultCode() != Activity.RESULT_OK || uri == null) {
            JSObject cancelled = new JSObject();
            cancelled.put("cancelled", true);
            call.resolve(cancelled);
            return;
        }
        uploadExecutor.execute(() -> {
            try { call.resolve(copySelectedFile(uri, true)); }
            catch (Exception exception) {
                call.reject("Could not close temporary folder: %sZIP: " + exception.getMessage(), "IMAGE_SELECTION_FAILED", exception);
            }
        });
    }

    @ActivityCallback
    private void imagesSelected(PluginCall call, ActivityResult activityResult) {
        if (call == null) return;
        Intent data = activityResult.getData();
        if (activityResult.getResultCode() != Activity.RESULT_OK || data == null) {
            JSObject cancelled = new JSObject();
            cancelled.put("cancelled", true);
            call.resolve(cancelled);
            return;
        }
        List<Uri> images = new ArrayList<>();
        Set<Uri> seen = new HashSet<>();
        ClipData clips = data.getClipData();
        if (clips != null) {
            for (int i = 0; i < clips.getItemCount(); i++) {
                Uri uri = clips.getItemAt(i).getUri();
                if (seen.add(uri)) images.add(uri);
            }
        } else if (data.getData() != null) images.add(data.getData());
        int maximum = Math.min(10000, Math.max(2, call.getInt("maxImages", 10000)));
        int minimum = Math.min(maximum, Math.max(2, call.getInt("minImages", 2)));
        if (images.size() < minimum) {
            call.reject("At least. " + minimum + " A picture of the same scene. " + images.size() + " Chang. Please by-election before uploading.", "INVALID_IMAGE_COUNT");
            return;
        }
        if (images.size() > maximum) {
            call.reject("Maximum optional " + maximum + " A photo.", "INVALID_IMAGE_COUNT");
            return;
        }
        uploadExecutor.execute(() -> {
            try { call.resolve(packSelectedImages(images)); }
            catch (Exception exception) {
                call.reject("Can not get folder: %s: %s: " + exception.getMessage(), "IMAGE_SELECTION_FAILED", exception);
            }
        });
    }

    private JSObject packSelectedImages(List<Uri> images) throws IOException {
        File destination = File.createTempFile("photos_", ".zip", captureCacheDirectory());
        boolean complete = false;
        long total = 0;
        Set<String> names = new HashSet<>();
        ContentResolver resolver = getContext().getContentResolver();
        try {
            try (FileOutputStream raw = new FileOutputStream(destination);
                 ZipOutputStream archive = new ZipOutputStream(raw)) {
                // Same streaming photo packing as Local; preserve original bytes/alpha.
                archive.setLevel(0);
                byte[] buffer = new byte[1024 * 1024];
                for (int i = 0; i < images.size(); i++) {
                    Uri uri = images.get(i);
                    String name = null;
                    try (Cursor cursor = resolver.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                        if (cursor != null && cursor.moveToFirst()) name = cursor.getString(0);
                    }
                    name = safeFilename(name);
                    String lower = name.toLowerCase(Locale.ROOT);
                    if (!(lower.endsWith(".jpg") || lower.endsWith(".jpeg") || lower.endsWith(".png") || lower.endsWith(".webp"))) {
                        throw new IOException("Only supportJPEG, PNGandWebPPhoto: " + name);
                    }
                    if (!names.add(lower)) throw new IOException("Photo file name repeats, please use a single scene directory: " + name);
                    archive.putNextEntry(new ZipEntry("images/" + name));
                    long imageBytes = 0;
                    try (InputStream input = resolver.openInputStream(uri)) {
                        if (input == null) throw new IOException("Can not open message: " + name);
                        int count;
                        while ((count = input.read(buffer)) != -1) {
                            if (Thread.currentThread().isInterrupted()) throw new IOException("Operation cancelled");
                            total += count;
                            imageBytes += count;
                            if (total > 4_000_000_000L) throw new IOException("Multi-photo packing cap4GB, please upload the larger data set to the readyZIP");
                            archive.write(buffer, 0, count);
                        }
                    }
                    if (imageBytes == 0) throw new IOException("Photo is empty: " + name);
                    archive.closeEntry();
                    JSObject progress = new JSObject();
                    progress.put("percent", (i + 1) * 100.0 / images.size());
                    notifyListeners("imagePackProgress", progress);
                }
                archive.finish();
                raw.getFD().sync();
            }
            complete = true;
        } finally {
            if (!complete) destination.delete();
        }
        JSObject result = new JSObject();
        result.put("cancelled", false);
        result.put("path", destination.getAbsolutePath());
        result.put("filename", destination.getName());
        result.put("size", destination.length());
        result.put("lastModified", destination.lastModified());
        result.put("contentType", "application/zip");
        return result;
    }

    @ActivityCallback
    private void captureFinished(PluginCall call, ActivityResult activityResult) {
        captureSetupPending = false;
        if (call == null) return;
        Intent data = activityResult.getData();
        if (activityResult.getResultCode() != Activity.RESULT_OK || data == null) {
            JSObject cancelled = new JSObject();
            cancelled.put("cancelled", true);
            cancelled.put("unsupported", data != null && data.getBooleanExtra(GuidedCaptureActivity.EXTRA_UNSUPPORTED, false));
            cancelled.put("reason", data == null ? "" : data.getStringExtra(GuidedCaptureActivity.EXTRA_REASON));
            call.resolve(cancelled);
            return;
        }
        JSObject result = new JSObject();
        result.put("cancelled", false);
        result.put("unsupported", false);
        result.put("path", data.getStringExtra(GuidedCaptureActivity.EXTRA_PATH));
        result.put("filename", data.getStringExtra(GuidedCaptureActivity.EXTRA_FILENAME));
        result.put("size", data.getLongExtra(GuidedCaptureActivity.EXTRA_SIZE, 0L));
        result.put("durationMs", data.getLongExtra(GuidedCaptureActivity.EXTRA_DURATION_MS, 0L));
        result.put("coverage", data.getIntExtra(GuidedCaptureActivity.EXTRA_COVERAGE, 0));
        result.put("effectiveViews", data.getIntExtra(GuidedCaptureActivity.EXTRA_EFFECTIVE_VIEWS, 0));
        result.put("contentType", "video/mp4");
        String engine = data.getStringExtra("captureGuidanceEngine");
        result.put("guidanceEngine", engine);
        result.put("videoSource", data.getStringExtra("captureVideoSource"));
        if ("camerax".equals(data.getStringExtra("captureVideoSource"))) {
            result.put("gallerySaved", data.getBooleanExtra("captureGallerySaved", false));
        }
        if ("arcore_room_guide".equals(engine)) {
            // Publish RGB camera frames, never screen coverage marks.
            uploadExecutor.execute(() -> {
                try {
                    VideoGalleryStore.publish(getContext(), new File(data.getStringExtra(GuidedCaptureActivity.EXTRA_PATH)));
                    result.put("gallerySaved", true);
                } catch (Exception exception) {
                    result.put("gallerySaved", false);
                }
                call.resolve(result);
            });
        } else {
            call.resolve(result);
        }
    }

    @PluginMethod
    public void uploadCapture(PluginCall call) {
        String rawPath = call.getString("path", "");
        String endpoint = call.getString("endpoint", "");
        String token = call.getString("token", "");
        String uploadId = call.getString("uploadId", "");
        String filename = call.getString("filename", "capture.mp4");
        String contentType = call.getString("contentType", "video/mp4");
        File file;
        try {
            file = checkedCaptureFile(rawPath);
        } catch (IOException exception) {
            call.reject("Photography file not available", "INVALID_CAPTURE_FILE", exception);
            return;
        }
        if (endpoint.isBlank() || token.isBlank() || uploadId.isBlank()) {
            call.reject("Upload parameters are incomplete", "INVALID_UPLOAD_PARAMETERS");
            return;
        }
        uploadCancelled.set(false);
        uploadExecutor.execute(() -> {
            try {
                long sent = uploadTusFile(file, endpoint, token, uploadId, filename, contentType);
                JSObject result = new JSObject();
                result.put("sent", sent);
                result.put("total", file.length());
                call.resolve(result);
            } catch (UploadCancelledException exception) {
                call.reject("Upload suspended. Click again to continue from breakpoint", "UPLOAD_PAUSED");
            } catch (Exception exception) {
                call.reject("Video upload failed: " + exception.getMessage(), "NATIVE_UPLOAD_FAILED", exception);
            } finally {
                activeCall = null;
            }
        });
    }

    @PluginMethod
    public void readCaptureChunk(PluginCall call) {
        final File file;
        final long offset = call.getLong("offset", -1L);
        final int length = call.getInt("length", 0);
        try {
            file = checkedCaptureFile(call.getString("path", ""));
        } catch (IOException exception) {
            call.reject("Photography file not available", "INVALID_CAPTURE_FILE");
            return;
        }
        uploadExecutor.execute(() -> {
            try {
                byte[] bytes = CaptureChunkReader.read(file, offset, length);
                JSObject result = new JSObject();
                result.put("base64", Base64.encodeToString(bytes, Base64.NO_WRAP));
                result.put("bytes", bytes.length);
                call.resolve(result);
            } catch (IOException exception) {
                call.reject("Could not read supplement material fraction", "CAPTURE_CHUNK_FAILED");
            }
        });
    }

    @PluginMethod
    public void hashCapture(PluginCall call) {
        File file;
        try {
            file = checkedCaptureFile(call.getString("path", ""));
        } catch (IOException exception) {
            call.reject("Photography file not available", "INVALID_CAPTURE_FILE", exception);
            return;
        }
        uploadExecutor.execute(() -> {
            try {
                MessageDigest digest = MessageDigest.getInstance("MD5");
                byte[] buffer = new byte[1024 * 1024];
                try (FileInputStream source = new FileInputStream(file)) {
                    int count;
                    while ((count = source.read(buffer)) >= 0) digest.update(buffer, 0, count);
                }
                StringBuilder encoded = new StringBuilder(32);
                for (byte value : digest.digest()) encoded.append(String.format("%02x", value & 0xff));
                JSObject result = new JSObject();
                result.put("md5", encoded.toString());
                result.put("size", file.length());
                call.resolve(result);
            } catch (IOException | NoSuchAlgorithmException exception) {
                call.reject("Could not verify camera file", "CAPTURE_HASH_FAILED", exception);
            }
        });
    }

    @PluginMethod
    public void uploadCaptureMultipart(PluginCall call) {
        File file;
        try {
            file = checkedCaptureFile(call.getString("path", ""));
        } catch (IOException exception) {
            call.reject("Photography file not available", "INVALID_CAPTURE_FILE", exception);
            return;
        }
        String platformBaseUrl = call.getString("platformBaseUrl", "");
        String token = call.getString("token", "");
        Integer fileId = call.getInt("fileId");
        String uploadId = call.getString("uploadId", "");
        Integer requestedPartSize = call.getInt("partSize");
        int partSize = requestedPartSize == null ? 5 * 1024 * 1024 : requestedPartSize;
        if (platformBaseUrl.isBlank() || token.isBlank() || fileId == null || uploadId.isBlank() || partSize <= 0) {
            call.reject("Cloud multipart upload parameters are incomplete.", "INVALID_UPLOAD_PARAMETERS");
            return;
        }
        uploadCancelled.set(false);
        uploadExecutor.execute(() -> {
            try {
                long sent = uploadMultipartFile(file, platformBaseUrl, token, fileId, uploadId, partSize);
                JSObject result = new JSObject();
                result.put("sent", sent);
                result.put("total", file.length());
                call.resolve(result);
            } catch (UploadCancelledException exception) {
                call.reject("Upload suspended. Click again to continue from breakpoint", "UPLOAD_PAUSED");
            } catch (Exception exception) {
                call.reject("Video upload failed: " + exception.getMessage(), "NATIVE_UPLOAD_FAILED", exception);
            } finally {
                activeCall = null;
            }
        });
    }

    @PluginMethod
    public void pauseUpload(PluginCall call) {
        uploadCancelled.set(true);
        Call callToCancel = activeCall;
        if (callToCancel != null) callToCancel.cancel();
        call.resolve();
    }

    @PluginMethod
    public void deleteCapture(PluginCall call) {
        try {
            File file = checkedCaptureFile(call.getString("path", ""));
            JSObject result = new JSObject();
            result.put("deleted", !file.exists() || file.delete());
            call.resolve(result);
        } catch (IOException exception) {
            call.reject("Could not clear camera cache", "INVALID_CAPTURE_FILE", exception);
        }
    }

    @Override
    protected void handleOnDestroy() {
        uploadCancelled.set(true);
        Call callToCancel = activeCall;
        if (callToCancel != null) callToCancel.cancel();
        uploadExecutor.shutdownNow();
        super.handleOnDestroy();
    }

    private long uploadTusFile(
        File file,
        String endpoint,
        String token,
        String uploadId,
        String filename,
        String contentType
    ) throws IOException, UploadCancelledException, InterruptedException, URISyntaxException {
        String normalizedEndpoint = endpoint.endsWith("/") ? endpoint : endpoint + "/";
        String uploadUrl = normalizedEndpoint + uploadId;
        long offset = queryOffset(uploadUrl, token);
        if (offset < 0L) {
            uploadUrl = createUpload(normalizedEndpoint, token, uploadId, filename, contentType, file.length());
            offset = 0L;
        }
        if (offset > file.length()) throw new IOException("Server breakpoints exceed local file size");
        emitUploadProgress(offset, file.length());
        while (offset < file.length()) {
            checkCancelled();
            long length = Math.min(CHUNK_BYTES, file.length() - offset);
            IOException lastError = null;
            boolean sent = false;
            for (int attempt = 0; attempt < 6 && !sent; attempt += 1) {
                checkCancelled();
                try {
                    long nextOffset = patchChunk(uploadUrl, token, file, offset, length);
                    if (nextOffset <= offset) throw new IOException("Server does not advance upload breakpoint");
                    offset = nextOffset;
                    sent = true;
                    emitUploadProgress(offset, file.length());
                } catch (IOException exception) {
                    lastError = exception;
                    if (uploadCancelled.get()) throw new UploadCancelledException();
                    if (attempt == 5) break;
                    Thread.sleep(Math.min(30_000L, 1_000L << attempt));
                    long serverOffset = queryOffset(uploadUrl, token);
                    if (serverOffset >= 0L) offset = serverOffset;
                }
            }
            if (!sent) throw lastError == null ? new IOException("Failed to upload a part") : lastError;
        }
        return offset;
    }

    private long queryOffset(String uploadUrl, String token) throws IOException {
        Request request = new Request.Builder()
            .url(uploadUrl)
            .head()
            .header("Tus-Resumable", TUS_VERSION)
            .header("Authorization", "Bearer " + token)
            .build();
        try (Response response = execute(request)) {
            if (response.code() == 404 || response.code() == 410) return -1L;
            if (!response.isSuccessful()) throw new IOException("Breakpoint Query BackHTTP " + response.code());
            String offset = response.header("Upload-Offset");
            if (offset == null) throw new IOException("Breakpoint response missingUpload-Offset");
            return Long.parseLong(offset);
        }
    }

    private String createUpload(
        String endpoint,
        String token,
        String uploadId,
        String filename,
        String contentType,
        long size
    ) throws IOException, URISyntaxException {
        String metadata = "uploadId " + base64(uploadId)
            + ",filename " + base64(filename)
            + ",filetype " + base64(contentType);
        Request request = new Request.Builder()
            .url(endpoint)
            .post(RequestBody.create(new byte[0], null))
            .header("Tus-Resumable", TUS_VERSION)
            .header("Authorization", "Bearer " + token)
            .header("Upload-Length", Long.toString(size))
            .header("Upload-Metadata", metadata)
            .build();
        try (Response response = execute(request)) {
            if (response.code() != 201) throw new IOException("Create Upload ReturnHTTP " + response.code());
            String location = response.header("Location");
            if (location == null || location.isBlank()) throw new IOException("Create Upload MissingLocation");
            URI base = new URI(endpoint);
            return base.resolve(location).toString();
        }
    }

    private long patchChunk(
        String uploadUrl,
        String token,
        File file,
        long offset,
        long length
    ) throws IOException {
        RequestBody body = new FileRangeRequestBody(
            file,
            offset,
            length,
            MediaType.get("application/offset+octet-stream")
        );
        Request request = new Request.Builder()
            .url(uploadUrl)
            .patch(body)
            .header("Tus-Resumable", TUS_VERSION)
            .header("Authorization", "Bearer " + token)
            .header("Upload-Offset", Long.toString(offset))
            .header("Content-Type", "application/offset+octet-stream")
            .build();
        try (Response response = execute(request)) {
            if (response.code() != 204) throw new IOException("Upload Snippets BackHTTP " + response.code());
            String nextOffset = response.header("Upload-Offset");
            return nextOffset == null ? offset + length : Long.parseLong(nextOffset);
        }
    }

    private long uploadMultipartFile(
        File file,
        String rawBaseUrl,
        String token,
        int fileId,
        String uploadId,
        int partSize
    ) throws IOException, JSONException, UploadCancelledException, InterruptedException {
        String baseUrl = rawBaseUrl.replaceAll("/+$", "");
        String apiPrefix = baseUrl.endsWith("/api") ? baseUrl : baseUrl + "/api";
        Map<Integer, String> completed = queryMultipartParts(apiPrefix, token, fileId, uploadId);
        int totalParts = (int) ((file.length() + partSize - 1L) / partSize);
        long sent = 0L;
        for (int partNumber = 1; partNumber <= totalParts; partNumber += 1) {
            long offset = (long) (partNumber - 1) * partSize;
            long length = Math.min(partSize, file.length() - offset);
            if (completed.containsKey(partNumber)) {
                sent += length;
                emitUploadProgress(sent, file.length());
                continue;
            }
            checkCancelled();
            MultipartPartTarget target = requestMultipartPart(
                apiPrefix,
                token,
                fileId,
                uploadId,
                partNumber
            );
            IOException lastError = null;
            for (int attempt = 0; attempt < 6; attempt += 1) {
                try {
                    String etag = putMultipartPart(target, file, offset, length);
                    completed.put(partNumber, etag);
                    sent += length;
                    emitUploadProgress(sent, file.length());
                    lastError = null;
                    break;
                } catch (IOException exception) {
                    lastError = exception;
                    if (uploadCancelled.get() || attempt == 5) break;
                    Thread.sleep(Math.min(30_000L, 1_000L << attempt));
                    target = requestMultipartPart(apiPrefix, token, fileId, uploadId, partNumber);
                }
            }
            if (lastError != null) throw lastError;
        }
        completeMultipart(apiPrefix, token, fileId, uploadId, completed);
        return sent;
    }

    private Map<Integer, String> queryMultipartParts(
        String apiPrefix,
        String token,
        int fileId,
        String uploadId
    ) throws IOException, JSONException {
        String url = apiPrefix + "/files/" + fileId + "/upload-status?upload_id="
            + java.net.URLEncoder.encode(uploadId, StandardCharsets.UTF_8.name());
        Request request = new Request.Builder()
            .url(url)
            .get()
            .header("Authorization", "Bearer " + token)
            .build();
        try (Response response = execute(request)) {
            if (!response.isSuccessful()) throw new IOException("Query Segment ReturnHTTP " + response.code());
            JSONObject body = responseObject(response);
            JSONArray parts = body.optJSONArray("completed_parts");
            Map<Integer, String> completed = new TreeMap<>();
            if (parts != null) {
                for (int index = 0; index < parts.length(); index += 1) {
                    JSONObject part = parts.getJSONObject(index);
                    completed.put(part.getInt("PartNumber"), part.getString("ETag"));
                }
            }
            return completed;
        }
    }

    private MultipartPartTarget requestMultipartPart(
        String apiPrefix,
        String token,
        int fileId,
        String uploadId,
        int partNumber
    ) throws IOException, JSONException {
        JSONObject payload = new JSONObject();
        payload.put("file_id", fileId);
        payload.put("upload_id", uploadId);
        payload.put("part_number", partNumber);
        Request request = new Request.Builder()
            .url(apiPrefix + "/files/multipart-part-url")
            .post(RequestBody.create(payload.toString(), MediaType.get("application/json")))
            .header("Authorization", "Bearer " + token)
            .header("Content-Type", "application/json")
            .build();
        try (Response response = execute(request)) {
            if (!response.isSuccessful()) throw new IOException("Get Snippet Address BackHTTP " + response.code());
            JSONObject body = responseObject(response);
            Map<String, String> headers = new TreeMap<>();
            JSONObject headerObject = body.optJSONObject("headers");
            if (headerObject != null) {
                java.util.Iterator<String> keys = headerObject.keys();
                while (keys.hasNext()) {
                    String key = keys.next();
                    headers.put(key, headerObject.getString(key));
                }
            }
            return new MultipartPartTarget(body.getString("upload_url"), headers);
        }
    }

    private String putMultipartPart(
        MultipartPartTarget target,
        File file,
        long offset,
        long length
    ) throws IOException {
        Request.Builder builder = new Request.Builder()
            .url(target.url)
            .put(new FileRangeRequestBody(file, offset, length, null));
        for (Map.Entry<String, String> header : target.headers.entrySet()) {
            builder.header(header.getKey(), header.getValue());
        }
        try (Response response = execute(builder.build())) {
            if (!response.isSuccessful()) throw new IOException("Upload Snippets BackHTTP " + response.code());
            String etag = response.header("ETag");
            if (etag == null || etag.isBlank()) throw new IOException("Object storage response missingETag");
            return etag;
        }
    }

    private void completeMultipart(
        String apiPrefix,
        String token,
        int fileId,
        String uploadId,
        Map<Integer, String> completed
    ) throws IOException, JSONException {
        JSONObject payload = new JSONObject();
        payload.put("file_id", fileId);
        payload.put("upload_id", uploadId);
        JSONArray parts = new JSONArray();
        for (Map.Entry<Integer, String> part : completed.entrySet()) {
            JSONObject value = new JSONObject();
            value.put("PartNumber", part.getKey());
            value.put("ETag", part.getValue());
            parts.put(value);
        }
        payload.put("parts", parts);
        Request request = new Request.Builder()
            .url(apiPrefix + "/files/multipart-complete")
            .post(RequestBody.create(payload.toString(), MediaType.get("application/json")))
            .header("Authorization", "Bearer " + token)
            .header("Content-Type", "application/json")
            .build();
        try (Response response = execute(request)) {
            if (!response.isSuccessful()) throw new IOException("Finish Snippet Upload ReturnHTTP " + response.code());
        }
    }

    private JSONObject responseObject(Response response) throws IOException, JSONException {
        if (response.body() == null) throw new IOException("Platform response is empty");
        JSONObject root = new JSONObject(response.body().string());
        JSONObject data = root.optJSONObject("data");
        return data == null ? root : data;
    }

    private Response execute(Request request) throws IOException {
        checkCancelledUnchecked();
        activeCall = httpClient.newCall(request);
        return activeCall.execute();
    }

    private void checkCancelled() throws UploadCancelledException {
        if (uploadCancelled.get() || Thread.currentThread().isInterrupted()) throw new UploadCancelledException();
    }

    private void checkCancelledUnchecked() throws IOException {
        if (uploadCancelled.get() || Thread.currentThread().isInterrupted()) throw new IOException("upload cancelled");
    }

    private void emitUploadProgress(long sent, long total) {
        JSObject event = new JSObject();
        event.put("sent", sent);
        event.put("total", total);
        event.put("percent", total == 0L ? 0.0 : sent * 100.0 / total);
        notifyListeners("uploadProgress", event);
    }

    private File checkedCaptureFile(String rawPath) throws IOException {
        File captureRoot = captureCacheDirectory().getCanonicalFile();
        File file = new File(rawPath).getCanonicalFile();
        String rootPath = captureRoot.getPath() + File.separator;
        if (!file.getPath().startsWith(rootPath)) throw new IOException("path is outside the capture cache");
        if (!file.isFile()) throw new IOException("capture file does not exist");
        return file;
    }

    private File captureCacheDirectory() throws IOException {
        File cacheRoot = getContext().getExternalCacheDir();
        if (cacheRoot == null) cacheRoot = getContext().getCacheDir();
        File captureRoot = new File(cacheRoot, "guided-captures");
        if (!captureRoot.exists() && !captureRoot.mkdirs()) throw new IOException("Cannot create video cache directory");
        return captureRoot;
    }

    private JSObject copySelectedFile(Uri uri, boolean imageArchive) throws IOException {
        ContentResolver resolver = getContext().getContentResolver();
        String displayName = imageArchive ? "photos.zip" : "selected.mp4";
        long lastModified = 0L;
        try (Cursor cursor = resolver.query(uri, null, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int nameIndex = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (nameIndex >= 0 && !cursor.isNull(nameIndex)) displayName = cursor.getString(nameIndex);
                int modifiedIndex = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_LAST_MODIFIED);
                if (modifiedIndex >= 0 && !cursor.isNull(modifiedIndex)) lastModified = cursor.getLong(modifiedIndex);
            }
        }
        displayName = safeFilename(displayName);
        if (!displayName.toLowerCase(Locale.ROOT).endsWith(imageArchive ? ".zip" : ".mp4")) {
            throw new IOException(imageArchive ? "ChooseZIPPicture Compressor Package" : "ChooseMP4Video");
        }
        File destination = new File(captureCacheDirectory(), "selected_" + System.currentTimeMillis() + "_" + displayName);
        boolean copied = false;
        try (InputStream input = resolver.openInputStream(uri); FileOutputStream output = new FileOutputStream(destination)) {
            if (input == null) throw new IOException("The file provider did not return video data");
            byte[] buffer = new byte[1024 * 1024];
            int count;
            while ((count = input.read(buffer)) >= 0) {
                if (count > 0) output.write(buffer, 0, count);
            }
            output.getFD().sync();
            copied = true;
        } finally {
            if (!copied && destination.exists()) destination.delete();
        }
        if (destination.length() <= 0L) {
            destination.delete();
            throw new IOException("The selected video is empty");
        }
        JSObject result = new JSObject();
        result.put("cancelled", false);
        result.put("path", destination.getAbsolutePath());
        result.put("filename", displayName);
        result.put("size", destination.length());
        result.put("lastModified", lastModified);
        result.put("contentType", imageArchive ? "application/zip" : "video/mp4");
        return result;
    }

    private static String safeFilename(String value) {
        String leaf = value == null ? "selected.mp4" : new File(value).getName();
        String cleaned = leaf.replaceAll("[^\\p{L}\\p{N}._ -]", "_").trim();
        return cleaned.isBlank() ? "selected.mp4" : cleaned;
    }

    private static String base64(String value) {
        return Base64.encodeToString(value.getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
    }

    private final class FileRangeRequestBody extends RequestBody {
        private final File file;
        private final long offset;
        private final long length;
        private final MediaType mediaType;

        FileRangeRequestBody(File file, long offset, long length, MediaType mediaType) {
            this.file = file;
            this.offset = offset;
            this.length = length;
            this.mediaType = mediaType;
        }

        @Override
        public MediaType contentType() {
            return mediaType;
        }

        @Override
        public long contentLength() {
            return length;
        }

        @Override
        public void writeTo(BufferedSink sink) throws IOException {
            byte[] buffer = new byte[256 * 1024];
            long remaining = length;
            long position = offset;
            long lastNotification = 0L;
            try (RandomAccessFile source = new RandomAccessFile(file, "r")) {
                source.seek(offset);
                while (remaining > 0L) {
                    if (uploadCancelled.get() || Thread.currentThread().isInterrupted()) {
                        throw new IOException("upload cancelled");
                    }
                    int count = source.read(buffer, 0, (int) Math.min(buffer.length, remaining));
                    if (count < 0) throw new IOException("capture file ended before the requested range");
                    sink.write(buffer, 0, count);
                    remaining -= count;
                    position += count;
                    long now = SystemClock.elapsedRealtime();
                    if (now - lastNotification >= 250L) {
                        emitUploadProgress(position, file.length());
                        lastNotification = now;
                    }
                }
            }
        }
    }

    private static final class MultipartPartTarget {
        final String url;
        final Map<String, String> headers;

        MultipartPartTarget(String url, Map<String, String> headers) {
            this.url = url;
            this.headers = headers;
        }
    }

    private static final class UploadCancelledException extends Exception {}
}
