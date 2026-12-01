package com.guanzhen.splatcapture;

import android.content.ContentValues;
import android.content.Context;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.ParcelFileDescriptor;
import android.provider.MediaStore;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;

/** Publishes the original CameraX recording to the user's system video library. */
final class VideoGalleryStore {
    private static final String ALBUM_DIRECTORY = "SplatCapture";

    private VideoGalleryStore() {}

    static Uri publish(Context context, File source) throws IOException {
        if (!source.isFile() || source.length() <= 0L) throw new IOException("Original video file not available");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) return publishScoped(context, source);
        return publishLegacy(context, source);
    }

    private static Uri publishScoped(Context context, File source) throws IOException {
        ContentValues values = new ContentValues();
        values.put(MediaStore.Video.Media.DISPLAY_NAME, source.getName());
        values.put(MediaStore.Video.Media.MIME_TYPE, "video/mp4");
        values.put(
            MediaStore.Video.Media.RELATIVE_PATH,
            Environment.DIRECTORY_MOVIES + File.separator + ALBUM_DIRECTORY
        );
        values.put(MediaStore.Video.Media.IS_PENDING, 1);
        Uri target = context.getContentResolver().insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values);
        if (target == null) throw new IOException("No video entry created in the system album");
        boolean published = false;
        try {
            try (FileInputStream input = new FileInputStream(source)) {
                ParcelFileDescriptor fd = context.getContentResolver().openFileDescriptor(target, "w");
                if (fd == null) throw new IOException("System Album did not open video file");
                try (FileOutputStream output = new ParcelFileDescriptor.AutoCloseOutputStream(fd)) {
                    copyStream(input, output);
                    // Commit the bytes before exposing the MediaStore entry.
                    output.getFD().sync();
                }
            }
            ContentValues ready = new ContentValues();
            ready.put(MediaStore.Video.Media.IS_PENDING, 0);
            if (context.getContentResolver().update(target, ready, null, null) != 1) {
                throw new IOException("No video entries published in the system album");
            }
            published = true;
            return target;
        } finally {
            if (!published) context.getContentResolver().delete(target, null, null);
        }
    }

    @SuppressWarnings("deprecation")
    private static Uri publishLegacy(Context context, File source) throws IOException {
        File directory = new File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES),
            ALBUM_DIRECTORY
        );
        if (!directory.exists() && !directory.mkdirs()) throw new IOException("Cannot create album directory");
        File target = new File(directory, source.getName());
        if (target.exists()) {
            target = new File(directory, System.currentTimeMillis() + "_" + source.getName());
        }
        try (FileInputStream input = new FileInputStream(source); FileOutputStream output = new FileOutputStream(target)) {
            copyStream(input, output);
            output.getFD().sync();
        }
        MediaScannerConnection.scanFile(
            context,
            new String[] {target.getAbsolutePath()},
            new String[] {"video/mp4"},
            null
        );
        return Uri.fromFile(target);
    }

    private static void copyStream(FileInputStream input, OutputStream output) throws IOException {
        byte[] buffer = new byte[1024 * 1024];
        int count;
        while ((count = input.read(buffer)) >= 0) {
            if (count > 0) output.write(buffer, 0, count);
        }
        output.flush();
    }
}
