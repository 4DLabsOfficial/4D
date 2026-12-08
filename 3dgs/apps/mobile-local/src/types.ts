export type UploadStatus = "created" | "uploading" | "uploaded" | "ready" | "failed" | "terminated";
export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export type JobPreset = "reconstruction" | "preview" | "high" | "standard" | "ooosplat-fast" | "ooosplat-high";
export type Orientation = "auto" | "0" | "90" | "180" | "270";

export interface UploadReservation {
  id: string;
  filename: string;
  size_bytes: number;
  received_bytes: number;
  content_type: string;
  status: UploadStatus;
  sha256: string | null;
  tus_endpoint: string;
  tus_metadata: Record<string, string>;
  probe: VideoProbe | null;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface VideoProbe {
  duration_seconds: number;
  width: number;
  height: number;
  codec: string;
  pixel_format: string;
  rotation: number;
  format: string;
}

export interface Artifact {
  id: string;
  kind: "source_ply" | "mobile_sog" | "checkpoint" | "preview_video" | "preview_ppisp" | "source_thumbnail" | "summary" | "manifest";
  filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  download_url: string;
}

export interface RenderedImage {
  index: number;
  count: number;
  image_name: string;
  data_url: string;
}

export interface JobDeleteResult {
  deleted_job_ids: string[];
  deleted_upload_id: string;
  freed_bytes: number;
  storage_cleanup_pending: boolean;
}

export interface ReconstructionResult {
  algorithm_path: "worldmirror_sfm" | "sfm_only" | "native_worldmirror";
  algorithm: string;
  validation_scope: "real_sfm_views" | "worldmirror_views" | "fitted_training_views";
  psnr: number | null;
  ssim: number | null;
  lpips: number | null;
  training_views: number | null;
  input_images: number | null;
  sfm_registered_images: number | null;
  sfm_registration_ratio: number | null;
  alignment_inliers: number | null;
  gaussians: number | null;
  elapsed_seconds: number | null;
}

export interface Job {
  id: string;
  input_name?: string | null;
  input_kind?: "video" | "images";
  upload_id: string;
  retry_of_job_id: string | null;
  preset: JobPreset;
  quality?: "fast" | "balanced" | "high";
  orientation: Orientation;
  status: JobStatus;
  stage: string;
  progress: number;
  stage_progress: number | null;
  gpu_index: number | null;
  cancel_requested: boolean;
  error_code: string | null;
  error_message: string | null;
  warning_message: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  artifacts: Artifact[];
  result_summary: ReconstructionResult | null;
  timing?: {
    processing_seconds: number | null;
    waiting_seconds: number | null;
    total_seconds: number;
    basis: "stage_interval_union" | "unavailable";
  } | null;
  owner?: string;
  source?: "local" | "platform";
  platform_job_id?: string | null;
  platform_dataset_id?: string | null;
  platform_dataset_name?: string | null;
  callback_status?: string | null;
}

export interface Session {
  baseUrl: string;
  token: string;
  username: string;
}
