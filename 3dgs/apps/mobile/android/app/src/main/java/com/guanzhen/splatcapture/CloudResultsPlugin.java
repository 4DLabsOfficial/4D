package com.guanzhen.splatcapture;

import android.content.Intent;
import android.graphics.Bitmap;
import android.media.MediaMetadataRetriever;
import android.net.Uri;
import android.os.Build;
import android.os.SystemClock;
import android.util.Base64;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Map;
import java.util.Set;
import com.getcapacitor.JSArray;
import java.util.Collections;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import okhttp3.Call;
import okhttp3.Callback;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.ResponseBody;

/** Stream signed cloud SOG downloads to the phone, never through A100 or JS base64. */
@CapacitorPlugin(name = "CloudResults")
public final class CloudResultsPlugin extends Plugin {
    private static final long MAX_MODEL_BYTES = 512L * 1024L * 1024L;
    private static final long CACHE_BYTES = 768L * 1024L * 1024L;
    private static final long CACHE_AGE_MS = 3L * 24L * 60L * 60L * 1000L;
    private static final OkHttpClient HTTP = new OkHttpClient.Builder()
        .followRedirects(false).followSslRedirects(false)
        .connectTimeout(30, TimeUnit.SECONDS).readTimeout(90, TimeUnit.SECONDS).build();
    private final Map<String, Call> downloads = new ConcurrentHashMap<>();
    private final Map<String, String> downloadKeys = new ConcurrentHashMap<>();
    private final Set<String> clearedPrefixes = ConcurrentHashMap.newKeySet();
    private final ExecutorService thumbnails = Executors.newFixedThreadPool(2);

    private boolean cleared(String key) {
        for (String prefix : clearedPrefixes) if (key.startsWith(prefix)) return true;
        return false;
    }

    @PluginMethod
    public void thumbnail(PluginCall call) {
        String url = call.getString("url", "");
        String key = call.getString("cacheKey", "");
        if (!validUrl(url) || !key.matches("[a-zA-Z0-9-]{1,128}") || cleared(key)) { call.reject("Cover parameter invalid or version deleted"); return; }
        thumbnails.execute(() -> {
            MediaMetadataRetriever retriever = new MediaMetadataRetriever();
            Bitmap frame = null;
            try {
                File directory = new File(getContext().getCacheDir(), "cloud-thumbnails");
                if (!directory.exists() && !directory.mkdirs()) throw new IOException("Cannot create thumbnail cache");
                prune(directory);
                File destination = new File(directory, key + ".jpg");
                byte[] jpeg;
                if (destination.isFile() && destination.length() > 0 && destination.length() <= 256 * 1024) {
                    try (FileInputStream input = new FileInputStream(destination); ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                        byte[] buffer = new byte[8192];
                        int count;
                        while ((count = input.read(buffer)) != -1) {
                            output.write(buffer, 0, count);
                            if (output.size() > 256 * 1024) throw new IOException("Thumbnail size limit");
                        }
                        jpeg = output.toByteArray();
                    }
                    destination.setLastModified(System.currentTimeMillis());
                } else {
                    // Android's video decoder handles phone HEVC, rotation and
                    // signed HTTP range reads without browser canvas CORS.
                    retriever.setDataSource(url, Collections.emptyMap());
                    frame = Build.VERSION.SDK_INT >= 27
                        ? retriever.getScaledFrameAtTime(100_000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 256, 256)
                        : retriever.getFrameAtTime(100_000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC);
                    if (frame == null) throw new IOException("No video frame");
                    if (Math.max(frame.getWidth(), frame.getHeight()) > 256) {
                        float ratio = 256f / Math.max(frame.getWidth(), frame.getHeight());
                        Bitmap small = Bitmap.createScaledBitmap(frame, Math.max(1, Math.round(frame.getWidth() * ratio)), Math.max(1, Math.round(frame.getHeight() * ratio)), true);
                        if (small != frame) frame.recycle();
                        frame = small;
                    }
                    try (ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                        if (!frame.compress(Bitmap.CompressFormat.JPEG, 80, output)) throw new IOException("Thumbnail encoding failed");
                        jpeg = output.toByteArray();
                    }
                    File partial = new File(directory, key + "." + System.nanoTime() + ".part");
                    try {
                        if (cleared(key)) throw new IOException("Version removed");
                        try (FileOutputStream output = new FileOutputStream(partial)) { output.write(jpeg); }
                        if (!partial.renameTo(destination)) throw new IOException("Thumbnail cache write failed");
                        if (cleared(key)) { destination.delete(); throw new IOException("Version removed"); }
                    } finally { partial.delete(); }
                }
                JSObject result = new JSObject();
                result.put("dataUrl", "data:image/jpeg;base64," + Base64.encodeToString(jpeg, Base64.NO_WRAP));
                call.resolve(result);
            } catch (Exception error) { call.reject("Video cover not available for now"); }
            finally {
                if (frame != null) frame.recycle();
                try { retriever.release(); } catch (Exception ignored) { }
            }
        });
    }

    @PluginMethod
    public void prepareModel(PluginCall call) {
        String url = call.getString("url", "");
        String key = call.getString("cacheKey", "");
        String requestId = call.getString("requestId", "");
        long expected = call.getLong("expectedBytes", 0L);
        if (!validUrl(url) || !key.matches("[a-zA-Z0-9-]{1,128}") || !requestId.matches("[a-zA-Z0-9-]{1,64}") || cleared(key)) {
            call.reject("Invalid model download parameter");
            return;
        }
        if (expected < 0 || expected > MAX_MODEL_BYTES) {
            call.reject("Cell phone model exceeded 512MB Cache limit, please download complete PLY View");
            return;
        }
        File directory = new File(getContext().getCacheDir(), "cloud-models");
        if (!directory.exists() && !directory.mkdirs()) { call.reject("Could not create model cache"); return; }
        prune(directory);
        File destination = new File(directory, key + ".sog");
        if (!call.getBoolean("refresh", false) && destination.isFile() && destination.length() > 0
            && (expected == 0 || destination.length() == expected)) {
            destination.setLastModified(System.currentTimeMillis());
            progress(requestId, destination.length(), destination.length());
            resolvePath(call, destination);
            return;
        }
        File partial = new File(directory, key + "." + requestId + ".part");
        Call download = HTTP.newCall(new Request.Builder().url(url).get().build());
        downloads.put(requestId, download);
        downloadKeys.put(requestId, key);
        download.enqueue(new Callback() {
            @Override public void onFailure(Call pending, IOException error) {
                downloads.remove(requestId);
                downloadKeys.remove(requestId);
                partial.delete();
                call.reject(pending.isCanceled() ? "Model download canceled" : "Model download failed, please try again");
            }

            @Override public void onResponse(Call pending, Response response) {
                try (response; ResponseBody body = response.body()) {
                    if (!response.isSuccessful() || body == null) throw new IOException("HTTP " + response.code());
                    long length = body.contentLength();
                    long total = expected > 0 ? expected : length;
                    if (length > MAX_MODEL_BYTES || (expected > 0 && length >= 0 && expected != length)) {
                        throw new IOException("The length of the model is not consistent with the Platform records");
                    }
                    long written = 0;
                    long notified = 0;
                    byte[] buffer = new byte[64 * 1024];
                    try (InputStream input = body.byteStream(); FileOutputStream output = new FileOutputStream(partial)) {
                        int count;
                        while ((count = input.read(buffer)) != -1) {
                            if (pending.isCanceled()) throw new IOException("Download canceled");
                            written += count;
                            if (written > MAX_MODEL_BYTES) throw new IOException("Model exceeded cache limit");
                            output.write(buffer, 0, count);
                            long now = SystemClock.elapsedRealtime();
                            if (now - notified >= 150) { progress(requestId, written, total); notified = now; }
                        }
                        output.flush();
                    }
                    if (pending.isCanceled() || cleared(key) || written <= 0 || (total > 0 && written != total)) {
                        throw new IOException("Model transfer incomplete.");
                    }
                    if (!partial.renameTo(destination)) throw new IOException("Model Cache Writing Failed");
                    if (cleared(key)) { destination.delete(); throw new IOException("Version removed"); }
                    progress(requestId, written, written);
                    resolvePath(call, destination);
                } catch (IOException error) {
                    // Never include signed URLs or response bodies in errors.
                    call.reject("Model download aborted, please try again");
                } finally {
                    downloads.remove(requestId);
                    downloadKeys.remove(requestId);
                    partial.delete();
                }
            }
        });
    }

    @PluginMethod
    public void cancelModel(PluginCall call) {
        Call download = downloads.get(call.getString("requestId", ""));
        if (download != null) download.cancel();
        call.resolve();
    }

    @PluginMethod
    public void clearFiles(PluginCall call) {
        JSArray ids = call.getArray("fileIds");
        Set<String> prefixes = ConcurrentHashMap.newKeySet();
        try {
            if (ids == null || ids.length() > 2000) throw new IllegalArgumentException();
            for (int i = 0; i < ids.length(); i++) {
                Object value = ids.get(i);
                if (!(value instanceof Number)) throw new IllegalArgumentException();
                double number = ((Number) value).doubleValue();
                if (!Double.isFinite(number) || number <= 0 || number > 9007199254740991d || number != Math.floor(number)) throw new IllegalArgumentException();
                prefixes.add("file-" + ((Number) value).longValue() + "-");
            }
        } catch (Exception error) { call.reject("Clear file number is invalid"); return; }
        clearedPrefixes.addAll(prefixes);
        for (Map.Entry<String, String> entry : downloadKeys.entrySet()) if (cleared(entry.getValue())) {
            Call active = downloads.get(entry.getKey()); if (active != null) active.cancel();
        }
        for (String name : new String[] { "cloud-models", "cloud-thumbnails" }) {
            File[] files = new File(getContext().getCacheDir(), name).listFiles();
            if (files == null) continue;
            for (File file : files) for (String prefix : prefixes) if (file.isFile() && file.getName().startsWith(prefix)) {
                if (!file.delete() && file.exists()) { call.reject("This version of the machine cache cleanup failed"); return; }
                break;
            }
        }
        call.resolve();
    }

    @PluginMethod
    public void openDownload(PluginCall call) {
        String url = call.getString("url", "");
        if (!validUrl(url)) { call.reject("Invalid file download address"); return; }
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
            getActivity().startActivity(intent);
            call.resolve();
        } catch (Exception error) { call.reject("Please install or enable a system browser to download files"); }
    }

    private static boolean validUrl(String value) {
        try {
            Uri uri = Uri.parse(value);
            return ("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()))
                && uri.getHost() != null && !uri.getHost().isEmpty() && uri.getUserInfo() == null;
        } catch (Exception error) { return false; }
    }

    private void progress(String id, long written, long total) {
        JSObject event = new JSObject();
        event.put("requestId", id);
        event.put("loadedBytes", written);
        event.put("totalBytes", Math.max(0, total));
        event.put("percent", total > 0 ? Math.min(100.0, 100.0 * written / total) : 0);
        notifyListeners("modelDownloadProgress", event);
    }

    private void resolvePath(PluginCall call, File destination) {
        JSObject result = new JSObject();
        result.put("path", "file://" + destination.getAbsolutePath());
        call.resolve(result);
    }

    private static void prune(File directory) {
        File[] files = directory.listFiles();
        if (files == null) return;
        Arrays.sort(files, Comparator.comparingLong(File::lastModified).reversed());
        long retained = 0;
        long cutoff = System.currentTimeMillis() - CACHE_AGE_MS;
        for (File file : files) {
            // Do not delete another active download's temporary file.
            if (file.getName().endsWith(".part")) { if (file.lastModified() < cutoff) file.delete(); continue; }
            retained += file.length();
            if (file.lastModified() < cutoff || retained > CACHE_BYTES) file.delete();
        }
    }

    @Override protected void handleOnDestroy() {
        thumbnails.shutdownNow();
        for (Call download : downloads.values()) download.cancel();
        downloads.clear();
    }
}
