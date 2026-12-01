import type { PlatformDataset, ProcessingRerun, Session } from "./types";

export interface PendingRerun { previousJobId: number | null; job?: ProcessingRerun; submittedAt?: string }

export function canRerunDataset(session: Session, dataset: PlatformDataset): boolean {
  return session.platformApiMode === "platform" && Number.isSafeInteger(session.customerId)
    && Number(session.customerId) > 0 && session.canUpdateFiles !== false
    && dataset.processing_status === "success" && dataset.source_video_uploaded;
}

export function pendingRerunDataset(dataset: PlatformDataset, pending: PendingRerun): PlatformDataset {
  return { ...dataset, processing_status: "pending", stage: "queued", progress: null,
    display_at: pending.job?.created_at ?? pending.submittedAt ?? dataset.display_at, display_time_kind: "processing",
    stage_label: null, stage_progress: null, gpu_index: null, processing_seconds: null, timing: null, metrics: undefined,
    error_code: null, error_display_code: null, error_retryable: null,
    error_message: null, processing_job_id: pending.job?.id ?? null,
    external_job_id: pending.job?.params.contract_job_id ?? null, quality: pending.job?.params.quality ?? "balanced",
    sog_ready: false, ply_ready: false, preview_video_ready: false,
    files: dataset.files?.filter(file => ["source_video", "source_images_archive", "source_thumbnail"].includes(file.kind)) };
}

export function reconcileRerunDataset(dataset: PlatformDataset, pending: PendingRerun): PlatformDataset {
  const observed = dataset.processing_job_id;
  // A list request started before the POST can return the previous successful
  // job afterwards. Keep the accepted task pending instead of rolling it back.
  const fresh = observed != null && (pending.job ? observed >= pending.job.id
    : pending.previousJobId != null ? observed > pending.previousJobId
      : ["pending", "processing"].includes(dataset.processing_status));
  return fresh ? dataset : pendingRerunDataset(dataset, pending);
}
