import type { CloudReconstructionMetrics, CloudResultFile, DatasetReservation, PlatformDataset, PlatformTask, ProcessingRerun, RecaptureSummary, RecaptureClone, Session } from "./types";

// Tenant-scoped generic APIs used by the formal 2026-10-09 platform contract.
// This adapter preserves App history/rendering without changing 3DGS.
type Client = (path: string, init?: RequestInit) => Promise<unknown>;
type RecordBody = Record<string, unknown>;
const PROJECT_NAME = "SplatCapture 3DGS";
const PROJECT_DESCRIPTION = "SplatCapture Cell phone. 3DGS Clouds collect, videos and models are kept by the platform.";
const projectRequests = new WeakMap<Session, Promise<number>>();

function record(value: unknown): RecordBody {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("Incorrect Platform Response Format");
  }
  return value as RecordBody;
}

function collection(value: unknown): RecordBody[] {
  if (Array.isArray(value)) return value.map(record);
  const body = record(value);
  const items = body.list ?? body.items;
  if (!Array.isArray(items)) throw new Error("Platform list response format is incorrect");
  return items.map(record);
}

function id(value: unknown): number {
  const parsed = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isSafeInteger(parsed) || parsed <= 0) throw new Error("Platform response lacked effectiveness ID");
  return parsed;
}

function tenantMatches(session: Session, body: RecordBody): boolean {
  return body.customer_id === undefined || Number(body.customer_id) === session.customerId;
}

function jsonPost(body: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(body) };
}

async function findProject(session: Session, client: Client): Promise<number | null> {
  if (!session.customerId || !Number.isSafeInteger(session.customerId) || session.customerId <= 0) {
    throw new Error("Please log in with the tenant account number allocated to the platform");
  }
  const body = await client("/api/projects?page=1&pageSize=100&keyword=" + encodeURIComponent(PROJECT_NAME));
  const projects = collection(body)
    .filter((project) => project.name === PROJECT_NAME && tenantMatches(session, project))
    .sort((left, right) => id(left.id) - id(right.id));
  return projects.length ? id(projects[0].id) : null;
}

async function ensureProject(session: Session, client: Client): Promise<number> {
  const existing = projectRequests.get(session);
  if (existing) return existing;
  const pending = (async () => {
    const found = await findProject(session, client);
    if (found !== null) return found;
    // The server assigns customer_id from the authenticated account. Never
    // hard-code another customer's project or accept an unscoped admin token.
    const created = record(await client("/api/projects", jsonPost({
      name: PROJECT_NAME,
      description: PROJECT_DESCRIPTION,
    })));
    if (!tenantMatches(session, created)) throw new Error("The platform returned to other tenants’ projects");
    return id(created.id);
  })();
  projectRequests.set(session, pending);
  try {
    return await pending;
  } catch (error) {
    projectRequests.delete(session);
    throw error;
  }
}

function task(body: RecordBody): PlatformTask {
  return {
    task_id: id(body.id),
    name: String(body.name ?? "Cell phone. 3DGS Shoot Task"),
    source_type: "three_dgs",
    total_rounds: Number(body.total_rounds ?? 999),
    completed_rounds: Number(body.completed_rounds ?? 0),
    status: String(body.status ?? "pending"),
  };
}

export async function listPlatformTasks(session: Session, client: Client): Promise<PlatformTask[]> {
  const projectId = await findProject(session, client);
  if (projectId === null) return [];
  const body = await client("/api/tasks?page=1&pageSize=100&project_id=" + projectId);
  return collection(body).filter((item) => Number(item.project_id) === projectId).map(task);
}

export async function createPlatformTask(
  session: Session,
  client: Client,
  name: string,
  description: string,
): Promise<PlatformTask> {
  const projectId = await ensureProject(session, client);
  const created = record(await client("/api/tasks", jsonPost({
    name,
    project_id: projectId,
    description,
    total_rounds: 999,
    collect_data: false,
    scene_type: "home",
    run_env: "real",
    priority: "normal",
  })));
  if (Number(created.project_id) !== projectId || !tenantMatches(session, created)) {
    throw new Error("The collection tasks returned by the platform are not currently on the project");
  }
  return task(created);
}

export async function createPlatformDataset(
  session: Session,
  client: Client,
  taskId: number,
  input: { name: string; fileName: string; fileSize: number; contentMd5: string;
    sourceFormat?: "video_mp4" | "image_zip" },
): Promise<DatasetReservation> {
  const projectId = await findProject(session, client);
  if (projectId === null) throw new Error("Please create a collection task first");
  const parent = record(await client("/api/tasks/" + id(taskId)));
  if (Number(parent.project_id) !== projectId || !tenantMatches(session, parent)) {
    throw new Error("Please select the current tenant. 3DGS Collecting tasks");
  }
  const sourceFormat = input.sourceFormat ?? (input.fileName.toLowerCase().endsWith(".zip") ? "image_zip" : "video_mp4");
  const fileType = sourceFormat === "image_zip" ? "zip" : "mp4";
  if (!input.fileName.toLowerCase().endsWith("." + fileType) || /[\\/]/.test(input.fileName)) {
    throw new Error("Please select a file name without path MP4 Video or ZIP Photo Collection");
  }
  const dataset = record(await client("/api/datasets", jsonPost({
    task_id: taskId,
    name: input.name,
    source_type: "three_dgs",
    source_format: sourceFormat,
    files: [{
      file_name: input.fileName,
      file_type: fileType,
      file_size: input.fileSize,
      relative_path: input.fileName,
      content_md5: input.contentMd5,
    }],
  })));
  if (Number(dataset.task_id) !== taskId || dataset.source_type !== "three_dgs" || !tenantMatches(session, dataset)) {
    throw new Error("Platform returned data sets not consistent with requests");
  }
  if ((sourceFormat === "image_zip" || dataset.source_format !== undefined) && dataset.source_format !== sourceFormat) {
    throw new Error("The type of material returned from the platform does not match the request");
  }
  const datasetId = id(dataset.id);
  const multipart = record(await client("/api/files/multipart-init", jsonPost({
    file_name: input.fileName,
    file_type: fileType,
    file_size: input.fileSize,
    content_md5: input.contentMd5,
    dataset_id: datasetId,
  })));
  if (typeof multipart.upload_id !== "string" || !multipart.upload_id) {
    throw new Error("Platform did not return valid fraction upload identifier");
  }
  return {
    task_id: taskId,
    dataset_id: datasetId,
    file_id: id(multipart.file_id),
    upload_id: multipart.upload_id,
    file_name: input.fileName,
    file_type: fileType,
    file_size: input.fileSize,
    upload_status: "pending",
  };
}

function uploaded(file: RecordBody): boolean {
  if (typeof file.is_uploaded === "boolean") return file.is_uploaded;
  if (file.upload_status !== undefined || file.status !== undefined) {
    return ["uploaded", "completed", "done", "success"].includes(String(file.upload_status ?? file.status).toLowerCase());
  }
  // The deployed generic File API records completion as uploaded_at, not
  // upload_status. A reserved file with uploaded_at=null is not yet uploaded.
  return typeof file.uploaded_at === "string" && Number.isFinite(Date.parse(file.uploaded_at));
}

function relativePath(file: RecordBody): string {
  return String(file.relative_path ?? "").replace(/^\/+/, "");
}

function derived(file: RecordBody): boolean {
  const path = String(file.storage_key ?? file.object_key ?? file.storage_path ?? "").split("?")[0];
  return path.includes("/derived/") || path.includes("/processed/");
}

function artifactReady(files: RecordBody[], filename: string, role: string): boolean {
  return files.some((file) => uploaded(file) && (
    relativePath(file) === "3dgs/" + filename || file.role === role || (
      file.file_name === filename && derived(file)
    )
  ));
}

function finiteNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value !== "number" && typeof value !== "string") return null;
  if (typeof value === "string" && !value.trim()) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function nonNegative(value: unknown): number | null {
  const parsed = finiteNumber(value);
  return parsed !== null && parsed >= 0 ? parsed : null;
}

function count(value: unknown): number | null {
  const parsed = nonNegative(value);
  return parsed !== null && Number.isSafeInteger(parsed) ? parsed : null;
}

function inRange(value: unknown, min: number, max: number): number | null {
  const parsed = finiteNumber(value);
  return parsed !== null && parsed >= min && parsed <= max ? parsed : null;
}

export function processingTiming(value: unknown): PlatformDataset["timing"] {
  const body = value && typeof value === "object" && !Array.isArray(value) ? record(value) : {};
  const metrics = body.metrics && typeof body.metrics === "object" && !Array.isArray(body.metrics) ? record(body.metrics) : {};
  const raw = body.timing ?? metrics.timing;
  const timing = raw && typeof raw === "object" && !Array.isArray(raw) ? record(raw) : {};
  if (timing.basis === "unavailable") {
    const total = nonNegative(timing.total_seconds);
    return { processing_seconds: null, ...(total !== null ? { total_seconds: total } : {}),
      ...(timing.schema_version === 2 ? { schema_version: 2 } : {}) };
  }
  const seconds = nonNegative(timing.basis === "stage_interval_union" ? timing.processing_seconds
    : body.processing_seconds ?? metrics.processing_seconds ?? metrics.actual_processing_seconds ?? timing.processing_seconds);
  if (seconds !== null) {
    const result: NonNullable<PlatformDataset["timing"]> = { processing_seconds: seconds };
    if (timing.schema_version === 2) result.schema_version = 2;
    if (timing.total_seconds != null) result.total_seconds = nonNegative(timing.total_seconds);
    if (timing.waiting_seconds != null) result.waiting_seconds = nonNegative(timing.waiting_seconds);
    if (Array.isArray(timing.stages)) result.stages = timing.stages.flatMap((item: unknown) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) return [];
      const row = record(item), elapsed = nonNegative(row.processing_seconds);
      return typeof row.stage === "string" && typeof row.label === "string" && elapsed !== null
        ? [{ stage: row.stage, label: row.label, processing_seconds: elapsed }] : [];
    });
    if (timing.basis === "stage_interval_union" && timing.current_phase
      && typeof timing.current_phase === "object" && !Array.isArray(timing.current_phase)) {
      const current = record(timing.current_phase);
      if (typeof current.stage === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(current.stage)
        && typeof current.label === "string" && current.label.trim() && current.label.length <= 80) {
        result.current_phase = { stage: current.stage, label: current.label };
      }
    }
    return result;
  }
  // Match local: no record => no timing box; an audited incomplete ledger =>
  // the same incomplete-record message. Never substitute duration_sec.
  return timing.basis === "unavailable" || timing.basis === "stage_interval_union"
    ? { processing_seconds: null } : null;
}

export function datasetTiming(snapshot: RecordBody | null, metrics: RecordBody, status: unknown): PlatformDataset["timing"] {
  const exact = snapshot?.timing && typeof snapshot.timing === "object" ? record(snapshot.timing) : {};
  const saved = metrics.timing && typeof metrics.timing === "object" ? record(metrics.timing) : {};
  if (exact.schema_version === 2 || exact.basis === "unavailable") return processingTiming(snapshot);
  const terminal = ["success", "completed", "done", "failed", "error", "cancelled", "canceled"].includes(String(status));
  // Completed progress may be reconstructed by the platform from timestamps,
  // overwriting processing_seconds with wall time. Prefer the SAME run's
  // versioned algorithm callback, never duration_sec or a previous job.
  if (terminal) {
    if (saved.schema_version === 2 || saved.basis === "unavailable") return processingTiming({ metrics });
    // A historical record with no usable ledger is different from an existing
    // unversioned duration. Do not fabricate a warning panel for absent data.
    if (!processingTiming(snapshot) && !processingTiming({ metrics })) return null;
    const total = nonNegative(saved.total_seconds);
    return { processing_seconds: null, legacy_unverified: true, ...(total !== null ? { total_seconds: total } : {}) };
  }
  return processingTiming(snapshot ?? { metrics });
}

export function reconstructionMetrics(value: unknown): CloudReconstructionMetrics {
  const metrics = value && typeof value === "object" && !Array.isArray(value) ? record(value) : {};
  const path = metrics.algorithm_path;
  const scope = metrics.validation_scope;
  return {
    algorithm_path: path === "worldmirror_sfm" || path === "sfm_only" || path === "native_worldmirror" ? path : null,
    validation_scope: scope === "real_sfm_views" || scope === "worldmirror_views" || scope === "fitted_training_views" ? scope : null,
    algorithm: typeof metrics.algorithm === "string" ? metrics.algorithm : null,
    gaussians: count(metrics.gaussian_count ?? metrics.gaussians),
    training_views: count(metrics.training_views),
    input_images: count(metrics.input_images),
    input_frames: count(metrics.input_frame_count ?? metrics.input_frames),
    sfm_registered_images: count(metrics.sfm_registered_images),
    sfm_registration_ratio: inRange(metrics.sfm_registration_ratio, 0, 1),
    alignment_inliers: count(metrics.alignment_inliers),
    psnr: finiteNumber(metrics.psnr),
    ssim: inRange(metrics.ssim, -1, 1),
    lpips: nonNegative(metrics.lpips),
  };
}

function latestReconstruction(jobs: RecordBody[]): RecordBody | undefined {
  return jobs.filter((job) => job.job_type === "3dgs_reconstruction")
    .sort((left, right) => Number(right.id ?? 0) - Number(left.id ?? 0))[0];
}

export function datasetDisplayTime(body: RecordBody, job?: RecordBody, snapshot?: RecordBody | null):
  Pick<PlatformDataset, "display_at" | "display_time_kind"> {
  const date = (...values: unknown[]): string | null => {
    for (const value of values) if (typeof value === "string" && Number.isFinite(Date.parse(value))) return value;
    return null;
  };
  const terminal = ["success", "completed", "done", "failed", "error", "cancelled", "canceled"];
  if (job && terminal.includes(String(job.status))) {
    const at = date(job.completed_at, job.finished_at, job.ended_at, snapshot?.completed_at, job.updated_at);
    if (at) return { display_at: at, display_time_kind: "completed" };
  }
  if (job) {
    const at = date(job.created_at, snapshot?.created_at, job.started_at);
    if (at) return { display_at: at, display_time_kind: "processing" };
  }
  return { display_at: date(body.created_at), display_time_kind: "uploaded" };
}

export function resultFiles(value: unknown, datasetId: number): CloudResultFile[] {
  return collection(value).flatMap((file) => {
    if (!uploaded(file) || (file.dataset_id !== undefined && Number(file.dataset_id) !== datasetId)) return [];
    const fileId = Number(file.id ?? file.file_id);
    if (!Number.isSafeInteger(fileId) || fileId <= 0) return [];
    const name = String(file.file_name ?? "");
    const isResult = derived(file) || relativePath(file).startsWith("3dgs/");
    let kind: CloudResultFile["kind"] | null = null;
    if (file.role === "gaussian_sog" || (isResult && name === "model.sog")) kind = "mobile_sog";
    else if (file.role === "gaussian_ply" || (isResult && name === "model.ply")) kind = "source_ply";
    else if (file.role === "preview_video" || (isResult && name === "model.mp4")) kind = "preview_video";
    else if (file.role === "source_thumbnail" || (isResult && /^(source_thumbnail|thumbnail)\.(jpg|jpeg|png|webp)$/i.test(name))) kind = "source_thumbnail";
    else if (!isResult && name.toLowerCase().endsWith(".mp4")) kind = "source_video";
    else if (!isResult && name.toLowerCase().endsWith(".zip")) kind = "source_images_archive";
    if (!kind) return [];
    return [{ file_id: fileId, kind, file_name: name,
      size_bytes: nonNegative(file.file_size ?? file.size_bytes) ?? 0,
      content_md5: typeof file.content_md5 === "string" && /^[a-f0-9]{32}$/i.test(file.content_md5) ? file.content_md5 : undefined,
    }];
  }).sort((left, right) => right.file_id - left.file_id);
}

async function isVerifiedRecaptureProgress(
  session: Session, client: Client, original: RecordBody, progressDatasetId: number,
): Promise<boolean> {
  // Some platform versions resolve the original progress URL to its latest
  // recapture. Never attach that snapshot to the original. Verify the relation
  // through the authenticated Dataset API before ignoring it for this row;
  // the child is loaded separately below with its own job identity checks.
  if (!("recapture_root_dataset_id" in original) || original.recapture_root_dataset_id != null) return false;
  const controller = new AbortController();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timeout = setTimeout(() => {
      controller.abort();
      reject(new DOMException("Recapture relation request timed out", "TimeoutError"));
    }, 10_000);
  });
  try {
    const child = record(await Promise.race([
      client(`/api/datasets/${progressDatasetId}`, { signal: controller.signal }), deadline,
    ]));
    return id(child.id) === progressDatasetId
      && child.source_type === "three_dgs"
      && tenantMatches(session, original) && tenantMatches(session, child)
      && id(child.task_id) === id(original.task_id)
      && id(child.recapture_root_dataset_id) === id(original.id);
  } catch (error) {
    const status = error && typeof error === "object" && "status" in error ? Number(error.status) : null;
    if (status === 401 || status === 403) throw error;
    return false;
  } finally {
    clearTimeout(timeout);
  }
}

async function reconstructionProgress(
  session: Session, client: Client, original: RecordBody, job: RecordBody | undefined,
): Promise<RecordBody | null> {
  const datasetId = id(original.id);
  // No algorithm task exists while the source is still being uploaded. Query
  // through the authenticated platform, never through the public A100 entry.
  if (!job) return null;
  const controller = new AbortController();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  // Capacitor's patched native fetch may ignore AbortSignal. Bound the wait
  // independently as well, so a stalled request cannot lock history refresh.
  const deadline = new Promise<never>((_, reject) => {
    timeout = setTimeout(() => {
      controller.abort();
      reject(new DOMException("Progress request timed out", "TimeoutError"));
    }, 10_000);
  });
  let value: unknown;
  try {
    value = await Promise.race([
      client(`/api/datasets/${datasetId}/3dgs-progress`, { signal: controller.signal }), deadline,
    ]);
  } catch (error) {
    const status = error && typeof error === "object" && "status" in error ? Number(error.status) : null;
    // Old records/platforms may have no external task. A temporary outage must
    // not hide history or prevent playback/download of completed artifacts.
    // Authentication/tenant failures still propagate; never fall back on them.
    if (status === 404 || status === 408 || status === 429 || (status !== null && status >= 500)
      || (error instanceof Error && ["TypeError", "AbortError", "TimeoutError", "SyntaxError"].includes(error.name))) {
      return null;
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
  const snapshot = record(value);
  const required = ["job_id", "dataset_id", "external_job_id", "status", "stage", "progress",
    "stage_progress", "gpu_index", "quality", "processing_seconds", "timing", "error_code", "error_message"];
  if (required.some(key => !(key in snapshot))
    || !["queued", "running", "completed", "failed", "cancelled"].includes(String(snapshot.status))
    || typeof snapshot.stage !== "string" || !snapshot.stage
    || inRange(snapshot.progress, 0, 100) === null
    || !["fast", "balanced", "high"].includes(String(snapshot.quality))) {
    throw new Error("Progress response has an invalid format.");
  }
  const params = job.params && typeof job.params === "object" ? record(job.params) : {};
  if (typeof snapshot.job_id !== "string" || !snapshot.job_id
    || typeof snapshot.external_job_id !== "string"
    || !/^[A-Za-z0-9_.:-]{1,255}$/.test(snapshot.external_job_id)) {
    throw new Error("Progress response does not belong to this task.");
  }
  const progressDatasetId = id(snapshot.dataset_id);
  if (progressDatasetId !== datasetId) {
    if (await isVerifiedRecaptureProgress(session, client, original, progressDatasetId)) return null;
    throw new Error("Progress response does not belong to this task.");
  }
  // The platform contract ID and A100 internal ID are different namespaces.
  // Match each known ID against its own field, including during rerun dispatch.
  // A stale snapshot for this dataset must not revive the previous result.
  const expectedContractId = params.contract_job_id;
  const expectedNativeId = params.external_job_id;
  const legacyExternalId = job.external_job_id;
  if ((expectedContractId != null && expectedContractId !== snapshot.job_id)
    || (expectedNativeId != null && expectedNativeId !== snapshot.external_job_id)
    || (legacyExternalId != null && legacyExternalId !== snapshot.external_job_id
      && legacyExternalId !== snapshot.job_id)) return null;
  return snapshot;
}

function processingStatus(jobs: RecordBody[], sourceUploaded: boolean, snapshot: RecordBody | null): string {
  const job = latestReconstruction(jobs);
  const status = String(job?.status ?? "");
  if (["success", "completed", "done"].includes(status)) return "success";
  if (["failed", "error"].includes(status)) return "failed";
  if (["cancelled", "canceled"].includes(status)) return "cancelled";
  const metrics = job?.metrics && typeof job.metrics === "object" ? record(job.metrics) : {};
  const measuredStatus = String(snapshot?.status ?? metrics.status ?? "");
  // Platform dispatch time is not GPU start time. A forwarded queued snapshot
  // takes precedence over the platform's coarse running/processing flag.
  if (measuredStatus === "queued") return "pending";
  if (["failed", "error"].includes(measuredStatus)) return "failed";
  if (["cancelled", "canceled"].includes(measuredStatus)) return "cancelled";
  if (["running", "processing"].includes(status) || measuredStatus === "running") return "processing";
  return sourceUploaded ? "pending" : "awaiting_upload";
}

function errorFields(body: RecordBody | null | undefined) {
  const nested = body?.error && typeof body.error === "object" ? record(body.error) : {};
  const code = body?.error_code ?? nested.code;
  const display = body?.error_display_code ?? body?.display_code ?? nested.display_code;
  const retryable = body?.error_retryable ?? nested.retryable;
  return {
    error_code: (typeof code === "string" || typeof code === "number") && /^[A-Za-z0-9_]{1,64}$/.test(String(code)) ? String(code) : null,
    error_display_code: (typeof display === "string" || typeof display === "number") && /^\d{3}$/.test(String(display)) ? String(display) : null,
    error_retryable: typeof retryable === "boolean" ? retryable : null,
  };
}

async function loadDataset(session: Session, client: Client, body: RecordBody): Promise<PlatformDataset> {
  const datasetId = id(body.id);
  const [filesBody, jobsBody] = await Promise.all([
    client("/api/files?dataset_id=" + datasetId),
    client("/api/processing-jobs?dataset_id=" + datasetId + "&job_type=3dgs_reconstruction&page=1&pageSize=20"),
  ]);
  const files = collection(filesBody);
  const jobs = collection(jobsBody);
  const reconstruction = latestReconstruction(jobs);
  const snapshot = await reconstructionProgress(session, client, body, reconstruction);
  const metrics = reconstruction?.metrics && typeof reconstruction.metrics === "object"
    ? record(reconstruction.metrics) : {};
  // A valid native snapshot is authoritative, including explicit nulls. Do not
  // replace unknown processing time with callback wall time or an old metric.
  const timing = datasetTiming(snapshot, metrics, reconstruction?.status);
  const progress = inRange(snapshot ? snapshot.progress : reconstruction?.progress ?? metrics.progress, 0, 100);
  const rawStage = snapshot ? snapshot.stage : reconstruction?.stage ?? metrics.stage;
  const stage = typeof rawStage === "string" ? rawStage : null;
  const params = reconstruction?.params && typeof reconstruction.params === "object" ? record(reconstruction.params) : {};
  const externalId = snapshot?.external_job_id ?? reconstruction?.external_job_id ?? params.contract_job_id ?? params.external_job_id;
  const externalJobId = typeof externalId === "string" && /^[A-Za-z0-9_.:-]{1,255}$/.test(externalId) ? externalId : null;
  const quality = snapshot?.quality ?? params.quality ?? metrics.quality;
  const sourceFormat = body.source_format === "image_zip" ? "image_zip" : "video_mp4";
  const sourceUploaded = files.some((file) => uploaded(file)
    && !derived(file)
    && !relativePath(file).startsWith("3dgs/")
    && String(file.file_name ?? "").toLowerCase().endsWith(sourceFormat === "image_zip" ? ".zip" : ".mp4"));
  const status = processingStatus(jobs, sourceUploaded, snapshot);
  const nativeError = errorFields(snapshot);
  const storedError = errorFields(reconstruction);
  const failure = nativeError.error_code || nativeError.error_display_code ? nativeError
    : storedError.error_code || storedError.error_display_code ? storedError : errorFields(metrics);
  return {
    dataset_id: datasetId,
    recapture_root_dataset_id: count(body.recapture_root_dataset_id),
    task_id: id(body.task_id),
    name: String(body.name ?? "3DGS Video"),
    source_video_uploaded: sourceUploaded,
    source_format: sourceFormat,
    processing_status: status,
    sog_ready: artifactReady(files, "model.sog", "gaussian_sog"),
    ply_ready: artifactReady(files, "model.ply", "gaussian_ply"),
    preview_video_ready: artifactReady(files, "model.mp4", "preview_video"),
    created_at: String(body.created_at ?? ""),
    ...datasetDisplayTime(body, reconstruction, snapshot),
    cover_url: typeof body.cover_url === "string" && /^https?:\/\//i.test(body.cover_url) ? body.cover_url : null,
    files: resultFiles(filesBody, datasetId),
    progress: progress === null ? null : Math.min(100, progress),
    stage,
    stage_label: snapshot && typeof snapshot.stage_label === "string" && snapshot.stage_label.length <= 80
      ? snapshot.stage_label : null,
    stage_progress: inRange(snapshot ? snapshot.stage_progress : reconstruction?.stage_progress ?? metrics.stage_progress, 0, 100),
    gpu_index: count(snapshot ? snapshot.gpu_index : reconstruction?.gpu_index ?? metrics.gpu_index),
    processing_job_id: count(reconstruction?.id),
    external_job_id: externalJobId,
    quality: quality === "fast" || quality === "balanced" || quality === "high" ? quality : null,
    ...(status === "failed" ? failure : {}),
    error_message: null,
    processing_seconds: timing?.processing_seconds ?? null,
    timing,
    metrics: reconstructionMetrics(metrics),
  };
}

export async function listPlatformDatasets(
  session: Session,
  client: Client,
  taskId?: number,
): Promise<PlatformDataset[]> {
  const projectId = await findProject(session, client);
  if (projectId === null) return [];
  let path = "/api/datasets?page=1&pageSize=100&project_id=" + projectId;
  if (taskId !== undefined) path += "&task_id=" + id(taskId);
  // The deployed DTO rejects source_type in the query. Filter locally within
  // this account's dedicated project, never across all tenant projects.
  const items = collection(await client(path)).filter((item) => item.source_type === "three_dgs" && tenantMatches(session, item));
  const results = new Array<PlatformDataset>(items.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(4, items.length) }, async () => {
    while (next < items.length) {
      const index = next++;
      results[index] = await loadDataset(session, client, items[index]);
    }
  }));
  // The platform intentionally hides recaptures in /datasets. Its existing
  // tenant-scoped task detail includes the relation (verified on production).
  // Query once per task, not once per file; never search globally/by filename.
  const tasks = [...new Set(items.filter(item => "recapture_root_dataset_id" in item).map(item => id(item.task_id)))];
  let taskIndex = 0;
  await Promise.all(Array.from({length: Math.min(4, tasks.length)}, async () => {
    while (taskIndex < tasks.length) {
      const taskId = tasks[taskIndex++];
      const roots = results.filter(item => item.task_id === taskId && !item.recapture_root_dataset_id);
      try {
        const detail = record(await client(`/api/tasks/${taskId}`));
        if (!tenantMatches(session, detail) || id(detail.project_id) !== projectId || id(detail.id) !== taskId) throw new Error("Job attribution is not matched");
        const children = Array.isArray(detail.datasets) ? detail.datasets.map(record).filter(item => tenantMatches(session, item) && id(item.task_id) === taskId) : [];
        for (const original of roots) {
          const child = children.filter(item => Number(item.recapture_root_dataset_id) === original.dataset_id)
            .sort((a,b) => String(b.created_at ?? "").localeCompare(String(a.created_at ?? "")) || id(b.id) - id(a.id))[0];
          if (!child) continue;
          const body = record(await client(`/api/datasets/${id(child.id)}`));
          if (!tenantMatches(session, body) || id(body.task_id) !== taskId || Number(body.recapture_root_dataset_id) !== original.dataset_id) throw new Error("It doesn’t match the results.");
          original.latest_recapture = await loadDataset(session, client, body);
        }
      } catch (error) {
        if ((error as {status?: number}).status === 401) throw error;
        // A concurrent replacement may delete the prior child. Keep original
        // usable, explicitly show lookup failure, retry on the next refresh.
        for (const original of roots) original.recapture_lookup_error = true;
      }
    }
  }));
  return results;
}

export async function startPlatformProcessing(
  session: Session,
  client: Client,
  datasetId: number,
  quality: "fast" | "balanced" | "high" = "balanced",
): Promise<{ accepted: boolean; message: string }> {
  const projectId = await findProject(session, client);
  const before = record(await client("/api/datasets/" + id(datasetId)));
  if (projectId === null || before.source_type !== "three_dgs" || !tenantMatches(session, before)) {
    throw new Error("Please select the current tenant. 3DGS Dataset");
  }
  const parent = record(await client("/api/tasks/" + id(before.task_id)));
  if (Number(parent.project_id) !== projectId) throw new Error("Dataset is not part of the current collection project");
  // This is the same operation as the platform website. The platform dispatches
  // its existing external job; the App must not enqueue a second A100 job.
  const path = "/api/datasets/" + datasetId + "/upload-complete";
  // Formal section 8.1 also allows {} with the identical balanced15K default.
  // Use that legal standard request on old and updated platforms alike. Fast
  // and high stay explicit top-level quality and must never silently downgrade.
  // Only the platform wraps quality in algorithm.quality when dispatching A100.
  // Never replay a rejected/ambiguous dispatch or silently downgrade the tier.
  const completed = record(await client(path, jsonPost(quality === "balanced" ? {} : { quality })));
  if (id(completed.id) !== datasetId) throw new Error("Platform returns other data sets");
  const state = await loadDataset(session, client, completed);
  if (state.processing_status === "failed" || state.processing_status === "cancelled") {
    return { accepted: false, message: "The material has been uploaded, but the reconstruction mission from the platform failed." };
  }
  return { accepted: true, message: "The material was uploaded and the platform received reconstruction requests" };
}

export async function deletePlatformDataset(
  session: Session, client: Client, datasetId: number,
): Promise<void> {
  id(datasetId);
  const projectId = await findProject(session, client);
  const before = record(await client("/api/datasets/" + datasetId));
  if (id(before.id) !== datasetId || before.source_type !== "three_dgs" || !tenantMatches(session, before)) {
    throw new Error("Only the current tenant can be deleted. 3DGS Dataset");
  }
  const parent = record(await client("/api/tasks/" + id(before.task_id)));
  if (projectId === null || Number(parent.project_id) !== projectId || !tenantMatches(session, parent)) {
    throw new Error("Dataset is not part of the current cloud collection project");
  }
  // Only the platform manages cloud objects and cancels dispatched work.
  // Do not contact a public algorithm entry or delete the parent Task.
  await client("/api/datasets/" + datasetId, { method: "DELETE" });
}

export async function rerunPlatformProcessing(
  session: Session, client: Client, datasetId: number, quality: "fast" | "balanced" | "high",
): Promise<ProcessingRerun> {
  const projectId = await findProject(session, client);
  const before = record(await client("/api/datasets/" + id(datasetId)));
  if (id(before.id) !== datasetId || before.source_type !== "three_dgs" || !tenantMatches(session, before)) {
    throw new Error("We’ll have to reprocess the current tenant. 3DGS Dataset");
  }
  const parent = record(await client("/api/tasks/" + id(before.task_id)));
  if (projectId === null || Number(parent.project_id) !== projectId || !tenantMatches(session, parent)) {
    throw new Error("Dataset is not part of the current cloud collection project");
  }
  // This non-idempotent operation is never automatically replayed. The
  // platform reuses its saved source and owns dispatch and result replacement.
  const created = record(await client(`/api/datasets/${datasetId}/3dgs/rerun`, jsonPost({ quality })));
  const params = record(created.params);
  if (id(created.dataset_id) !== datasetId || created.job_type !== "3dgs_reconstruction"
    || !["pending", "running"].includes(String(created.status)) || params.quality !== quality
    || typeof params.contract_job_id !== "string" || !/^[A-Za-z0-9_.:-]{1,255}$/.test(params.contract_job_id)
    || count(params.training_steps) !== { fast: 8000, balanced: 15000, high: 30000 }[quality]) {
    throw new Error("The platform reprocesss responses inconsistent with requests. Please update mission confirmation status and do not repeat submissions");
  }
  return { id: id(created.id), dataset_id: datasetId, job_type: "3dgs_reconstruction",
    status: created.status as ProcessingRerun["status"],
    params: { contract_job_id: params.contract_job_id, quality, training_steps: Number(params.training_steps) } };
}

export async function platformDataset(session: Session, client: Client, datasetId: number): Promise<PlatformDataset> {
  const body = record(await client(`/api/datasets/${id(datasetId)}`));
  if (id(body.id) !== datasetId || body.source_type !== "three_dgs" || !tenantMatches(session, body)) throw new Error("Dataset attribution mismatch");
  const projectId = await findProject(session, client);
  const parent = record(await client(`/api/tasks/${id(body.task_id)}`));
  if (projectId === null || Number(parent.project_id) !== projectId || !tenantMatches(session, parent)) throw new Error("Dataset is not part of the current collection project");
  return loadDataset(session, client, body);
}

export async function platformRecaptureSummary(session: Session, client: Client, rootId: number): Promise<RecaptureSummary> {
  id(rootId);
  const body = record(await client(`/api/datasets/${rootId}/summary`));
  if (id(body.id) !== rootId || body.source_type !== "three_dgs" || body.recapture_root_dataset_id != null || !tenantMatches(session, body)) throw new Error("Auxiliary version does not belong to the current original task");
  if (!Array.isArray(body.three_dgs_recapture_records)) throw new Error("Platform does not return the list of catch-up versions");
  const seen = new Set<number>();
  const versions = body.three_dgs_recapture_records.map(value => {
    const row = record(value), datasetId = id(row.dataset_id);
    if (seen.has(datasetId) || typeof row.is_original !== "boolean" || !tenantMatches(session, row)) throw new Error("The backup version is invalid.");
    seen.add(datasetId);
    if (row.is_original ? datasetId !== rootId || row.recapture_root_dataset_id != null
      : datasetId === rootId || Number(row.recapture_root_dataset_id) !== rootId) throw new Error("Accompanying version does not match");
    const job = row.latest_job == null ? null : record(row.latest_job);
    return { dataset_id: datasetId, name: String(row.name ?? `Dataset ${datasetId}`), is_original: row.is_original,
      recapture_root_dataset_id: row.is_original ? null : rootId,
      latest_job: job ? { id: id(job.id), status: String(job.status ?? ""),
        lifecycle_status: typeof job.lifecycle_status === "string" ? job.lifecycle_status : null,
        progress: inRange(job.progress, 0, 100), stage: typeof job.stage === "string" ? job.stage : null,
        ...errorFields(job), error_message: null } : null };
  });
  if (!versions.some(row => row.is_original)) throw new Error("Version list missing original task");
  const effective = body.three_dgs_effective_dataset_id == null ? rootId : id(body.three_dgs_effective_dataset_id);
  if (!seen.has(effective)) throw new Error("The default preview version is not part of the current task");
  return { root_dataset_id: rootId, effective_dataset_id: effective, versions };
}

async function verifiedRecapture(session: Session, client: Client, rootId: number, childId: number) {
  id(rootId); id(childId);
  if (rootId === childId) throw new Error("Original job cannot be used for backup version operations");
  const summary = await platformRecaptureSummary(session, client, rootId);
  if (!summary.versions.some(row => row.dataset_id === childId && !row.is_original)) throw new Error("Auxiliary version does not belong to the current original task");
}

export async function platformCloneRecapture(session: Session, client: Client, rootId: number, childId: number,
  input: { name: string; request_id: string }): Promise<RecaptureClone> {
  const name = input.name.trim();
  if (!name || [...name].length > 300 || /[\\/]/.test(name)) throw new Error("Name cannot be empty, more than300Character or slash");
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(input.request_id)) throw new Error("This operation number is invalid");
  await verifiedRecapture(session, client, rootId, childId);
  const response = record(await client(`/api/datasets/${childId}/clone-as-new-3dgs`, jsonPost({ name, quality: "balanced", request_id: input.request_id })));
  if (response.accepted !== true || id(response.source_dataset_id) !== childId || id(response.new_dataset_id) === childId || Number(response.new_dataset_id) === rootId) throw new Error("The new data set returned by the platform is not consistent with the source. Please keep this operation number retrying");
  return { accepted: true, source_dataset_id: childId, new_dataset_id: id(response.new_dataset_id), processing_job_id: id(response.processing_job_id) };
}

export async function platformDeleteRecapture(session: Session, client: Client, rootId: number, childId: number): Promise<void> {
  await verifiedRecapture(session, client, rootId, childId);
  // Never substitute generic DELETE /datasets/{root}: only this child version.
  await client(`/api/datasets/${rootId}/3dgs-recaptures/${childId}`, { method: "DELETE" });
}
