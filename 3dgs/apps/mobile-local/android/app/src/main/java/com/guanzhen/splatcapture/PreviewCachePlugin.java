package com.guanzhen.splatcapture;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

import okhttp3.Call;
import okhttp3.Callback;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.ResponseBody;

@CapacitorPlugin(name = "PreviewCache")
public class PreviewCachePlugin extends Plugin {
    private static final long MAX_PREVIEW_BYTES = 1024L * 1024L * 1024L;
    private static final long CACHE_MAX_AGE_MS = 7L * 24L * 60L * 60L * 1000L;
    private static final OkHttpClient HTTP = new OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .build();

    @PluginMethod
    public void prepare(PluginCall call) {
        String url = call.getString("url");
        String cacheKey = call.getString("cacheKey");
        if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) {
            call.reject("Invalid preview video address");
            return;
        }
        if (cacheKey == null || !cacheKey.matches("[0-9a-f]{32}")) {
            call.reject("Preview video identification invalid");
            return;
        }

        File cacheDir = new File(getContext().getCacheDir(), "preview-videos");
        if (!cacheDir.exists() && !cacheDir.mkdirs()) {
            call.reject("Unable to create preview video cache");
            return;
        }
        pruneCache(cacheDir);

        File destination = new File(cacheDir, cacheKey + ".mp4");
        if (destination.isFile() && destination.length() > 0) {
            resolvePath(call, destination);
            return;
        }
        File partial = new File(cacheDir, cacheKey + "." + System.nanoTime() + ".part");
        Request request = new Request.Builder().url(url).get().build();
        HTTP.newCall(request).enqueue(new Callback() {
            @Override
            public void onFailure(Call requestCall, IOException error) {
                partial.delete();
                call.reject("Preview video acquisition failed", error);
            }

            @Override
            public void onResponse(Call requestCall, Response response) {
                try (response; ResponseBody body = response.body()) {
                    if (!response.isSuccessful() || body == null) {
                        call.reject("Preview video acquisition failed (" + response.code() + ")");
                        return;
                    }
                    long expectedBytes = body.contentLength();
                    if (expectedBytes > MAX_PREVIEW_BYTES) {
                        call.reject("Preview Videos Over 1GB Limits");
                        return;
                    }
                    long written = copyToFile(body.byteStream(), partial);
                    if (written <= 0 || (expectedBytes >= 0 && written != expectedBytes)) {
                        call.reject("Preview video transfer incomplete");
                        return;
                    }
                    if (destination.exists() && !destination.delete()) {
                        call.reject("Could not update preview video cache");
                        return;
                    }
                    if (!partial.renameTo(destination)) {
                        call.reject("Cannot complete preview video cache");
                        return;
                    }
                    resolvePath(call, destination);
                } catch (IOException error) {
                    call.reject("Preview video cache failed", error);
                } finally {
                    partial.delete();
                }
            }
        });
    }

    private long copyToFile(InputStream input, File destination) throws IOException {
        long total = 0;
        byte[] buffer = new byte[64 * 1024];
        try (InputStream source = input; OutputStream target = new FileOutputStream(destination)) {
            int count;
            while ((count = source.read(buffer)) != -1) {
                total += count;
                if (total > MAX_PREVIEW_BYTES) {
                    throw new IOException("preview size limit exceeded");
                }
                target.write(buffer, 0, count);
            }
            target.flush();
        }
        return total;
    }

    private void resolvePath(PluginCall call, File destination) {
        JSObject result = new JSObject();
        result.put("path", "file://" + destination.getAbsolutePath());
        call.resolve(result);
    }

    private void pruneCache(File cacheDir) {
        File[] files = cacheDir.listFiles();
        if (files == null) return;
        long cutoff = System.currentTimeMillis() - CACHE_MAX_AGE_MS;
        for (File file : files) {
            if (file.lastModified() < cutoff) file.delete();
        }
    }
}
