export interface Session {
  platformBaseUrl: string;
  token: string;
  refreshToken?: string;
  username: string;
  platformApiMode?: "app" | "platform";
  customerId?: number;
  /** Optional platform capability. The server still enforces dataset access. */
  canUpdateFiles?: boolean;
  canDeleteFiles?: boolean;
}

export interface PlatformTask {
  task_id: number;
  name: string;
  source_type: "three_dgs";
  total_rounds: number;
  completed_rounds: number;
  status: string;
}

export interface RecaptureVersion {
  dataset_id: number;
  name: string;
  is_original: boolean;
  recapture_root_dataset_id: number | null;
  latest_job: { id: number; status: string; lifecycle_status: string | null;
    progress: number | null; stage: string | null; error_code?: string | null;
    error_display_code?: string | null; error_message?: string | null } | null;
}

export interface RecaptureSummary {
  root_dataset_id: number;
  effective_dataset_id: number;
  versions: RecaptureVersion[];
}

export interface RecaptureClone {
  accepted: true;
  source_dataset_id: number;
  new_dataset_id: number;
  processing_job_id: number;
}

export interface ProcessingTiming {
  processing_seconds: number | null;
  schema_version?: number;
  total_seconds?: number | null;
  legacy_unverified?: boolean;
  waiting_seconds?: number | null;
  stages?: { stage: string; label: string; processing_seconds: number }[];
  current_phase?: { stage: string; label: string } | null;
}

export interface PlatformDataset {
  dataset_id: number;
  task_id: number;
  name: string;
  source_video_uploaded: boolean;
  source_format?: "video_mp4" | "image_zip";
  processing_status: "pending" | "processing" | "success" | "failed" | string;
  sog_ready: boolean;
  ply_ready: boolean;
  preview_video_ready: boolean;
  created_at: string;
  display_at?: string | null;
  display_time_kind?: "completed" | "processing" | "uploaded";
  cover_url?: string | null;
  files?: CloudResultFile[];
  progress?: number | null;
  stage?: string | null;
  stage_label?: string | null;
  stage_progress?: number | null;
  gpu_index?: number | null;
  processing_job_id?: number | null;
  external_job_id?: string | null;
  quality?: "fast" | "balanced" | "high" | null;
  error_code?: string | null;
  error_display_code?: string | null;
  error_retryable?: boolean | null;
  error_message?: string | null;
  // Only an explicit processing-time measurement is accepted here. The
  // platform callback's duration_sec can include resource waits.
  processing_seconds?: number | null;
  timing?: ProcessingTiming | null;
  metrics?: CloudReconstructionMetrics;
  recapture_root_dataset_id?: number | null;
  latest_recapture?: PlatformDataset | null;
  recapture_lookup_error?: boolean;
}

export interface CloudReconstructionMetrics {
  algorithm_path?: "worldmirror_sfm" | "sfm_only" | "native_worldmirror" | null;
  validation_scope?: "real_sfm_views" | "worldmirror_views" | "fitted_training_views" | null;
  algorithm?: string | null;
  gaussians?: number | null;
  training_views?: number | null;
  input_images?: number | null;
  input_frames?: number | null;
  sfm_registered_images?: number | null;
  sfm_registration_ratio?: number | null;
  alignment_inliers?: number | null;
  psnr?: number | null;
  ssim?: number | null;
  lpips?: number | null;
}

export interface CloudResultFile {
  file_id: number;
  kind: "source_video" | "source_images_archive" | "source_thumbnail" | "source_ply" | "mobile_sog" | "preview_video";
  file_name: string;
  size_bytes: number;
  content_md5?: string;
}

export interface DatasetReservation {
  task_id: number;
  dataset_id: number;
  file_id: number;
  file_name: string;
  file_type: string;
  file_size: number;
  upload_id: string;
  upload_status: string;
}

export interface CompletedPart {
  PartNumber: number;
  ETag: string;
  Size?: number;
  LastModified?: string;
}

export interface MultipartStatus {
  file_id: number;
  upload_id: string;
  completed_parts: CompletedPart[];
}

export interface ProcessingStart {
  accepted: boolean;
  platform_job_id?: string;
  external_job_id?: string;
  message?: string;
  error?: { code: string; message: string };
}

export interface ProcessingRerun {
  id: number;
  created_at?: string;
  dataset_id: number;
  job_type: "3dgs_reconstruction";
  status: "pending" | "running";
  params: {
    contract_job_id: string;
    quality: "fast" | "balanced" | "high";
    training_steps: number;
  };
}
