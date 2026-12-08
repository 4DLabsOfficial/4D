//! Local JSON bridge. Production API/queue remains the owner of public jobs.
use std::{io::Write, path::PathBuf};
use ooo_splat::{error::{Result,SplatError}, pipeline::runner::{default_engine_paths,PipelineRunner},
    presets::Quality, project::ImageMatchingStrategy};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request { input: PathBuf, projects_root: PathBuf, engine_dir: PathBuf }
fn emit(value: serde_json::Value) { println!("{value}"); let _ = std::io::stdout().flush(); }

async fn execute() -> Result<()> {
    let path = std::env::args_os().nth(1).ok_or_else(|| SplatError::Process("Expected private request JSON".into()))?;
    if path == "--inspect-sparse" {
        let args: Vec<_> = std::env::args_os().collect();
        if args.len() != 4 { return Err(SplatError::Process("Expected --inspect-sparse MODEL_ROOT INPUT_COUNT".into())); }
        let root = std::fs::canonicalize(PathBuf::from(&args[2]))?;
        let boundary = std::fs::canonicalize(std::env::var_os("SPLATCAPTURE_080_DATA_ROOT")
            .ok_or_else(|| SplatError::Process("Explicit private root required".into()))?)?;
        if root == boundary || !root.starts_with(&boundary) { return Err(SplatError::Process("Outside private root".into())); }
        let count = args[3].to_str().and_then(|s| s.parse::<u64>().ok())
            .ok_or_else(|| SplatError::Process("Expected input count".into()))?;
        let (model, report) = ooo_splat::inspect_sparse_model(&root, count)?;
        emit(serde_json::json!({"kind":"sparse_inspection","model":model,"report":report,"readOnly":true}));
        return Ok(());
    }
    let request: Request = serde_json::from_slice(&std::fs::read(path)?)?;
    let data_root = std::env::var_os("SPLATCAPTURE_080_DATA_ROOT")
        .ok_or_else(|| SplatError::Process("Explicit private experiment root required".into()))?;
    let data_root = std::fs::canonicalize(data_root)?;
    for path in [&request.input, &request.projects_root, &request.engine_dir] {
        let canonical = std::fs::canonicalize(path)?;
        if canonical == data_root || !canonical.starts_with(&data_root) {
            return Err(SplatError::Process("Request path outside private experiment root".into()));
        }
    }
    for variable in ["XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"] {
        let path = std::env::var_os(variable).ok_or_else(|| SplatError::Process("Isolated XDG directories required".into()))?;
        if !std::fs::canonicalize(path)?.starts_with(&data_root) {
            return Err(SplatError::Process("XDG path outside private experiment".into()));
        }
    }
    if !request.input.is_dir() { return Err(SplatError::Process("Expected ordered, verified video frames".into())); }
    let engines = default_engine_paths(Some(request.engine_dir));
    let policy = ooo_splat::pipeline::generation_policy::GenerationPolicy {
        auto_retry_enabled: false, ..Default::default()
    };
    // Use 0.8's NEW shared input pipeline, not its legacy saved-project path.
    // The one image folder is a verified ordered batch from one real video.
    use ooo_splat::pipeline::inputs::{GenerationInputs, MaterialInput, inspect_new_material, validate};
    let mut material: MaterialInput = serde_json::from_value(serde_json::json!({
        "id":"video-frames", "source":{"kind":"imageFolder","path":request.input},
        "projection":"perspective", "imageMatchingStrategy":"sequential",
        "confirmedImageOrder":true, "confirmedSmallImages":true
    }))?;
    material.identity = Some(inspect_new_material(&engines, &material, Quality::Balanced, policy).await?.identity);
    let inputs = GenerationInputs::Materials { items: vec![material] };
    validate(&engines, &inputs, Quality::Balanced, policy).await?;
    let runner = PipelineRunner::new(engines, |event| {
        emit(serde_json::json!({"kind":"event","event":event}));
    }).with_inputs(Some(inputs))
      .with_image_matching_strategy(ImageMatchingStrategy::Sequential)
      .with_generation_policy(Some(policy));
    // Inputs are the exact preselected video frames. No automatic frame
    // injection, old SfM seed, LightGlue override, or 500-image map is applied.
    let task = runner.generate(&request.input, Quality::Balanced, &request.projects_root);
    tokio::pin!(task);
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let result = tokio::select! {
        result = &mut task => result,
        _ = term.recv() => { runner.cancel(); (&mut task).await },
        _ = tokio::signal::ctrl_c() => { runner.cancel(); (&mut task).await },
    }?;
    emit(serde_json::json!({"kind":"result","result":result}));
    Ok(())
}
#[tokio::main]
async fn main() {
    if let Err(error) = execute().await {
        emit(serde_json::json!({"kind":"error","error":error.to_string()}));
        std::process::exit(1);
    }
}
