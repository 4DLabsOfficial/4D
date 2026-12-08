import type { ReactNode } from "react";
import { CircleAlert, LoaderCircle, X } from "lucide-react";

// Shared presentation only: neither App's API/auth/storage semantics change.
export const STAGE_LABELS: Record<string, string> = {
  queued: "Wait. GPU",
  probing_video: "Check input",
  extracting_frames: "Prepare to enter the image.",
  worldmirror: "Generate scene start value",
  reconstructing: "Build a 3D model",
  colmap: "Estimating camera tracks",
  aligning: "Combining cameras and scenes",
  validating: "Validate data",
  training: "Optimizing 3D models",
  exporting: "Generate mobile phone models",
  completed: "Reconstruction completed",
  failed: "Reconstruction failure",
  cancelled: "Canceled",
};

export function stageLabel(status: string, stage?: string | null): string {
  if (["success", "completed"].includes(status)) return STAGE_LABELS.completed;
  if (status === "failed") return STAGE_LABELS.failed;
  if (status === "cancelled") return STAGE_LABELS.cancelled;
  if (stage && STAGE_LABELS[stage]) return STAGE_LABELS[stage];
  if (["pending", "queued"].includes(status)) return STAGE_LABELS.queued;
  if (status === "awaiting_upload") return "Waiting for upload";
  return "Rebuilding";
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

export function JobProgressDetail({ status, stage, progress, error, children }: {
  status: string; stage?: string | null; progress?: number | null;
  error?: string | null; children?: ReactNode;
}) {
  const value = measuredProgress(progress);
  const terminal = ["failed", "cancelled"].includes(status);
  return <div className="detail-progress" aria-live="polite">
    <div className={`large-status ${status}`}>{status === "failed" ? <CircleAlert size={30} />
      : status === "cancelled" ? <X size={30} /> : <LoaderCircle className="spin" size={30} />}</div>
    {value !== null && <b>{Math.round(value)}%</b>}
    <span>{stageLabel(status, stage)}</span>
    {(!terminal || value !== null) && <JobProgressBar value={value} detail />}
    {value === null && !terminal && <small>Waiting for service-end progress</small>}
    {error && <p>{error}</p>}
    {children}
  </div>;
}
