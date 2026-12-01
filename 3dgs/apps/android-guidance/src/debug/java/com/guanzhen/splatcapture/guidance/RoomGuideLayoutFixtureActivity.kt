package com.guanzhen.splatcapture.guidance

import android.content.pm.ActivityInfo
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

/** Debug-only layout fixture. No camera, credentials, fake scanned geometry, or network access.
 * Not declared by production manifests and entirely absent from release library builds.
 */
class RoomGuideLayoutFixtureActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestedOrientation = if (intent.getBooleanExtra("reverse_landscape", false))
            ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE else ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, window.decorView).hide(WindowInsetsCompat.Type.systemBars())
        val tracker = RoomGuideTracker().apply {
            begin()
            repeat(intent.getIntExtra("stage", 0).coerceIn(0, 4)) { advance() }
        }
        setContent {
            var quality by remember { mutableStateOf(CameraVideoPolicy.Quality.FHD) }
            MaterialTheme {
                Box(Modifier.fillMaxSize().background(Color(0xFF494F51))) {
                    RoomGuideHud(tracker = tracker, recording = intent.getBooleanExtra("recording", true),
                        hasVideo = false, enabled = true, navigationEnabled = true, canFinish = true,
                        elapsedMs = 31_000, resolution = quality.label,
                        qualities = CameraVideoPolicy.Quality.entries, selectedQuality = quality,
                        cloud = RoomPreviewCloud.EMPTY, status = null,
                        onQuality = { quality = it }, onStart = {}, onEnd = {}, onBack = { finish() },
                        onRestart = { tracker.begin() })
                }
            }
        }
    }
}
