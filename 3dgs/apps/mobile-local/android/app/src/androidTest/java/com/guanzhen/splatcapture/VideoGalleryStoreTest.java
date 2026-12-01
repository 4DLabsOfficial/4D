package com.guanzhen.splatcapture;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertNotNull;

import android.content.Context;
import android.net.Uri;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import org.junit.Test;
import org.junit.runner.RunWith;

@RunWith(AndroidJUnit4.class)
public final class VideoGalleryStoreTest {
    @Test
    public void publishCopiesEveryByteToMediaStore() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        byte[] expected = new byte[] {0, 0, 0, 20, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm'};
        File source = new File(context.getCacheDir(), "gallery-test-" + System.nanoTime() + ".mp4");
        try (FileOutputStream output = new FileOutputStream(source)) {
            output.write(expected);
            output.getFD().sync();
        }

        Uri published = null;
        try {
            published = VideoGalleryStore.publish(context, source);
            assertNotNull(published);
            try (InputStream input = context.getContentResolver().openInputStream(published)) {
                assertNotNull(input);
                assertArrayEquals(expected, input.readAllBytes());
            }
        } finally {
            if (published != null) context.getContentResolver().delete(published, null, null);
            source.delete();
        }
    }
}
