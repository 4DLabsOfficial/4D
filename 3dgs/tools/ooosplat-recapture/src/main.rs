//! JSON-lines bridge to the upstream core. Paths come from the authenticated
//! backend; the driver independently confines writes and source registration.
use std::{io::Write, path::{Path, PathBuf}};
use ooo_splat::{
    error::{Result, SplatError},
    pipeline::{runner::{default_engine_paths, PipelineRunner, ReshootInputType},
               reshoot::{CameraRelation, ModelCondition, ReshootOptions}},
    presets::Quality,
    project::{catalog, ImageMatchingStrategy, ProjectMetadata},
};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
struct Request {
    action: String,
    base_project: PathBuf,
    new_input: Option<PathBuf>,
    /// Server-generated Best-N provenance, never an arbitrary client toggle.
    selected_video_manifest: Option<PathBuf>,
    output: Option<PathBuf>,
    engine_dir: PathBuf,
    #[serde(default = "balanced")]
    quality: Quality,
    condition: Option<ModelCondition>,
    camera_relation: Option<CameraRelation>,
    #[serde(default)]
    allow_fallback: bool,
    source_identity: Option<String>,
    input_identity: Option<String>,
    #[serde(default)]
    image_matching_strategy: ImageMatchingStrategy,
}

fn balanced() -> Quality { Quality::Balanced }
fn invalid(text: &str) -> SplatError { SplatError::Process(text.into()) }
fn emit(value: serde_json::Value) {
    println!("{value}");
    let _ = std::io::stdout().flush();
}

fn inside(path: &Path, variable: &str) -> Result<PathBuf> {
    let scope = std::env::var_os(variable).ok_or_else(|| invalid("Missing explicit private path scope"))?;
    let canonical = std::fs::canonicalize(path)?;
    let roots = std::env::split_paths(&scope)
        .map(std::fs::canonicalize).collect::<std::io::Result<Vec<_>>>()?;
    if !roots.iter().any(|root| canonical.starts_with(root) && canonical != *root) {
        return Err(invalid("Recapture path is outside its configured scope"));
    }
    Ok(canonical)
}

async fn execute(request: Request) -> Result<()> {
    let private_config = std::env::var_os("XDG_DATA_HOME")
        .ok_or_else(|| invalid("Use an isolated XDG_DATA_HOME; never the desktop project catalog"))?;
    inside(Path::new(&private_config), "SPLATCAPTURE_RECAPTURE_DATA_ROOT")?;
    let base = inside(&request.base_project, "SPLATCAPTURE_RECAPTURE_SOURCE_ROOT")?;
    let metadata: ProjectMetadata = serde_json::from_slice(&std::fs::read(base.join("project.json"))?)?;
    if metadata.imported.is_some() {
        return Err(invalid("This version requires an original generated project with its raw cameras"));
    }
    catalog::register_project(metadata.id, &base).await?;
    let runner = PipelineRunner::new(default_engine_paths(Some(request.engine_dir)), |event| {
        emit(serde_json::json!({"kind":"event","event":event}));
    });
    let source = runner.inspect_reshoot_source_v2(metadata.id).await?;
    let input = request.new_input.as_deref().map(|p| inside(p, "SPLATCAPTURE_RECAPTURE_DATA_ROOT")).transpose()?;
    if let Some(manifest) = &request.selected_video_manifest {
        let manifest = inside(manifest, "SPLATCAPTURE_RECAPTURE_DATA_ROOT")?;
        let frames = input.as_ref().ok_or_else(|| invalid("Video frame input is missing"))?;
        ooo_splat::selected_frames::configure(frames, &manifest)?;
        emit(serde_json::json!({"kind":"input_semantics","origin":"selected_video_frames",
            "camera_group":"new-video-shared-intrinsics","frame_selection_changed":false}));
    }
    if request.action == "inspect" {
        let probe = if let Some(input) = &input {
            Some(runner.probe_reshoot_input_v2(metadata.id, input,
                if input.is_dir() { ReshootInputType::Images } else { ReshootInputType::Video },
                request.quality).await?)
        } else { None };
        emit(serde_json::json!({"kind":"inspection","source":source,"input":probe}));
        return Ok(());
    }
    if request.action != "run" { return Err(invalid("Unknown recapture action")); }
    let input = input.ok_or_else(|| invalid("new_input is required"))?;
    let output = inside(request.output.as_deref().ok_or_else(|| invalid("output is required"))?,
                        "SPLATCAPTURE_RECAPTURE_DATA_ROOT")?;
    let options = ReshootOptions {
        condition: request.condition.ok_or_else(|| invalid("Explicit model condition is required"))?,
        camera_relation: request.camera_relation,
        allow_fallback: request.allow_fallback,
        source_identity: request.source_identity.ok_or_else(|| invalid("Missing inspected source identity"))?,
        input_identity: request.input_identity.ok_or_else(|| invalid("Missing inspected input identity"))?,
        projection: source.projection,
        image_matching_strategy: request.image_matching_strategy,
    };
    // The upstream generation policy overrides ReshootOptions.allow_fallback.
    // Set both through its public API; never silently enable retries that the
    // authenticated caller explicitly refused.
    let runner = runner.with_generation_policy(Some(
        ooo_splat::pipeline::generation_policy::GenerationPolicy {
            auto_retry_enabled: request.allow_fallback,
            ..Default::default()
        }
    )).with_reshoot_options(Some(options));
    let task = runner.generate_incremental_reshoot(metadata.id, &input,
        if input.is_dir() { ReshootInputType::Images } else { ReshootInputType::Video },
        &output, request.quality);
    tokio::pin!(task);
    #[cfg(unix)]
    let result = {
        let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
        tokio::select! {
            result = &mut task => result,
            // Let the upstream process manager deliver TERM and drain its
            // engine cleanup. Dropping the future here would immediately KILL
            // the Python container wrapper, bypassing its Docker stop handler.
            _ = term.recv() => { runner.cancel(); (&mut task).await },
            _ = tokio::signal::ctrl_c() => { runner.cancel(); (&mut task).await },
        }
    };
    #[cfg(not(unix))]
    let result = task.await;
    emit(serde_json::json!({"kind":"result","result":result?}));
    Ok(())
}

#[tokio::main]
async fn main() {
    let result = async {
        let path = std::env::args_os().nth(1).ok_or_else(|| invalid("usage: splatcapture-recapture REQUEST.json"))?;
        let bytes = std::fs::read(path)?;
        if bytes.len() > 1024*1024 { return Err(invalid("Request is too large")); }
        let request: Request = serde_json::from_slice(&bytes)?;
        execute(request).await
    }.await;
    if let Err(error) = result {
        emit(serde_json::json!({"kind":"error","error":error.to_string()}));
        std::process::exit(1);
    }
}
