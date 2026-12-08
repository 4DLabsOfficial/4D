//! Reuse upstream's exact Caspar threshold and execution probe in two-level SfM.
use std::path::PathBuf;
use clap::Parser;

#[derive(Parser)]
struct Arguments {
    #[arg(long)]
    colmap: PathBuf,
    #[arg(long)]
    database: PathBuf,
}

#[tokio::main]
async fn main() {
    let arguments = Arguments::parse();
    let physical = std::env::var("GPU").expect("GPU lease required");
    assert!(physical.parse::<u32>().is_ok_and(|i| i < 6));
    assert_eq!(std::env::var("CUDA_VISIBLE_DEVICES").unwrap(), physical);
    let selection = ooo_splat::engines::colmap_ba::select_for_mapper(
        &arguments.colmap, &arguments.database, Some(0), true,
    ).await;
    println!("{}", serde_json::json!({
        "gpu_index": selection.gpu_index,
        "detail": selection.detail,
    }));
}
