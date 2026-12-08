//! Pin upstream algorithms; one explicit shared-input component-selection fix.
#![recursion_limit = "256"]

#[path = "../../../third_party/ooosplat-080/src-tauri/src/error.rs"]
pub mod error;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/failure.rs"]
pub mod failure;
pub mod pipeline { include!(concat!(env!("OUT_DIR"), "/pipeline.rs")); }
pub mod sparse_selection;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/planner/mod.rs"]
pub mod planner;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/presets/mod.rs"]
pub mod presets;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/process/mod.rs"]
pub mod process;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/project/mod.rs"]
pub mod project;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/reconstruction/mod.rs"]
pub mod reconstruction;
#[path = "../../../third_party/ooosplat-080/src-tauri/src/video/mod.rs"]
pub mod video;

pub mod engines { include!(concat!(env!("OUT_DIR"), "/engines.rs")); }
pub mod tasks { include!(concat!(env!("OUT_DIR"), "/tasks.rs")); }
pub mod diagnostics { include!(concat!(env!("OUT_DIR"), "/diagnostics.rs")); }
pub mod commands { include!(concat!(env!("OUT_DIR"), "/commands.rs")); }
pub mod mcp { include!(concat!(env!("OUT_DIR"), "/mcp.rs")); }

/// Read-only native verification of the same component picker as the pipeline.
pub fn inspect_sparse_model(root: &std::path::Path, count: u64)
    -> error::Result<(std::path::PathBuf, reconstruction::validator::ReconstructionReport)> {
    use reconstruction::validator::ReconstructionValidator;
    let mut candidates = vec![root.to_owned()];
    let mut children = std::fs::read_dir(root)?.map(|entry| entry.map(|e| e.path()))
        .collect::<std::io::Result<Vec<_>>>()?;
    children.sort();
    candidates.extend(children);
    let (best, rejected) = sparse_selection::select(
        candidates.into_iter().filter(|path| path.join("cameras.bin").is_file()),
        |path| ReconstructionValidator::validate_with_input_images(count, path),
        |report| report.registered_images);
    for (path, error) in rejected { eprintln!("[sparse-selection] rejected {}: {error}", path.display()); }
    best.ok_or_else(|| error::SplatError::Process("The sparse reconstruction has no usable registered images or 3D points".into()))
}

pub mod imports {
    /// New experiments accept RGB/video only, never an untrusted external model.
    pub(crate) fn revalidate_imported_colmap(
        _: &crate::project::ImportedColmapProvenance,
    ) -> crate::error::Result<(crate::reconstruction::colmap_model::ColmapCamera,
                              Vec<crate::reconstruction::colmap_model::RegisteredImage>)> {
        Err(crate::error::SplatError::Process(
            "External model imports are disabled in the isolated SfM experiment".into()))
    }
}
