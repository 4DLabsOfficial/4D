//! Keep training engines upstream; overlay Linux health and opt-in camera flags.
#[path = "../../../third_party/ooosplat/src-tauri/src/engines/brush.rs"]
pub mod brush;
pub mod colmap {
    include!(concat!(env!("OUT_DIR"), "/multicamera-colmap.rs"));
}
#[path = "../../../third_party/ooosplat/src-tauri/src/engines/colmap_ba.rs"]
pub mod colmap_ba;
#[path = "../../../third_party/ooosplat/src-tauri/src/engines/ffmpeg.rs"]
pub mod ffmpeg;
#[path = "../../../third_party/ooosplat/src-tauri/src/engines/ffprobe.rs"]
pub mod ffprobe;
pub mod health {
    include!(concat!(env!("OUT_DIR"), "/linux-health.rs"));
}
pub use health::{
    AccelerationReasonCode, AccelerationRequirements, ColmapAccelerationStatus, ColmapBackend,
    EngineKind, EnginePaths, EngineStatus, GpuDetectionState, GpuDeviceInfo,
};
