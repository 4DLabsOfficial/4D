import { Capacitor, CapacitorHttp } from "@capacitor/core";
import type { Job, JobDeleteResult, Orientation, RenderedImage, Session, UploadReservation } from "./types";

const TUS_ENDPOINT_OVERRIDE = (import.meta.env.VITE_TUS_ENDPOINT || "")
  .trim()
  .replace(/\/+$/, "");

interface ApiErrorBody {
  detail?: string;
}

interface UploadFileInfo {
  name: string;
  size: number;
  type: string;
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

async function parseError(response: Response): Promise<ApiError> {
  let message = `Request Failed (${response.status})`;
  try {
    const body = (await response.json()) as ApiErrorBody;
    if (body.detail) message = body.detail;
  } catch {
    // Keep the HTTP status fallback for non-JSON proxy errors.
  }
  return new ApiError(response.status, message);
}

function errorFromBody(status: number, body: unknown): ApiError {
  let message = `Request Failed (${status})`;
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as ApiErrorBody).detail;
    if (detail) message = detail;
  }
  return new ApiError(status, message);
}

/** Keep JSON control traffic native without monkey-patching TUS XHR. */
async function requestJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  if (!Capacitor.isNativePlatform()) {
    const response = await fetch(url, init);
    if (!response.ok) throw await parseError(response);
    return (await response.json()) as T;
  }

  const requestHeaders: Record<string, string> = {};
  new Headers(init.headers).forEach((value, key) => {
    requestHeaders[key] = value;
  });
  let data: unknown;
  if (init.body !== undefined && init.body !== null) {
    if (typeof init.body !== "string") throw new Error("Native API Request only supported JSON Request");
    data = JSON.parse(init.body) as unknown;
  }

  const response = await CapacitorHttp.request({
    url,
    method: init.method || "GET",
    headers: requestHeaders,
    data,
    connectTimeout: 30_000,
    readTimeout: 90_000,
  });
  if (response.status < 200 || response.status >= 300) {
    throw errorFromBody(response.status, response.data);
  }
  if (typeof response.data === "string") return JSON.parse(response.data) as T;
  return response.data as T;
}

export async function login(baseUrl: string, username: string, password: string): Promise<Session> {
  const normalized = normalizeBaseUrl(baseUrl);
  const body = await requestJson<{ access_token: string }>(`${normalized}/api/v1/auth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  return { baseUrl: normalized, token: body.access_token, username };
}

export async function apiRequest<T>(
  session: Session,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${session.token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return requestJson<T>(`${session.baseUrl}${path}`, { ...init, headers });
}

export async function createUpload(
  session: Session,
  file: UploadFileInfo,
): Promise<UploadReservation> {
  const reservation = await apiRequest<UploadReservation>(session, "/api/v1/uploads", {
    method: "POST",
    body: JSON.stringify({
      filename: file.name,
      size_bytes: file.size,
      content_type: file.type || "video/mp4",
    }),
  });
  if (!TUS_ENDPOINT_OVERRIDE) return reservation;
  return { ...reservation, tus_endpoint: `${TUS_ENDPOINT_OVERRIDE}/` };
}

export function completeUpload(session: Session, uploadId: string): Promise<UploadReservation> {
  return apiRequest(session, `/api/v1/uploads/${uploadId}/complete`, { method: "POST" });
}

export function getUpload(session: Session, uploadId: string): Promise<UploadReservation> {
  return apiRequest(session, `/api/v1/uploads/${uploadId}`);
}

export function createJob(
  session: Session,
  uploadId: string,
  orientation: Orientation,
  quality: "fast" | "balanced" | "high" = "balanced",
): Promise<Job> {
  return apiRequest(session, "/api/v1/jobs", {
    method: "POST",
    body: JSON.stringify({ upload_id: uploadId, orientation, quality }),
  });
}

export function listJobs(session: Session): Promise<Job[]> {
  return apiRequest<Job[]>(session, "/api/v1/admin/jobs").catch((error: unknown) => {
    // Keep the APK usable during a controlled backend rollback. Older servers
    // do not have the administrator monitor endpoint and can still show local jobs.
    if (error instanceof ApiError && error.status === 404) {
      return apiRequest<Job[]>(session, "/api/v1/jobs");
    }
    throw error;
  });
}

export function getJob(session: Session, jobId: string): Promise<Job> {
  return apiRequest(session, `/api/v1/jobs/${jobId}`);
}

export function cancelJob(session: Session, jobId: string): Promise<Job> {
  return apiRequest(session, `/api/v1/jobs/${jobId}/cancel`, { method: "POST" });
}

export function retryJob(session: Session, jobId: string): Promise<Job> {
  return apiRequest(session, `/api/v1/jobs/${jobId}/retry`, { method: "POST" });
}

export function deleteJobData(session: Session, jobId: string): Promise<JobDeleteResult> {
  return apiRequest(session, `/api/v1/jobs/${jobId}`, { method: "DELETE" });
}

export async function requestJobThumbnailUrl(session: Session, jobId: string): Promise<string> {
  const result = await apiRequest<{ url: string }>(
    session,
    `/api/v1/jobs/${jobId}/thumbnail/access`,
    { method: "POST" },
  );
  return result.url;
}

export function getRenderedImageCount(session: Session, jobId: string): Promise<{ count: number }> {
  return apiRequest(session, `/api/v1/jobs/${jobId}/rendered-images`);
}

export function getRenderedImage(session: Session, jobId: string, index: number): Promise<RenderedImage> {
  return apiRequest(session, `/api/v1/jobs/${jobId}/rendered-images/${index}`);
}

export async function requestArtifactUrl(session: Session, artifactId: string): Promise<string> {
  const result = await apiRequest<{ url: string }>(
    session,
    `/api/v1/artifacts/${artifactId}/access`,
    { method: "POST" },
  );
  return result.url;
}
