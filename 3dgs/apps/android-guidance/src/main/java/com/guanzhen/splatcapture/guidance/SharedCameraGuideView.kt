package com.guanzhen.splatcapture.guidance

import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import com.google.ar.core.Config
import com.google.ar.core.Frame
import com.google.ar.core.Session
import io.github.sceneview.ar.ARScene
import io.github.sceneview.ar.rememberARCameraNode
import io.github.sceneview.ar.rememberARCameraStream
import io.github.sceneview.rememberEngine
import io.github.sceneview.rememberMaterialLoader

/** ARCore camera preview with a separate Camera2 recording surface. */
@Composable
internal fun SharedCameraGuideView(
    modifier: Modifier,
    video: SharedCameraVideo,
    onFailure: (Exception) -> Unit,
    onFrame: (Session, Frame) -> Unit,
    content: @Composable BoxScope.() -> Unit,
) {
    val engine = rememberEngine()
    val materialLoader = rememberMaterialLoader(engine)
    val cameraStream = rememberARCameraStream(materialLoader)
    val cameraNode = rememberARCameraNode(engine)
    Box(modifier.fillMaxSize()) {
        ARScene(
            modifier = Modifier.fillMaxSize(),
            engine = engine,
            materialLoader = materialLoader,
            cameraStream = cameraStream,
            cameraNode = cameraNode,
            planeRenderer = false,
            lifecycle = video.lifecycle,
            sessionFeatures = setOf(Session.Feature.SHARED_CAMERA),
            sessionConfiguration = { _, config ->
                // AI preview gets its depth exclusively from the packaged RGB model.
                config.depthMode = Config.DepthMode.DISABLED
                config.instantPlacementMode = Config.InstantPlacementMode.LOCAL_Y_UP
                config.lightEstimationMode = Config.LightEstimationMode.ENVIRONMENTAL_HDR
            },
            onSessionCreated = video::attach,
            onSessionUpdated = onFrame,
            onSessionFailed = onFailure,
        )
        content()
    }
}
