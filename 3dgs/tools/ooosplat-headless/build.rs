//! Patch Linux health at build time, not the pinned algorithm checkout.
//!
//! Preserve 0.6's Linux CUDA/build checks, but query ONLY the task's owned card.
use std::{env, fs, path::PathBuf};

fn replace_once(source: &mut String, original: &str, replacement: &str) {
    assert_eq!(source.matches(original).count(), 1, "upstream overlay anchor changed: {original}");
    *source = source.replacen(original, replacement, 1);
}

fn main() {
    let source_path = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat/src-tauri/src/engines/health.rs");
    println!("cargo:rerun-if-changed={}", source_path.display());
    println!("cargo:rerun-if-changed=build.rs");
    let mut source = fs::read_to_string(source_path).unwrap();
    replace_once(
        &mut source,
        "Ok(requirements) => requirements,\n        Err(error) => {",
        "Ok(requirements) => requirements,\n\
         Err(_) if cfg!(target_os = \"linux\") => default_requirements(),\n\
         Err(error) => {",
    );
    replace_once(
        &mut source,
        "args: vec![\n            OsString::from(\"--query-gpu=index,name,driver_version,compute_cap,memory.total\"),\n            OsString::from(\"--format=csv,noheader,nounits\"),\n        ],",
        "args: server_nvidia_smi_arguments()?,",
    );
    source.push_str(LINUX_HELPERS);
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("linux-health.rs");
    fs::write(output, source).unwrap();
    generate_multicamera_overlays();
    generate_video_quality_overlay();
    generate_headless_data_helpers();
}

fn generate_headless_data_helpers() {
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat/src-tauri/src");
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let path = root.join("tasks/mod.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let tasks = fs::read_to_string(path).unwrap();
    let error_start = tasks.find("#[derive(Debug, Clone, Serialize)]\npub struct ServiceError").unwrap();
    let error_end = tasks[error_start..].find("#[derive(Default, Serialize, Deserialize)]\nstruct Registry").unwrap() + error_start;
    let authorize_start = tasks.find("pub fn authorize_input(").unwrap();
    let authorize_end = tasks[authorize_start..].find("fn actual_snapshot(").unwrap() + authorize_start;
    let snapshot_start = tasks.find("pub(crate) fn checkpoint_snapshot(").unwrap();
    let helpers = format!("use std::path::{{Path, PathBuf}};\nuse serde::Serialize;\nuse serde_json::Value;\nuse uuid::Uuid;\n{}\n{}\n{}",
        &tasks[error_start..error_end], &tasks[authorize_start..authorize_end], &tasks[snapshot_start..]);
    fs::write(output.join("headless-task-helpers.rs"), helpers).unwrap();
    let path = root.join("mcp/mod.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let mcp = fs::read_to_string(path).unwrap();
    let start = mcp.find("#[derive(Debug, Clone, Serialize, Deserialize)]\n#[serde(rename_all = \"camelCase\", default)]\npub struct McpSettings").unwrap();
    let end = mcp[start..].find("#[derive(Clone, Serialize)]").unwrap() + start;
    fs::write(output.join("headless-mcp-settings.rs"), format!(
        "use std::path::PathBuf;\nuse serde::{{Serialize, Deserialize}};\n{}", &mcp[start..end])).unwrap();
}

fn generate_video_quality_overlay() {
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat/src-tauri/src").canonicalize().unwrap();
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let runner_path = root.join("pipeline/runner.rs");
    println!("cargo:rerun-if-changed={}", runner_path.display());
    let mut runner = fs::read_to_string(runner_path).unwrap();
    let upstream_plan = "        let plan = if planner_enabled {\n            QualityV2FrameSelection.create_plan(&video, &quality.preset())\n        } else {\n            UniformRatioFrameSelection.create_plan(&video, &quality.preset())\n        };";
    let dynamic_plan = upstream_plan.replacen("let plan", "let mut plan", 1);
    let anchor = if runner.contains(&dynamic_plan) { &dynamic_plan } else { upstream_plan };
    let replacement = format!("{}\n\
         crate::video_quality::refine(&mut plan, &video, input, output,\n\
         &self.engines.ffmpeg, &self.engines.ffprobe, &self.process_manager).await?;",
         anchor.replacen("let plan", "let mut plan", 1));
    replace_once(&mut runner, anchor, &replacement);
    fs::write(output.join("video-quality-runner.rs"), runner).unwrap();
    let pipeline_path = root.join("pipeline/mod.rs");
    println!("cargo:rerun-if-changed={}", pipeline_path.display());
    let mut pipeline = fs::read_to_string(pipeline_path).unwrap();
    for name in ["effectiveness", "estimate", "event", "progress", "runtime", "state"] {
        replace_once(&mut pipeline, &format!("pub mod {name};"),
            &format!("#[path = {:?}] pub mod {name};", root.join(format!("pipeline/{name}.rs"))));
    }
    replace_once(&mut pipeline, "pub mod runner;",
        "pub mod runner { include!(concat!(env!(\"OUT_DIR\"), \"/video-quality-runner.rs\")); }");
    fs::write(output.join("video-quality-pipeline.rs"), pipeline).unwrap();
}

fn generate_multicamera_overlays() {
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat/src-tauri/src")
        .canonicalize().unwrap();
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let sequence_path = root.join("video/image_sequence.rs");
    println!("cargo:rerun-if-changed={}", sequence_path.display());
    let mut sequence = fs::read_to_string(sequence_path).unwrap();
    replace_once(&mut sequence, "if expected != current {",
        "if expected != current && !multicamera_enabled() {");
    replace_once(&mut sequence, "has_alpha |= has_alpha_channel;",
        "if multicamera_enabled() && dimensions.is_some_and(|old| old.0.max(old.1) < current.0.max(current.1)) {\n\
         dimensions = Some(current);\n}\n\
         has_alpha |= has_alpha_channel;");
    sequence.push_str(MULTICAMERA_SEQUENCE_HELPERS);
    fs::write(output.join("multicamera-image-sequence.rs"), sequence).unwrap();
    let video_path = root.join("video/mod.rs");
    println!("cargo:rerun-if-changed={}", video_path.display());
    let mut video = fs::read_to_string(video_path).unwrap();
    for name in ["extract", "frame_plan", "probe"] {
        replace_once(&mut video, &format!("pub mod {name};"),
            &format!("#[path = {:?}] pub mod {name};", root.join(format!("video/{name}.rs"))));
    }
    replace_once(&mut video, "pub mod image_sequence;",
        "pub mod image_sequence { include!(concat!(env!(\"OUT_DIR\"), \"/multicamera-image-sequence.rs\")); }");
    fs::write(output.join("multicamera-video.rs"), video).unwrap();
    let colmap_path = root.join("engines/colmap.rs");
    println!("cargo:rerun-if-changed={}", colmap_path.display());
    let mut colmap = fs::read_to_string(colmap_path).unwrap();
    // 0.6 shares the limit helper with reshoot extraction; only initial
    // extraction should change single-camera flags. Reshoots reuse camera_id.
    let feature_end = colmap.find("fn append_feature_extraction_limits(").unwrap();
    let mut initial_feature = colmap[..feature_end].to_owned();
    replace_once(&mut initial_feature,
        "        \"--ImageReader.single_camera\".into(),\n        \"1\".into(),\n", "");
    replace_once(&mut initial_feature,
        "    append_feature_extraction_limits(&mut args, use_gpu_option, max_image_size, max_features);",
        "    args.extend(multicamera_camera_flags(std::env::var(\"OOOSPLAT_MULTICAMERA_PROFILE\").as_deref() == Ok(\"per-image-v1\")));\n\
         append_feature_extraction_limits(&mut args, use_gpu_option, max_image_size, max_features);");
    colmap = initial_feature + &colmap[feature_end..];
    replace_once(&mut colmap,
        "    let selection = super::colmap_ba::select_for_mapper(\n        executable,\n        database,\n        gpu_index,\n        automatic_optimization,\n    )\n    .await;",
        "    let selection = if crate::server_two_level::owns_ba(database, &args) {\n\
         super::colmap_ba::BaSelection { gpu_index: None, detail:\n\
         \"BA selection/retry delegated to server two-level adapter (same upstream selector)\".into() }\n\
         } else { super::colmap_ba::select_for_mapper(executable, database, gpu_index, automatic_optimization).await };"
    );
    replace_once(&mut colmap, "include_str!(\"../../../engines/colmap-build.json\")",
        &format!("include_str!({:?})", root.join("../../engines/colmap-build.json").canonicalize().unwrap()));
    colmap.push_str(MULTICAMERA_COLMAP_HELPERS);
    fs::write(output.join("multicamera-colmap.rs"), colmap).unwrap();
}

const MULTICAMERA_SEQUENCE_HELPERS: &str = r#"

fn multicamera_enabled() -> bool {
    std::env::var("OOOSPLAT_MULTICAMERA_PROFILE").as_deref() == Ok("per-image-v1")
}

#[cfg(test)]
mod multicamera_sequence_tests {
    use super::*;
    #[test]
    fn retained_photos_keep_their_actual_dimensions_and_bytes() {
        let root = tempfile::tempdir().unwrap();
        let one = root.path().join("01.png");
        let two = root.path().join("02.png");
        image::RgbImage::new(31, 20).save(&one).unwrap();
        image::RgbImage::new(20, 41).save(&two).unwrap();
        let scan = ImageSequenceScan {
            info: ImageSequenceInfo { image_count: 2, width: 20, height: 41,
                has_alpha: false, requires_large_sequence_confirmation: false },
            images: vec![ScannedImage { path: one.clone(), has_alpha_channel: false },
                         ScannedImage { path: two.clone(), has_alpha_channel: false }],
        };
        let frames = root.path().join("frames");
        let result = prepare_scanned_image_sequence(scan, &frames,
            &root.path().join("colmap_frames"), &root.path().join("masks"),
            ImageSequenceNaming::Primary, None, None).unwrap();
        assert_eq!(result.image_count, 2);
        for (name, source) in [("frame_000001.png", one), ("frame_000002.png", two)] {
            assert_eq!(std::fs::read(frames.join(name)).unwrap(), std::fs::read(source).unwrap());
        }
    }
}
"#;

const MULTICAMERA_COLMAP_HELPERS: &str = r#"

fn multicamera_camera_flags(enabled: bool) -> Vec<OsString> {
    if enabled {
        vec!["--ImageReader.single_camera".into(), "0".into(),
             "--ImageReader.single_camera_per_image".into(), "1".into()]
    } else {
        vec!["--ImageReader.single_camera".into(), "1".into()]
    }
}

#[cfg(test)]
mod multicamera_colmap_tests {
    use super::*;
    #[test]
    fn experiment_does_not_share_unverified_intrinsics() {
        let flags = multicamera_camera_flags(true);
        assert_eq!(flags, vec![OsString::from("--ImageReader.single_camera"), "0".into(),
            "--ImageReader.single_camera_per_image".into(), "1".into()]);
        assert_eq!(multicamera_camera_flags(false),
            vec![OsString::from("--ImageReader.single_camera"), "1".into()]);
    }
}
"#;

const LINUX_HELPERS: &str = r#"

fn linux_help_has_cuda(help: &str) -> bool {
    help.lines().any(|line| {
        let line = line.to_ascii_lowercase();
        line.contains("colmap ") && line.contains(" with cuda)")
    })
}

fn leased_gpu_arguments(gpu: &str, visible: &str) -> std::result::Result<Vec<OsString>, ProbeError> {
    // The App scheduler leases a single physical card; never inspect 6/7 or
    // mistake another user's free/bigger GPU for this task's memory budget.
    let index = gpu.parse::<u32>().map_err(|_| ProbeError::InvalidOutput)?;
    if index >= 6 || gpu != visible {
        return Err(ProbeError::InvalidOutput);
    }
    Ok(vec![
        OsString::from(format!("--id={index}")),
        OsString::from("--query-gpu=index,name,driver_version,compute_cap,memory.total"),
        OsString::from("--format=csv,noheader,nounits"),
    ])
}

fn server_nvidia_smi_arguments() -> std::result::Result<Vec<OsString>, ProbeError> {
    if cfg!(target_os = "linux") {
        let gpu = std::env::var("GPU").map_err(|_| ProbeError::InvalidOutput)?;
        let visible = std::env::var("CUDA_VISIBLE_DEVICES")
            .map_err(|_| ProbeError::InvalidOutput)?;
        return leased_gpu_arguments(&gpu, &visible);
    }
    Ok(vec![
        OsString::from("--query-gpu=index,name,driver_version,compute_cap,memory.total"),
        OsString::from("--format=csv,noheader,nounits"),
    ])
}

#[cfg(test)]
mod linux_server_tests {
    use super::*;

    #[test]
    fn native_cuda_build_banner_is_positive_evidence() {
        assert!(linux_help_has_cuda("COLMAP 4.2.0 (Commit be5e291 on 2026-08-31 with CUDA)"));
        assert!(!linux_help_has_cuda("COLMAP 4.2.0 without CUDA"));
        assert!(!linux_help_has_cuda("--FeatureExtraction.use_gpu (=1)"));
        assert!(!linux_help_has_cuda("COLMAP 4.2.0 (with CUDA support: no)"));
    }

    #[test]
    fn query_is_scoped_to_the_leased_card() {
        let args = leased_gpu_arguments("3", "3").unwrap();
        assert_eq!(args[0], OsString::from("--id=3"));
        assert!(leased_gpu_arguments("3", "0").is_err());
        assert!(leased_gpu_arguments("3", "0,1,2,3").is_err());
        assert!(leased_gpu_arguments("6", "6").is_err());
        assert!(leased_gpu_arguments("7", "7").is_err());
        assert!(leased_gpu_arguments("-1", "-1").is_err());
    }

    #[test]
    fn a100_memory_reaches_the_unmodified_official_high_profile() {
        let devices = parse_nvidia_smi_csv(
            "3, NVIDIA A100-PCIE-40GB, 595.71.05, 8.0, 40960\n",
        ).unwrap();
        let status = choose_acceleration(devices, default_requirements());
        assert!(status.use_gpu());
        assert_eq!(status.gpu_index(), Some(3));
        assert_eq!(status.usable_gpu_total_memory_mb(), Some(40960));
        let preset = crate::presets::resolve_brush_training_preset(
            crate::presets::Quality::High, true,
            status.usable_gpu_total_memory_mb(), 7952, 56269,
        );
        assert_eq!(preset.configured_max_splats, Some(4_000_000));
        assert_eq!(preset.preset.total_steps, 30_000);
        assert_eq!(preset.preset.max_resolution, 7952);
    }
}
"#;
