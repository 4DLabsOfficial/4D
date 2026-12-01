//! Algorithm modules are the pinned upstream files, not a reimplementation.
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/engines/mod.rs"]
pub mod engines;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/error.rs"]
pub mod error;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/failure.rs"]
pub mod failure;
pub mod pipeline { include!(concat!(env!("OUT_DIR"), "/pipeline.rs")); }
pub mod selected_frames;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/planner/mod.rs"]
pub mod planner;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/presets/mod.rs"]
pub mod presets;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/process/mod.rs"]
pub mod process;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/project/mod.rs"]
pub mod project;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/reconstruction/mod.rs"]
pub mod reconstruction;
#[path = "../../../third_party/ooosplat-recapture/src-tauri/src/video/mod.rs"]
pub mod video;

pub mod tasks { include!(concat!(env!("OUT_DIR"), "/tasks.rs")); }
pub mod mcp { include!(concat!(env!("OUT_DIR"), "/mcp.rs")); }

pub mod commands {
    // The core accepts optional cached metadata. The driver never opens a UI.
    #[derive(Clone, serde::Deserialize)]
    #[serde(rename_all = "camelCase")]
    pub struct VideoAnalysis {
        pub(crate) video: crate::video::VideoInfo,
        pub(crate) projection_detection: crate::video::panorama::ProjectionDetection,
    }
}

pub mod imports {
    /// This API's first version accepts our generated projects, not external PLY
    /// imports without a trusted raw-image/pose provenance. Fail explicitly.
    pub(crate) fn revalidate_imported_colmap(
        _colmap: &crate::project::ImportedColmapProvenance,
    ) -> crate::error::Result<(crate::reconstruction::colmap_model::ColmapCamera,
                             Vec<crate::reconstruction::colmap_model::RegisteredImage>)> {
        Err(crate::error::SplatError::Process(
            "External imported projects are not enabled in the recapture API".into()))
    }
}
