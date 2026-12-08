//! UI-free helpers, confined GPU discovery, and a narrow component picker fix.
use std::{env, fs, path::{Path, PathBuf}};

fn read(root: &Path, relative: &str) -> String {
    let path = root.join(relative);
    println!("cargo:rerun-if-changed={}", path.display());
    fs::read_to_string(path).unwrap()
}
fn section<'a>(source: &'a str, begin: &str, end: &str) -> &'a str {
    let start = source.find(begin).expect("Pinned upstream start changed");
    let finish = source[start..].find(end).expect("Pinned upstream end changed") + start;
    &source[start..finish]
}
fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat-080/src-tauri/src").canonicalize().unwrap();
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    // Keep the original submodule immutable. Only this exact shared-input
    // selector is replaced: its `?` used to abort on an empty sibling before
    // reaching a valid larger component. Geometry/validation is unchanged.
    let mut inputs = read(&root, "pipeline/inputs_runner.rs");
    let old = section(&inputs, "fn best_model(root: &Path, count: u64)", "fn source_requires_feature_masks(").to_owned();
    assert_eq!(inputs.matches(&old).count(), 1, "Pinned best_model source changed");
    inputs = inputs.replacen(&old,
        "fn best_model(root: &Path, count: u64) -> Result<(PathBuf, ReconstructionReport)> {\n    crate::inspect_sparse_model(root, count)\n}\n", 1);
    inputs = inputs.lines().map(|line| {
        if let Some(relative) = line.strip_prefix("#[path = \"").and_then(|s| s.strip_suffix("\"]")) {
            format!("#[path = {:?}]", root.join("pipeline").join(relative))
        } else { line.to_owned() }
    }).collect::<Vec<_>>().join("\n");
    fs::write(out.join("inputs_runner.rs"), inputs).unwrap();
    let runner = read(&root, "pipeline/runner.rs").lines().map(|line| {
        if let Some(relative) = line.strip_prefix("#[path = \"").and_then(|s| s.strip_suffix("\"]")) {
            let path = if relative == "inputs_runner.rs" { out.join(relative) } else { root.join("pipeline").join(relative) };
            format!("#[path = {:?}]", path)
        } else { line.to_owned() }
    }).collect::<Vec<_>>().join("\n");
    fs::write(out.join("pipeline_runner.rs"), runner).unwrap();
    let pipeline = read(&root, "pipeline/mod.rs").lines().map(|line| {
        if line.ends_with(';') && line.contains(" mod ") {
            let name = line.trim_end_matches(';').split_whitespace().last().unwrap();
            let path = if name == "runner" { out.join("pipeline_runner.rs") }
                else { root.join("pipeline").join(format!("{name}.rs")) };
            format!("#[path = {:?}]\n{line}", path)
        } else { line.to_owned() }
    }).collect::<Vec<_>>().join("\n");
    fs::write(out.join("pipeline.rs"), pipeline).unwrap();
    let mut engines = String::new();
    for name in ["brush", "colmap_ba", "ffmpeg", "ffprobe"] {
        engines.push_str(&format!("#[path = {:?}] pub mod {name};\n", root.join(format!("engines/{name}.rs"))));
    }
    let mut colmap = read(&root, "engines/colmap.rs");
    for name in ["initialization", "vocabulary", "initialization_runtime_tests"] {
        colmap = colmap.replace(&format!("mod {name};"),
            &format!("#[path = {:?}] mod {name};", root.join(format!("engines/colmap/{name}.rs"))));
    }
    colmap = colmap.replace("include_str!(\"../../../engines/colmap-build.json\")",
        &format!("include_str!({:?})", root.join("../../engines/colmap-build.json")));
    fs::write(out.join("colmap.rs"), colmap).unwrap();
    engines.push_str(&format!("#[path = {:?}] pub mod colmap;\n", out.join("colmap.rs")));
    let mut health = read(&root, "engines/health.rs");
    let needle = "args: vec![\n            OsString::from(\"--query-gpu=index,name,driver_version,compute_cap,memory.total\"),\n            OsString::from(\"--format=csv,noheader,nounits\"),\n        ],";
    assert_eq!(health.matches(needle).count(), 1, "GPU discovery anchor changed");
    health = health.replacen(needle, "args: leased_gpu_arguments()?,", 1);
    health.push_str(r#"
fn leased_gpu_arguments() -> std::result::Result<Vec<OsString>, ProbeError> {
    let card = std::env::var("GPU").map_err(|_| ProbeError::InvalidOutput)?;
    if !matches!(card.as_str(), "0" | "1" | "2" | "3" | "4" | "5") {
        return Err(ProbeError::InvalidOutput);
    }
    Ok(vec![format!("--id={card}").into(),
        "--query-gpu=index,name,driver_version,compute_cap,memory.total".into(),
        "--format=csv,noheader,nounits".into()])
}
"#);
    fs::write(out.join("health.rs"), health).unwrap();
    engines.push_str(&format!("#[path = {:?}] pub mod health;\npub use health::*;\n", out.join("health.rs")));
    fs::write(out.join("engines.rs"), engines).unwrap();

    let tasks = read(&root, "tasks/mod.rs");
    let definitions = section(&tasks,
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]\n#[serde(rename_all = \"snake_case\")]\npub enum TaskStatus",
        "#[derive(Debug, Clone, Serialize)]\npub struct TaskUpdate");
    let errors = section(&tasks, "#[derive(Debug, Clone, Serialize)]\npub struct ServiceError",
        "pub(crate) fn generation_parameters(");
    let paths = section(&tasks, "pub fn authorize_input(", "struct ExecutionCleanup");
    let checkpoint = &tasks[tasks.find("pub(crate) fn checkpoint_snapshot(").unwrap()..];
    fs::write(out.join("tasks.rs"), format!(
        "use std::{{path::{{Path,PathBuf}},collections::BTreeMap}};\nuse chrono::{{DateTime,Utc}};\nuse serde::{{Serialize,Deserialize}};\nuse serde_json::Value;\nuse uuid::Uuid;\nuse crate::{{presets::{{Quality,PipelineOptimizationConfig}},project::ProjectStatus,pipeline::{{PipelineEvent,PipelineStage}}}};\n#[path = {:?}] pub mod logs;\n#[path = {:?}] pub(crate) mod activity;\n{definitions}\n{errors}\n{paths}\n{checkpoint}",
        root.join("tasks/logs.rs"), root.join("tasks/activity.rs"))).unwrap();
    fs::write(out.join("diagnostics.rs"), format!(
        "#[path = {:?}] pub(crate) mod logs;\n#[path = {:?}] pub(crate) mod redact;\n",
        root.join("diagnostics/logs.rs"), root.join("diagnostics/redact.rs"))).unwrap();
    let mcp = read(&root, "mcp/mod.rs");
    let settings = section(&mcp,
        "#[derive(Debug, Clone, Serialize, Deserialize)]\n#[serde(rename_all = \"camelCase\", default)]\npub struct McpSettings",
        "#[derive(Clone, Serialize)]");
    fs::write(out.join("mcp.rs"), format!("use std::path::PathBuf;\nuse serde::{{Serialize,Deserialize}};\n{settings}")).unwrap();
    let commands = read(&root, "commands/mod.rs");
    let analysis = section(&commands, "pub struct VideoAnalysis", "#[derive(Serialize)]\n#[serde(rename_all = \"camelCase\")]\npub struct InputsInspection");
    let analyze = section(&commands, "pub(crate) async fn analyze_media(", "#[tauri::command]");
    fs::write(out.join("commands.rs"), format!(
        "use std::path::Path;\nuse serde::{{Serialize,Deserialize}};\nuse crate::{{engines::EnginePaths,error::{{Result,SplatError}},process::ProcessManager,project::ProjectInputType,video::{{VideoInfo,ImageSequenceInfo}}}};\n#[derive(Clone,Serialize,Deserialize)]\n#[serde(rename_all = \"camelCase\")]\n{analysis}\n{analyze}")).unwrap();
}
