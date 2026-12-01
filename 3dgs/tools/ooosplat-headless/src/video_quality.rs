//! Optional Stage5-derived clarity ranking, independent of WorldMirror.
use std::{collections::HashMap, ffi::OsString, path::Path};

use serde::Deserialize;

use crate::{
    error::{Result, SplatError},
    process::{ProcessManager, ProcessSpec},
    video::{FramePlan, PlannedFrame, VideoInfo},
};

#[derive(Deserialize)]
struct Refinement {
    profile: String,
    selected_frames: Vec<PlannedFrame>,
    candidate_frames: Vec<PlannedFrame>,
}

fn validate(plan: &FramePlan, refined: &Refinement, total_frames: u64) -> Result<()> {
    let invalid = || SplatError::Process("clarity refinement changed the upstream frame budget or chronology".into());
    if refined.profile != "local-clarity-window-v1"
        || plan.selected_frames.len() != refined.selected_frames.len()
        || plan.candidate_frames.len() != refined.candidate_frames.len()
    {
        return Err(invalid());
    }
    for position in [0, plan.candidate_frames.len().saturating_sub(1)] {
        if plan.candidate_frames.get(position).map(|frame| frame.source_frame_index)
            != refined.candidate_frames.get(position).map(|frame| frame.source_frame_index)
        {
            return Err(invalid());
        }
    }
    let mut mapping = HashMap::new();
    for (old, new) in plan.candidate_frames.iter().zip(&refined.candidate_frames) {
        if old.source_frame_index.abs_diff(new.source_frame_index) > 2
            || new.source_frame_index >= total_frames
            || !new.timestamp_seconds.is_finite() || new.timestamp_seconds < 0.0
        {
            return Err(invalid());
        }
        mapping.insert(old.source_frame_index, new);
    }
    for list in [&refined.candidate_frames, &refined.selected_frames] {
        if list.windows(2).any(|pair| pair[0].source_frame_index >= pair[1].source_frame_index
            || pair[0].timestamp_seconds > pair[1].timestamp_seconds)
        {
            return Err(invalid());
        }
    }
    for (old, new) in plan.selected_frames.iter().zip(&refined.selected_frames) {
        let candidate = mapping.get(&old.source_frame_index).ok_or_else(invalid)?;
        if candidate.source_frame_index != new.source_frame_index
            || candidate.timestamp_seconds != new.timestamp_seconds
        {
            return Err(invalid());
        }
    }
    Ok(())
}

pub async fn refine(
    plan: &mut FramePlan,
    video: &VideoInfo,
    input: &Path,
    output: &Path,
    executable: &Path,
    ffprobe: &Path,
    manager: &ProcessManager,
) -> Result<()> {
    if std::env::var("OOOSPLAT_VIDEO_CLARITY_PROFILE").as_deref() != Ok("local-clarity-window-v1") {
        return Ok(());
    }
    if plan.selected_frames.is_empty() || plan.candidate_frames.is_empty() {
        return Err(SplatError::Process("clarity refinement requires the enabled upstream frame planner".into()));
    }
    let python = std::env::var_os("OOOSPLAT_VIDEO_CLARITY_PYTHON")
        .ok_or_else(|| SplatError::Process("missing clarity helper Python".into()))?;
    let helper = std::env::var_os("OOOSPLAT_VIDEO_CLARITY_SCRIPT")
        .ok_or_else(|| SplatError::Process("missing clarity helper script".into()))?;
    let parent = output.parent().unwrap_or(output);
    tokio::fs::create_dir_all(parent).await?;
    let request = parent.join("video-quality.request.json");
    let receipt = parent.join("video-quality.json");
    tokio::fs::write(&request, serde_json::to_vec(&serde_json::json!({
        "video": video, "selected_frames": plan.selected_frames,
        "candidate_frames": plan.candidate_frames,
    }))?).await?;
    let status = manager.run(ProcessSpec {
        executable: python.into(),
        args: vec![helper, OsString::from("--input"), input.into(),
            "--request".into(), request.into_os_string(), "--output".into(), receipt.clone().into_os_string(),
            "--ffmpeg".into(), executable.into(), "--ffprobe".into(), ffprobe.into()],
        working_directory: Some(parent.into()),
        log_path: Some(parent.join("video-quality.log")),
        observer: None,
    }).await?;
    if !status.success {
        return Err(SplatError::Process(format!("clarity helper failed: {}", status.failure_detail())));
    }
    let refined: Refinement = serde_json::from_slice(&tokio::fs::read(receipt).await?)?;
    validate(plan, &refined, video.total_frames)?;
    plan.selected_frames = refined.selected_frames;
    plan.candidate_frames = refined.candidate_frames;
    // All scalar budgets and the original quality settings stay unchanged.
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn frame(index: u64) -> PlannedFrame {
        PlannedFrame { source_frame_index: index, timestamp_seconds: index as f64 / 30.0 }
    }
    fn plan() -> FramePlan {
        FramePlan { selected_frames: vec![frame(0), frame(8)],
            candidate_frames: vec![frame(0), frame(4), frame(8)], ..FramePlan::default() }
    }
    #[test]
    fn refinement_keeps_subsets_and_budgets() {
        let refined = Refinement { profile: "local-clarity-window-v1".into(),
            selected_frames: vec![frame(0), frame(8)],
            candidate_frames: vec![frame(0), frame(5), frame(8)] };
        assert!(validate(&plan(), &refined, 10).is_ok());
    }
    #[test]
    fn lost_frames_duplicates_and_false_timestamps_are_rejected() {
        for candidates in [vec![frame(0), frame(4)],
            vec![frame(0), frame(4), frame(4)], vec![frame(0), frame(7), frame(8)]] {
            let refined = Refinement { profile: "local-clarity-window-v1".into(),
                selected_frames: vec![frame(0), frame(8)], candidate_frames: candidates };
            assert!(validate(&plan(), &refined, 10).is_err());
        }
        let refined = Refinement { profile: "local-clarity-window-v1".into(),
            selected_frames: vec![frame(0), PlannedFrame { source_frame_index: 8, timestamp_seconds: f64::NAN }],
            candidate_frames: vec![frame(0), frame(4), frame(8)] };
        assert!(validate(&plan(), &refined, 10).is_err());
    }
    #[test]
    fn source_endpoint_anchors_cannot_move() {
        let refined = Refinement { profile: "local-clarity-window-v1".into(),
            selected_frames: vec![frame(1), frame(9)],
            candidate_frames: vec![frame(1), frame(5), frame(9)] };
        assert!(validate(&plan(), &refined, 10).is_err());
    }
}
