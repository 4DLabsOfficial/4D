//! Compile pinned algorithm modules without the desktop Tauri UI.
//! Linux health, input geometry and opt-in video clarity are build-time overlays.
//! Quality budgets, reconstruction and Brush training remain upstream.
#[path = "engines.rs"]
pub mod engines;
#[path = "../../../third_party/ooosplat/src-tauri/src/error.rs"]
pub mod error;
pub mod pipeline {
    include!(concat!(env!("OUT_DIR"), "/video-quality-pipeline.rs"));
}
pub mod video_quality;
pub mod server_two_level;
// Data/path-validation helpers only. No desktop TaskService, telemetry, or
// unauthenticated MCP server is started; the existing App queue/API owns jobs.
pub mod tasks {
    include!(concat!(env!("OUT_DIR"), "/headless-task-helpers.rs"));
}
pub mod mcp {
    include!(concat!(env!("OUT_DIR"), "/headless-mcp-settings.rs"));
}
#[path = "../../../third_party/ooosplat/src-tauri/src/planner/mod.rs"]
pub mod planner;
#[path = "../../../third_party/ooosplat/src-tauri/src/presets/mod.rs"]
pub mod presets;
#[path = "../../../third_party/ooosplat/src-tauri/src/process/mod.rs"]
pub mod process;
#[path = "../../../third_party/ooosplat/src-tauri/src/project/mod.rs"]
pub mod project;
#[path = "../../../third_party/ooosplat/src-tauri/src/reconstruction/mod.rs"]
pub mod reconstruction;
pub mod video {
    include!(concat!(env!("OUT_DIR"), "/multicamera-video.rs"));
}
