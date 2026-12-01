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
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.ArrayList;
import java.util.List;
import java.util.HashSet;
import java.util.Set;
import java.util.Locale;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import okhttp3.Call;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okio.BufferedSink;

/** Capacitor bridge for bundled guided recording and resumable native-file upload. */
@CapacitorPlugin(name = "GuidedCapture")
public final class GuidedCapturePlugin extends Plugin {
    private static final String TUS_VERSION = "1.0.0";
    private static final int CHUNK_BYTES = 4 * 1024 * 1024;
    private final ExecutorService uploadExecutor = Executors.newSingleThreadExecutor();
    private final AtomicBoolean uploadCancelled = new AtomicBoolean(false);
    private final OkHttpClient httpClient = new OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .build();
    private volatile Call activeCall;

    @PluginMethod
    public void startCapture(PluginCall call) {
        Intent intent = new Intent(getContext(), com.guanzhen.splatcapture.guidance.ClearGuideActivity.class);
        startActivityForResult(call, intent, "captureFinished");
    }

    @PluginMethod
    public void selectVideo(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("video/*");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        startActivityForResult(call, intent, "videoSelected");
    }

    @PluginMethod
    public void selectImages(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("image/*");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"image/jpeg", "image/png", "image/webp"});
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
            try {
                JSObject result = copySelectedVideo(uri);
                result.put("contentType", "application/zip");
                String filename = result.getString("filename", "photos.zip");
                if (!filename.toLowerCase(Locale.ROOT).endsWith(".zip")) filename += ".zip";
                result.put("filename", filename);
                call.resolve(result);
            } catch (Exception exception) {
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
        if (images.size() < 2 || images.size() > 10000) {
            call.reject("Choose2–10000The same picture.", "INVALID_IMAGE_COUNT");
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
                // Streaming, level zero: no image re-encoding and no large JS heap/blob.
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
                            if (total > 4_000_000_000L) throw new IOException("The total size of the picture is greater than4GBPlease split the scene.");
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
                call.resolve(copySelectedVideo(uri));
            } catch (Exception exception) {
                call.reject("Can not get message: %s %s: " + exception.getMessage(), "VIDEO_SELECTION_FAILED", exception);
            }
        });
    }

    @ActivityCallback
    private void captureFinished(PluginCall call, ActivityResult activityResult) {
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
            call.reject("Video cache not available", "INVALID_CAPTURE_FILE", exception);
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
            call.reject("Cannot clear video cache", "INVALID_CAPTURE_FILE", exception);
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
            IOException lastError = null;
            boolean sent = false;
            for (int attempt = 0; attempt < 6 && !sent; attempt += 1) {
                checkCancelled();
                try {
                    // A failed request may still have committed bytes remotely.
                    // Recompute the final range after every HEAD refresh so a
                    // retry can never exceed the declared Upload-Length.
                    long length = Math.min(CHUNK_BYTES, file.length() - offset);
                    long nextOffset = patchChunk(uploadUrl, token, file, offset, length);
                    if (nextOffset <= offset) throw new IOException("Server does not advance upload breakpoint");
                    if (nextOffset > file.length()) throw new IOException("Server breakpoints exceed local file size");
                    offset = nextOffset;
                    sent = true;
                    emitUploadProgress(offset, file.length());
                } catch (IOException exception) {
                    lastError = exception;
                    if (uploadCancelled.get()) throw new UploadCancelledException();
                    if (attempt == 5) break;
                    Thread.sleep(Math.min(30_000L, 1_000L << attempt));
                    long serverOffset = queryOffset(uploadUrl, token);
                    if (serverOffset > file.length()) throw new IOException("Server breakpoints exceed local file size");
                    if (serverOffset >= 0L) {
                        offset = serverOffset;
                        emitUploadProgress(offset, file.length());
                        if (offset == file.length()) sent = true;
                    }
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
        RequestBody body = new FileRangeRequestBody(file, offset, length);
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
        if (!captureRoot.exists() && !captureRoot.mkdirs()) {
            throw new IOException("Cannot create video cache directory");
        }
        return captureRoot;
    }

    private JSObject copySelectedVideo(Uri uri) throws IOException {
        ContentResolver resolver = getContext().getContentResolver();
        String displayName = "selected.mp4";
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
        File destination = new File(
            captureCacheDirectory(),
            "selected_" + System.currentTimeMillis() + "_" + displayName
        );
        boolean copied = false;
        try (
            InputStream input = resolver.openInputStream(uri);
            FileOutputStream output = new FileOutputStream(destination)
        ) {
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
        String contentType = resolver.getType(uri);
        JSObject result = new JSObject();
        result.put("cancelled", false);
        result.put("path", destination.getAbsolutePath());
        result.put("filename", displayName);
        result.put("size", destination.length());
        result.put("lastModified", lastModified);
        result.put("contentType", contentType == null || contentType.isBlank() ? "video/mp4" : contentType);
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

        FileRangeRequestBody(File file, long offset, long length) {
            this.file = file;
            this.offset = offset;
            this.length = length;
        }

        @Override
        public MediaType contentType() {
            return MediaType.get("application/offset+octet-stream");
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

    private static final class UploadCancelledException extends Exception {}
}
