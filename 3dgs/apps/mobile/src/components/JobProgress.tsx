import type { ReactNode } from "react";
import { CircleAlert, LoaderCircle, X } from "lucide-react";
import { publicJobError } from "../../../shared/jobErrors";

// Shared presentation only: neither App's API/auth/storage semantics change.
export const STAGE_LABELS: Record<string, string> = {
  queued: "Waiting for GPU",
  probing_video: "Checking input",
  extracting_frames: "Selecting frames",
  worldmirror: "WorldMirror inference",
  reconstructing: "WorldMirror inference",
  colmap: "Camera reconstruction",
  aligning: "Model alignment",
  validating: "Validating training input",
  training: "Training 3D Gaussian splats",
  exporting: "Model export and preview rendering",
  finalizing: "Finalizing results",
  completed: "Reconstruction completed",
  failed: "Reconstruction failed",
  cancelled: "Canceled",
};

const PHASE_BY_ID: Record<string, string> = {
  ...STAGE_LABELS,
  preparing: STAGE_LABELS.probing_video, source_download: "Downloading source media", frame_selection: STAGE_LABELS.extracting_frames,
  alignment: STAGE_LABELS.aligning, feature_extraction: "Extracting image features", feature_matching: "Matching image features",
  main_frame_selection: "Selecting main-map frames", main_feature_matching: "Matching main-map features",
  main_match_rescue: "Improving weak main-map matches", main_mapping_ba: "Building the main map and optimizing cameras",
  image_retrieval: "Retrieving similar images", neural_feature_matching: "Matching neural features",
  geometry_verification: "Verifying match geometry", mapping_ba: "Triangulating and optimizing cameras",
  sfm: STAGE_LABELS.colmap, sfm_cache: "Preparing the SfM cache", undistortion: "Undistorting training images",
  validation: STAGE_LABELS.validating, preview_export: "Rendering the preview", sog_conversion: "Compressing the SOG model",
  artifact_upload: "Uploading results and notifying the platform",
};
const PHASE_LABELS = new Set(Object.values(PHASE_BY_ID));
export function englishPhaseLabel(id: string | null | undefined, label?: string | null): string {
  if (id && Object.hasOwn(PHASE_BY_ID, id)) return PHASE_BY_ID[id];
  return label && PHASE_LABELS.has(label.trim()) ? label.trim() : "Processing";
}

export function stageLabel(status: string, stage?: string | null, stageName?: string | null): string {
  if (["success", "completed"].includes(status)) return STAGE_LABELS.completed;
  if (status === "failed") return STAGE_LABELS.failed;
  if (status === "cancelled") return STAGE_LABELS.cancelled;
  if (status === "awaiting_upload") return "Waiting for upload";
  if (["pending", "queued"].includes(status)) return STAGE_LABELS.queued;
  return englishPhaseLabel(stage, stageName);
}

export function measuredProgress(value?: number | null): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 100 ? value : null;
}

export function JobProgressBar({ value, detail = false }: { value?: number | null; detail?: boolean }) {
  const progress = measuredProgress(value);
  return <div className={`${detail ? "processing-progress-bar" : "mini-progress"}${progress === null ? " indeterminate" : ""}`}
    role="progressbar" aria-label="Reconstruction progress" aria-valuemin={0} aria-valuemax={100}
    aria-valuenow={progress ?? undefined} aria-valuetext={progress === null ? "Waiting for service-end progress" : `${Math.round(progress)}%`}>
    <i style={progress === null ? undefined : { width: `${progress}%` }} />
  </div>;
}

export function JobProgressDetail({ status, stage, stageName, phaseId, progress, errorCode, errorDisplayCode, children }: {
  status: string; stage?: string | null; progress?: number | null;
  stageName?: string | null; phaseId?: string | null; errorCode?: string | null; errorDisplayCode?: string | null; children?: ReactNode;
}) {
  const value = measuredProgress(progress);
  const terminal = ["failed", "cancelled"].includes(status);
  const failure = status === "failed" ? publicJobError(errorCode, errorDisplayCode) : null;
  return <div className="detail-progress" aria-live="polite">
    <div className={`large-status ${status}`}>{status === "failed" ? <CircleAlert size={30} />
      : status === "cancelled" ? <X size={30} /> : <LoaderCircle className="spin" size={30} />}</div>
    {value !== null && <b>{Math.round(value)}%</b>}
    <span>{stageLabel(status, phaseId ?? stage, stageName)}</span>
    {(!terminal || value !== null) && <JobProgressBar value={value} detail />}
    {value === null && !terminal && <small>Waiting for service-end progress</small>}
    {failure && <p>Error code {failure.display_code} · {failure.message}</p>}
    {children}
  </div>;
}
