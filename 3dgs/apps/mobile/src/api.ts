import type {
  DatasetReservation,
  CloudResultFile,
  MultipartStatus,
  PlatformDataset,
  PlatformTask,
  ProcessingStart,
  ProcessingRerun,
  Session,
  RecaptureSummary,
  RecaptureClone,
} from "./types";
import {
  createPlatformDataset,
  createPlatformTask,
  listPlatformDatasets,
  listPlatformTasks,
  startPlatformProcessing,
  resultFiles,
  deletePlatformDataset,
  rerunPlatformProcessing,
  platformDataset, platformRecaptureSummary, platformCloneRecapture, platformDeleteRecapture,
} from "./platformCompat";

interface ApiErrorBody {
  detail?: unknown;
  message?: string | string[];
  error?: string;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function normalizeBaseUrl(value: string): string {
  return value.trim().replace(/\/+$/, "");
}

function platformUrl(baseUrl: string, path: string): string {
  const normalized = normalizeBaseUrl(baseUrl);
  if (normalized.endsWith("/api") && path.startsWith("/api/")) {
    return `${normalized}${path.slice(4)}`;
  }
  return `${normalized}${path}`;
}

async function parseError(response: Response): Promise<ApiError> {
  let message = `Request Failed (${response.status})`;
  try {
    const body = (await response.json()) as ApiErrorBody;
    if (typeof body.message === "string") message = body.message;
    else if (Array.isArray(body.message)) message = body.message.join("; ");
    else if (typeof body.detail === "string") message = body.detail;
    else if (body.detail) message = JSON.stringify(body.detail);
    else if (typeof body.error === "string") message = body.error;
  } catch {
    // Keep the HTTP status fallback for non-JSON proxy errors.
  }
  return new ApiError(response.status, message);
}

function unwrapData<T>(body: unknown): T {
  if (body && typeof body === "object" && "data" in body) {
    return (body as { data: T }).data;
  }
  return body as T;
}

async function platformRequest<T>(
  session: Session,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${session.token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await fetch(platformUrl(session.platformBaseUrl, path), { ...init, headers });
  if (!response.ok) throw await parseError(response);
  if (response.status === 204) return undefined as T;
  const body = await response.json();
  if (body && typeof body === "object" && typeof body.code === "number" && body.code !== 0) {
    throw new ApiError(body.code >= 400 && body.code <= 599 ? body.code : 400, typeof body.message === "string" ? body.message : "Platform request failed");
  }
  return unwrapData<T>(body);
}

const modeRequests = new WeakMap<Session, Promise<void>>();

function client(session: Session) {
  return (path: string, init?: RequestInit): Promise<unknown> => platformRequest(session, path, init);
}

async function ensurePlatformSession(session: Session): Promise<void> {
  if (session.platformApiMode === "platform" && Number.isSafeInteger(session.customerId) && session.customerId! > 0) return;
  const previous = modeRequests.get(session);
  if (previous) return previous;
  const pending = (async (): Promise<void> => {
    // The 2026-10-09 contract uses generic platform APIs only. Validate old
    // persisted App-mode sessions here instead of probing nonexistent routes.
    // Authentication/permission/network errors must never select a fallback.
    const profile = await platformRequest<{ customer_id?: number; permissions?: unknown }>(session, "/api/auth/profile");
    const customerId = Number(profile.customer_id);
    if (!Number.isSafeInteger(customerId) || customerId <= 0) {
      throw new Error("Please log in with the tenant account number allocated by the platform and not with the inter-tenant administrator account");
    }
    session.customerId = customerId;
    session.platformApiMode = "platform";
    if (Array.isArray(profile.permissions) && profile.permissions.every(item => typeof item === "string")) {
      session.canUpdateFiles = profile.permissions.includes("files:update");
      session.canDeleteFiles = profile.permissions.includes("files:delete");
    }
  })();
  modeRequests.set(session, pending);
  try {
    await pending;
  } catch (error) {
    modeRequests.delete(session);
    throw error;
  }
}

export async function login(
  platformBaseUrl: string,
  username: string,
  password: string,
): Promise<Session> {
  const response = await fetch(platformUrl(platformBaseUrl, "/api/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) throw await parseError(response);
  const body = unwrapData<{ accessToken: string; refreshToken?: string }>(await response.json());
  if (!body.accessToken) throw new Error("Platform login response missing accessToken");
  const session: Session = {
    platformBaseUrl: normalizeBaseUrl(platformBaseUrl),
    token: body.accessToken,
    refreshToken: body.refreshToken,
    username,
  };
  await ensurePlatformSession(session);
  return session;
}

export async function logout(session: Session): Promise<void> {
  await platformRequest(session, "/api/auth/logout", { method: "POST" });
}

export async function createTask(
  session: Session,
  name: string,
  description = "Cell phone. 3DGS Scene Collection",
): Promise<PlatformTask> {
  await ensurePlatformSession(session);
  return createPlatformTask(session, client(session), name, description);
}

export async function listTasks(session: Session): Promise<PlatformTask[]> {
  await ensurePlatformSession(session);
  return listPlatformTasks(session, client(session));
}

export async function createDataset(
  session: Session,
  taskId: number,
  input: { name: string; fileName: string; fileSize: number; contentMd5: string;
    sourceFormat?: "video_mp4" | "image_zip" },
): Promise<DatasetReservation> {
  await ensurePlatformSession(session);
  return createPlatformDataset(session, client(session), taskId, input);
}

export async function listDatasets(
  session: Session,
  taskId?: number,
): Promise<PlatformDataset[]> {
  await ensurePlatformSession(session);
  return listPlatformDatasets(session, client(session), taskId);
}

export async function getPlatformRecaptureSource(session: Session, datasetId: number): Promise<{
  available: boolean; source_job_id?: string; dataset_id: number; reason?: string;
}> {
  if (!Number.isSafeInteger(datasetId) || datasetId <= 0) throw new Error("Invalid original data set number");
  await ensurePlatformSession(session);
  return platformRequest(session, `/api/datasets/${datasetId}/recapture-source`);
}

export async function startPlatformRecapture(session: Session, datasetId: number, source: {
  source_dataset_id: number; source_job_id: string; model_condition?: string; camera_relation?: string;
}): Promise<ProcessingStart> {
  if (!Number.isSafeInteger(datasetId) || datasetId <= 0 || !Number.isSafeInteger(source.source_dataset_id)
    || source.source_dataset_id <= 0 || datasetId === source.source_dataset_id
    || !/^[a-zA-Z0-9_-]{1,128}$/.test(source.source_job_id)
    || (source.model_condition !== undefined && !["good", "appearance", "geometry", "unsure"].includes(source.model_condition))
    || (source.camera_relation !== undefined && !["same", "different", "unsure"].includes(source.camera_relation))) throw new Error("Invalid by-election source or parameter");
  await ensurePlatformSession(session);
  return platformRequest(session, `/api/datasets/${datasetId}/3dgs-recapture`, {
    // Legacy fields stay fixed for the platform's existing request schema.
    // They no longer select a reconstruction/training strategy on A100.
    method: "POST", body: JSON.stringify({ source_dataset_id: source.source_dataset_id,
      source_job_id: source.source_job_id, model_condition: "good", camera_relation: "unsure", quality: "balanced" }),
  });
}

export async function rerunProcessing(
  session: Session,
  datasetId: number,
  quality: "fast" | "balanced" | "high" = "balanced",
): Promise<ProcessingRerun> {
  if (!Number.isSafeInteger(datasetId) || datasetId <= 0) throw new Error("Invalid data set number");
  if (!["fast", "balanced", "high"].includes(quality)) throw new Error("Invalid reconstruction quality.");
  await ensurePlatformSession(session);
  if (session.canUpdateFiles === false) throw new ApiError(403, "Current account does not have reprocessing permission");
  const controller = new AbortController();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timeout = setTimeout(() => {
      controller.abort();
      reject(new ApiError(408, "Reprocess the submission timeout, refresh the task confirmation status and do not repeat it"));
    }, 30_000);
  });
  try {
    return await Promise.race([rerunPlatformProcessing(session,
      (path, init = {}) => {
        controller.signal.throwIfAborted();
        return platformRequest(session, path, { ...init, signal: controller.signal });
      }, datasetId, quality), deadline]);
  } catch (error) {
    if (controller.signal.aborted) throw new ApiError(408, "Reprocess the submission timeout, refresh the task confirmation status and do not repeat it");
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

async function recaptureOperation<T>(session: Session, operation: (request: (path: string, init?: RequestInit) => Promise<unknown>) => Promise<T>): Promise<T> {
  await ensurePlatformSession(session);
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => { timer = setTimeout(() => {
    controller.abort(); reject(new ApiError(408, "Request timeout, refresh the status; the same operation number will be followed when creating a new data set retry"));
  }, 30_000); });
  try {
    return await Promise.race([operation((path, init = {}) => {
      controller.signal.throwIfAborted();
      return platformRequest(session, path, { ...init, signal: controller.signal });
    }), deadline]);
  } finally { clearTimeout(timer); }
}

export async function getCloudDataset(session: Session, datasetId: number): Promise<PlatformDataset> {
  return recaptureOperation(session, request => platformDataset(session, request, datasetId));
}

export async function getRecaptureSummary(session: Session, rootId: number): Promise<RecaptureSummary> {
  return recaptureOperation(session, request => platformRecaptureSummary(session, request, rootId));
}

export async function cloneRecaptureAsNew(session: Session, rootId: number, childId: number,
  input: { name: string; request_id: string }): Promise<RecaptureClone> {
  if (session.canUpdateFiles === false) throw new ApiError(403, "Current account does not have new processing permissions");
  return recaptureOperation(session, request => platformCloneRecapture(session, request, rootId, childId, input));
}

export async function deleteRecaptureVersion(session: Session, rootId: number, childId: number): Promise<void> {
  if (session.canDeleteFiles === false) throw new ApiError(403, "Current account does not have permission to delete");
  return recaptureOperation(session, request => platformDeleteRecapture(session, request, rootId, childId));
}

export async function deleteDataset(session: Session, datasetId: number): Promise<void> {
  if (!Number.isSafeInteger(datasetId) || datasetId <= 0) throw new Error("Invalid data set ID");
  await ensurePlatformSession(session);
  try {
    await deletePlatformDataset(session, client(session), datasetId);
  } catch (error) {
    // A completed deletion may be retried after a transport interruption.
    if (!(error instanceof ApiError) || error.status !== 404) throw error;
  }
  try {
    await platformRequest(session, `/api/datasets/${datasetId}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return;
    throw error;
  }
  throw new Error("Platform has not yet been deleted, please refresh or retry later");
}

export function getMultipartStatus(
  session: Session,
  reservation: DatasetReservation,
): Promise<MultipartStatus> {
  return platformRequest(
    session,
    `/api/files/${reservation.file_id}/upload-status?upload_id=${encodeURIComponent(reservation.upload_id)}`,
  );
}

export function getMultipartPartUrl(
  session: Session,
  reservation: DatasetReservation,
  partNumber: number,
): Promise<{ part_number: number; upload_url: string; headers?: Record<string, string> }> {
  return platformRequest(session, "/api/files/multipart-part-url", {
    method: "POST",
    body: JSON.stringify({
      file_id: reservation.file_id,
      upload_id: reservation.upload_id,
      part_number: partNumber,
    }),
  });
}

export function completeMultipart(
  session: Session,
  reservation: DatasetReservation,
  parts: Array<{ PartNumber: number; ETag: string }>,
): Promise<unknown> {
  return platformRequest(session, "/api/files/multipart-complete", {
    method: "POST",
    body: JSON.stringify({
      file_id: reservation.file_id,
      upload_id: reservation.upload_id,
      parts,
    }),
  });
}

export function getFileDownload(
  session: Session,
  fileId: number,
): Promise<{ url: string; expires_at?: string }> {
  return platformRequest(session, `/api/files/${fileId}/download`);
}

// Preserve the upload client contract; files/download also serves PLY/SOG/MP4.
export const getVideoDownload = getFileDownload;

export async function getDatasetResultFiles(session: Session, datasetId: number): Promise<CloudResultFile[]> {
  const body = await platformRequest<unknown>(session, `/api/files?dataset_id=${datasetId}`);
  return resultFiles(body, datasetId);
}

export async function startProcessing(
  session: Session,
  datasetId: number,
  quality: "fast" | "balanced" | "high" = "balanced",
): Promise<ProcessingStart> {
  // Quality is just an existing request parameter, not a separate registration
  // or an App-to-A100 dispatch. Keep the platform as the sole dispatcher.
  if (!["fast", "balanced", "high"].includes(quality)) throw new Error("Invalid reconstruction quality.");
  await ensurePlatformSession(session);
  return startPlatformProcessing(session, client(session), datasetId, quality);
}

export { platformUrl };
