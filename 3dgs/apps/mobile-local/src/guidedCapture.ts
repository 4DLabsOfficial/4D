import { Capacitor, registerPlugin } from "@capacitor/core";
import type { PluginListenerHandle } from "@capacitor/core";

import type { Session, UploadReservation } from "./types";

interface GuidedCaptureResult {
  guidanceEngine?: string;
  videoSource?: string;
  gallerySaved?: boolean;
  cancelled: boolean;
  unsupported?: boolean;
  reason?: string;
  path?: string;
  filename?: string;
  size?: number;
  durationMs?: number;
  coverage?: number;
  effectiveViews?: number;
  contentType?: string;
  lastModified?: number;
}

interface NativeUploadProgress {
  sent: number;
  total: number;
  percent: number;
}

interface GuidedCapturePlugin {
  startCapture(): Promise<GuidedCaptureResult>;
  selectVideo(): Promise<GuidedCaptureResult>;
  selectImages(): Promise<GuidedCaptureResult>;
  selectImageArchive(): Promise<GuidedCaptureResult>;
  addListener(eventName: "imagePackProgress", listener: (event: { percent: number }) => void): Promise<PluginListenerHandle>;
  uploadCapture(options: {
    path: string;
    endpoint: string;
    token: string;
    uploadId: string;
    filename: string;
    contentType: string;
  }): Promise<{ sent: number; total: number }>;
  pauseUpload(): Promise<void>;
  deleteCapture(options: { path: string }): Promise<{ deleted: boolean }>;
  addListener(
    eventName: "uploadProgress",
    listener: (event: NativeUploadProgress) => void,
  ): Promise<PluginListenerHandle>;
}

export interface BrowserVideoSource {
  kind: "browser";
  file: File;
  name: string;
  size: number;
  type: string;
  lastModified: number;
  previewUrl: string;
}

export interface NativeVideoSource {
  guidanceEngine?: string;
  videoSource?: string;
  gallerySaved?: boolean;
  kind: "native";
  path: string;
  name: string;
  size: number;
  type: string;
  lastModified: number;
  previewUrl: string;
  durationMs: number;
  coverage: number;
  effectiveViews: number;
  guided: boolean;
}

export type SelectedVideo = BrowserVideoSource | NativeVideoSource;
export type GuidedCaptureOutcome =
  | { status: "captured"; video: NativeVideoSource }
  | { status: "cancelled" }
  | { status: "unsupported"; reason: string };

const GuidedCapture = registerPlugin<GuidedCapturePlugin>("GuidedCapture");

export function guidedCaptureHostAvailable(): boolean {
  return Capacitor.getPlatform() === "android" || Capacitor.getPlatform() === "ios"
    || (typeof navigator !== "undefined" && /Android/i.test(navigator.userAgent));
}

export function guidedCapturePluginRegistered(): boolean {
  return guidedCaptureHostAvailable() && Capacitor.isPluginAvailable("GuidedCapture");
}

export function browserVideoSource(file: File): BrowserVideoSource {
  return {
    kind: "browser",
    file,
    name: file.name,
    size: file.size,
    type: file.name.toLowerCase().endsWith(".zip") ? "application/zip" : file.type || "video/mp4",
    lastModified: file.lastModified,
    previewUrl: URL.createObjectURL(file),
  };
}

export function releaseVideoSource(video: SelectedVideo | null): void {
  if (video?.kind === "browser") URL.revokeObjectURL(video.previewUrl);
}

export async function startGuidedCapture(): Promise<GuidedCaptureOutcome> {
  if (!guidedCapturePluginRegistered()) {
    throw new Error(
      "The primary guidance component is not loaded. Please install the full application and restart it once it is completely closed.",
    );
  }
  const result = await GuidedCapture.startCapture();
  if (result.cancelled) {
    return result.unsupported
      ? { status: "unsupported", reason: result.reason || "The current cell phone does not support space-covered guidance" }
      : { status: "cancelled" };
  }
  if (!result.path || !result.filename || !result.size) {
    throw new Error("Photography completed, but no valid video files returned");
  }
  return {
    status: "captured",
    video: {
      kind: "native",
      path: result.path,
      name: result.filename,
      size: result.size,
      type: result.contentType || "video/mp4",
      lastModified: Date.now(),
      previewUrl: Capacitor.convertFileSrc(`file://${result.path}`),
      durationMs: result.durationMs || 0,
      coverage: result.coverage || 0,
      effectiveViews: result.effectiveViews || 0,
      guided: true,
      guidanceEngine: result.guidanceEngine,
      videoSource: result.videoSource,
      gallerySaved: result.gallerySaved,
    },
  };
}

export async function selectNativeVideo(
  source: "video" | "images" | "archive" = "video",
  onPackProgress?: (percent: number) => void,
): Promise<GuidedCaptureOutcome> {
  if (!guidedCapturePluginRegistered()) {
    return { status: "unsupported", reason: "Original video selection component not loaded" };
  }
  const listener = source === "images" && onPackProgress
    ? await GuidedCapture.addListener("imagePackProgress", event => onPackProgress(event.percent)) : null;
  let result: GuidedCaptureResult;
  try {
    result = source === "images" ? await GuidedCapture.selectImages()
      : source === "archive" ? await GuidedCapture.selectImageArchive() : await GuidedCapture.selectVideo();
  } finally { await listener?.remove(); }
  if (result.cancelled) return { status: "cancelled" };
  if (!result.path || !result.filename || !result.size) {
    throw new Error("No valid video file read");
  }
  return {
    status: "captured",
    video: {
      kind: "native",
      path: result.path,
      name: result.filename,
      size: result.size,
      type: result.contentType || (source === "video" ? "video/mp4" : "application/zip"),
      lastModified: result.lastModified || 0,
      previewUrl: Capacitor.convertFileSrc(`file://${result.path}`),
      durationMs: 0,
      coverage: 0,
      effectiveViews: 0,
      guided: false,
    },
  };
}

export async function uploadNativeCapture(
  session: Session,
  reservation: UploadReservation,
  video: NativeVideoSource,
  onProgress: (progress: NativeUploadProgress) => void,
): Promise<void> {
  const listener = await GuidedCapture.addListener("uploadProgress", onProgress);
  try {
    await GuidedCapture.uploadCapture({
      path: video.path,
      endpoint: reservation.tus_endpoint,
      token: session.token,
      uploadId: reservation.id,
      filename: video.name,
      contentType: video.type,
    });
  } finally {
    await listener.remove();
  }
}

export async function pauseNativeUpload(): Promise<void> {
  await GuidedCapture.pauseUpload();
}

export async function deleteNativeCapture(path: string): Promise<void> {
  if (!guidedCapturePluginRegistered()) return;
  try {
    await GuidedCapture.deleteCapture({ path });
  } catch {
    // Cache cleanup is best effort; upload/job state remains authoritative.
  }
}
