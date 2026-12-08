import type { Session } from "./types";

export const RECAPTURE_TEST = import.meta.env.VITE_RECAPTURE_TEST === "1";
export const RECAPTURE_PLATFORM = import.meta.env.VITE_RECAPTURE_PLATFORM === "1";
export const RECAPTURE_ENABLED = RECAPTURE_TEST || RECAPTURE_PLATFORM;
export const RECAPTURE_BASE = (import.meta.env.VITE_RECAPTURE_API_BASE_URL || "").replace(/\/+$/, "");
export interface RecaptureSource {
  source_id: string; name: string;
  /** Explicit server association only; never match a model by its display name. */
  dataset_id?: number; external_job_id?: string;
}
export interface RecaptureTarget { name: string; source_id?: string; dataset_id?: number; task_id?: number; loading?: boolean; reason?: string }
export interface RecaptureUploadSource {
  name: string; size: number; lastModified: number;
  slice: (start: number, end: number) => Blob | Promise<Blob>;
}
export interface RecaptureJob {
  job_id: string; source_id: string; filename: string;
  status: string; stage: string; progress: number;
  processing_seconds: number; queue_wait_seconds: number;
  registered_new_images?: number; registered_total_images?: number; gaussians?: number;
  derived_source_id?: string; error?: string; created_at: number;
}
interface Receipt { upload_id: string; bytes: number; received: number; complete: boolean; chunk_bytes?: number }

export async function recaptureRequest<T>(session: Session, path: string, init: RequestInit = {}): Promise<T> {
  if (!RECAPTURE_TEST || !RECAPTURE_BASE) throw new Error("No independent complementary testing service configured");
  if (!path.startsWith("/") || path.startsWith("//")) throw new Error("Invalid interface path");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${session.token}`);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  const response = await fetch(`${RECAPTURE_BASE}/api/v1/recapture${path}`, { ...init, headers });
  if (!response.ok) {
    let message = `Experimental interface request failed (${response.status})`;
    try { const body = await response.json(); if (typeof body.detail === "string") message = body.detail; } catch { /* no raw HTML/errors */ }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export function sourceForDataset(sources: RecaptureSource[], dataset: { dataset_id: number; external_job_id?: string | null }): RecaptureSource | undefined {
  const matches = sources.filter(row => row.dataset_id === dataset.dataset_id
    && (!row.external_job_id || row.external_job_id === dataset.external_job_id));
  // Multiple revisions must never silently target an arbitrary model.
  return matches.length === 1 ? matches[0] : undefined;
}

export async function uploadRecapture(session: Session, file: RecaptureUploadSource, onProgress: (percent: number) => void, signal: AbortSignal): Promise<string> {
  signal.throwIfAborted();
  const key = `recapture-upload-v1:${RECAPTURE_BASE}:${session.customerId}:${session.username}`;
  const identity = JSON.stringify([file.name, file.size, file.lastModified]);
  let receipt: Receipt | null = null;
  const previous = localStorage.getItem(key);
  if (previous) {
    try {
      const saved = JSON.parse(previous);
      if (saved.identity === identity) receipt = await recaptureRequest<Receipt>(session, `/uploads/${saved.upload_id}`, { signal });
    } catch { /* A stale upload may be replaced, but never a submitted job. */ }
  }
  if (!receipt) {
    receipt = await recaptureRequest<Receipt>(session, "/uploads", {
      method: "POST", body: JSON.stringify({ filename: file.name, bytes: file.size }), signal,
    });
    localStorage.setItem(key, JSON.stringify({ identity, upload_id: receipt.upload_id }));
  }
  const id = receipt.upload_id;
  let offset = receipt.received;
  onProgress(offset / file.size * 100);
  while (!receipt.complete && offset < file.size) {
    signal.throwIfAborted();
    const end = Math.min(file.size, offset + 5 * 1024 * 1024);
    let accepted = false;
    for (let attempt = 0; attempt < 4; attempt++) {
      try {
        const bytes = await file.slice(offset, end);
        signal.throwIfAborted();
        if (bytes.size !== end - offset) throw new Error("The material is not read fully. Please re-select the original file");
        const next = await recaptureRequest<{ received: number }>(session, `/uploads/${id}/chunks/${offset}`, {
          // Capacitor 8's actual convertBody supports File/base64 decoding,
          // but a plain Blob falls through to JSON. Only this <=5MiB chunk
          // crosses the native bridge; never encode the entire capture.
          method: "PUT", headers: { "Content-Type": "application/octet-stream" },
          body: new File([bytes], "chunk.bin", { type: "application/octet-stream" }), signal,
        });
        signal.throwIfAborted(); // Native patched fetch may finish one in-flight chunk despite abort.
        if (next.received < end || next.received > file.size) throw new Error("Upload progress verification failed");
        offset = next.received; accepted = true; break;
      } catch (error) {
        if (signal.aborted || attempt === 3) throw error;
        await new Promise(resolve => setTimeout(resolve, 500 * 2 ** attempt));
        const status = await recaptureRequest<Receipt>(session, `/uploads/${id}`, { signal });
        if (status.received >= end) { offset = status.received; accepted = true; break; }
      }
    }
    if (!accepted) throw new Error("Upload not completed, re-select the same file to continue uploading");
    onProgress(offset / file.size * 100);
  }
  signal.throwIfAborted();
  if (!receipt.complete) await recaptureRequest(session, `/uploads/${id}/complete`, { method: "POST", signal });
  signal.throwIfAborted();
  return id;
}

export function recaptureStage(value: string): string {
  return ({ queued: "Waiting for resources", selecting: "Picked by-censor.", checking: "Check the original model and add new material", verifying_source: "Verify original project", preparing: "Prepare original maps and cameras", extractingFrames: "We’ll sort out the photos.", extractingFeatures: "Extract New Features", matching: "Match the new perspective", reconstructing: "Register a new perspective", training: "Optimizing models", trainingSplats: "Training3DGSModel", exporting: "Check and save new models", completed: "We’re done.", failed: "Backup failed.", cancelling: "Stopping", cancelled: "Canceled", interrupted: "Interrupted" } as Record<string, string>)[value] || "Processing";
}
