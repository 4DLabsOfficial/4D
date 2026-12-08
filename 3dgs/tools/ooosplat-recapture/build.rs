//! Extract only upstream data/path helpers; do not build/start desktop or MCP.
use std::{env, fs, path::PathBuf};

fn section<'a>(source: &'a str, start: &str, end: &str) -> &'a str {
    let begin = source.find(start).expect("Pinned helper start changed");
    let finish = source[begin..].find(end).expect("Pinned helper end changed") + begin;
    &source[begin..finish]
}

fn main() {
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
        .join("../../third_party/ooosplat-recapture/src-tauri/src");
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    println!("cargo:rerun-if-changed=build.rs");
    // Keep the upstream checkout pinned and untouched. Only the private API
    // build gets this narrow integration hook: verified, preselected frames
    // from ONE video share a new camera, just like upstream's MP4 input.
    // Decoding/selection, matching, BA and training remain upstream code.
    let path = root.join("pipeline/reshoot_runner.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let reshoot = fs::read_to_string(path).unwrap();
    let needle = "metadata.input_type == ProjectInputType::Video\n                || is_panorama";
    assert_eq!(reshoot.matches(needle).count(), 1, "Pinned video grouping changed");
    fs::write(output.join("reshoot_runner.rs"), reshoot.replacen(needle,
        "metadata.input_type == ProjectInputType::Video\n                || crate::selected_frames::is_video_batch(&metadata.source_path)\n                || is_panorama", 1)).unwrap();
    let path = root.join("pipeline/runner.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let runner = fs::read_to_string(path).unwrap()
        .replace("#[path = \"gps_runner.rs\"]", &format!("#[path = {:?}]", root.join("pipeline/gps_runner.rs")))
        .replace("#[path = \"reshoot_runner.rs\"]", &format!("#[path = {:?}]", output.join("reshoot_runner.rs")));
    fs::write(output.join("runner.rs"), runner).unwrap();
    let path = root.join("pipeline/mod.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let mut pipeline = String::new();
    for line in fs::read_to_string(path).unwrap().lines() {
        if let Some(name) = line.strip_prefix("pub mod ").and_then(|s| s.strip_suffix(';')) {
            let path = if name == "runner" { output.join("runner.rs") }
                else { root.join("pipeline").join(format!("{name}.rs")) };
            pipeline.push_str(&format!("#[path = {:?}]\n", path));
        }
        pipeline.push_str(line);
        pipeline.push('\n');
    }
    fs::write(output.join("pipeline.rs"), pipeline).unwrap();
    let path = root.join("tasks/mod.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let tasks = fs::read_to_string(path).unwrap();
    let errors = section(&tasks, "#[derive(Debug, Clone, Serialize)]\npub struct ServiceError", "#[derive(Default, Serialize, Deserialize)]\nstruct Registry");
    let paths = section(&tasks, "pub fn authorize_input(", "fn actual_snapshot(");
    let snapshots = section(&tasks, "fn actual_snapshot(", "struct ExecutionCleanup");
    let checkpoint = &tasks[tasks.find("pub(crate) fn checkpoint_snapshot(").unwrap()..];
    fs::write(output.join("tasks.rs"), format!(
        "use std::path::{{Path,PathBuf}};\nuse serde::Serialize;\nuse serde_json::Value;\nuse uuid::Uuid;\n{errors}\n{paths}\n{snapshots}\n{checkpoint}"
    )).unwrap();
    let path = root.join("mcp/mod.rs");
    println!("cargo:rerun-if-changed={}", path.display());
    let mcp = fs::read_to_string(path).unwrap();
    let settings = section(&mcp, "#[derive(Debug, Clone, Serialize, Deserialize)]\n#[serde(rename_all = \"camelCase\", default)]\npub struct McpSettings", "#[derive(Clone, Serialize)]");
    fs::write(output.join("mcp.rs"), format!("use std::path::PathBuf;\nuse serde::{{Serialize,Deserialize}};\n{settings}")).unwrap();
}
