import { Capacitor, registerPlugin } from "@capacitor/core";
import type { PluginListenerHandle } from "@capacitor/core";

import type { DatasetReservation, Session } from "./types";

export type CaptureGuideMode = "wall_sweep" | "multi_height";

interface GuidedCaptureResult {
  guidanceEngine?: string;
  videoSource?: string;
  gallerySaved?: boolean;
  cancelled: boolean;
  unsupported: boolean;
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

export interface VideoFrameProgress {
  phase: "scoring" | "exporting";
  percent: number;
}

export interface PreparedVideoFrames {
  input: NativeVideoSource;
  selected: number;
  candidates: number;
  scoringSeconds: number;
  exportSeconds: number;
}

interface GuidedCapturePlugin {
  startCapture(options?: { guideMode: CaptureGuideMode }): Promise<GuidedCaptureResult>;
  selectVideo(): Promise<GuidedCaptureResult>;
  selectImages(options?: { minImages?: number; maxImages?: number; jpegPngOnly?: boolean }): Promise<GuidedCaptureResult>;
  selectImageArchive(): Promise<GuidedCaptureResult>;
  prepareVideoFrames(options: { path: string; minImages: number }): Promise<GuidedCaptureResult & {
    frameCount?: number; candidateCount?: number; scoringSeconds?: number; exportSeconds?: number;
  }>;
  cancelVideoFrames(): Promise<void>;
  addListener(eventName: "videoFrameProgress", listener: (event: VideoFrameProgress) => void): Promise<PluginListenerHandle>;
  addListener(eventName: "imagePackProgress", listener: (event: { percent: number }) => void): Promise<PluginListenerHandle>;
  hashCapture(options: { path: string }): Promise<{ md5: string; size: number }>;
  readCaptureChunk(options: { path: string; offset: number; length: number }): Promise<{ base64: string; bytes: number }>;
  uploadCaptureMultipart(options: {
    path: string;
    platformBaseUrl: string;
    token: string;
    fileId: number;
    uploadId: string;
    partSize: number;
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

export function nativeFrameStageAvailable(): boolean {
  const platform = Capacitor.getPlatform();
  return ((platform === "ios" && import.meta.env.VITE_IOS_LOCAL_FRAME_STAGE === "true")
    || (platform === "android" && import.meta.env.VITE_ANDROID_LOCAL_FRAME_STAGE === "true"))
    && guidedCapturePluginRegistered();
}

export function captureGuideChoiceAvailable(): boolean {
  return nativeFrameStageAvailable();
}

export async function prepareNativeVideoFrames(video: NativeVideoSource, minImages: number,
  onProgress: (event: VideoFrameProgress) => void): Promise<PreparedVideoFrames | null> {
  if (!nativeFrameStageAvailable()) throw new Error("On-device frame selection is not enabled in this build.");
  const listener = await GuidedCapture.addListener("videoFrameProgress", onProgress);
  try {
    const result = await GuidedCapture.prepareVideoFrames({ path: video.path, minImages });
    if (result.cancelled) return null;
    const { path, size, frameCount, candidateCount, scoringSeconds, exportSeconds, lastModified } = result;
    if (!path || path === video.path || !path.toLowerCase().endsWith(".zip") || !size || size <= 0 ||
      !frameCount || !Number.isSafeInteger(frameCount) || frameCount < minImages || frameCount > 1200 ||
      !candidateCount || !Number.isSafeInteger(candidateCount) || candidateCount < frameCount ||
      scoringSeconds === undefined || !Number.isFinite(scoringSeconds) || scoringSeconds < 0 ||
      exportSeconds === undefined || !Number.isFinite(exportSeconds) || exportSeconds < 0) {
      if (path && path !== video.path && path.toLowerCase().endsWith(".zip")) await deleteNativeCapture(path);
      throw new Error("No valid frame archive was created.");
    }
    return {
      input: { ...video, path, size, lastModified: lastModified ?? Date.now(),
        name: `${video.name.replace(/\.[^.]+$/, "").slice(0, 160)}-frames.zip`, type: "application/zip",
        previewUrl: "", guided: false },
      selected: frameCount, candidates: candidateCount, scoringSeconds, exportSeconds,
    };
  } finally { await listener.remove().catch(() => {}); }
}

export async function cancelNativeVideoFrames(): Promise<void> {
  await GuidedCapture.cancelVideoFrames();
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

export async function startGuidedCapture(mode?: CaptureGuideMode): Promise<GuidedCaptureOutcome> {
  if (!guidedCapturePluginRegistered()) {
    throw new Error(
      "The primary guidance component is not loaded. Please install the full application and restart it once it is completely closed.",
    );
  }
  const result = mode && captureGuideChoiceAvailable()
    ? await GuidedCapture.startCapture({ guideMode: mode }) : await GuidedCapture.startCapture();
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
  imageOptions?: { minImages?: number; maxImages?: number; jpegPngOnly?: boolean },
): Promise<GuidedCaptureOutcome> {
  if (!guidedCapturePluginRegistered()) {
    return { status: "unsupported", reason: "Raw selection component not loaded" };
  }
  const listener = source === "images" && onPackProgress
    ? await GuidedCapture.addListener("imagePackProgress", event => onPackProgress(event.percent)) : null;
  let result: GuidedCaptureResult;
  try {
    result = source === "images" ? await GuidedCapture.selectImages(imageOptions)
      : source === "archive" ? await GuidedCapture.selectImageArchive() : await GuidedCapture.selectVideo();
  } finally { await listener?.remove(); }
  if (result.cancelled) return { status: "cancelled" };
  if (!result.path || !result.filename || !result.size) throw new Error("No valid material file read");
  return {
    status: "captured",
    video: {
      kind: "native",
      path: result.path,
      name: result.filename,
      size: result.size,
      type: source === "video" ? result.contentType || "video/mp4" : "application/zip",
      lastModified: result.lastModified || 0,
      previewUrl: Capacitor.convertFileSrc(`file://${result.path}`),
      durationMs: 0,
      coverage: 0,
      effectiveViews: 0,
      guided: false,
    },
  };
}

export async function hashNativeCapture(
  path: string,
  onProgress?: (percent: number) => void,
): Promise<string> {
  onProgress?.(1);
  const result = await GuidedCapture.hashCapture({ path });
  onProgress?.(100);
  return result.md5;
}

export async function uploadNativeCaptureMultipart(
  session: Session,
  reservation: DatasetReservation,
  video: NativeVideoSource,
  partSize: number,
  onProgress: (progress: NativeUploadProgress) => void,
): Promise<void> {
  const listener = await GuidedCapture.addListener("uploadProgress", onProgress);
  try {
    await GuidedCapture.uploadCaptureMultipart({
      path: video.path,
      platformBaseUrl: session.platformBaseUrl,
      token: session.token,
      fileId: reservation.file_id,
      uploadId: reservation.upload_id,
      partSize,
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

/** Only a bounded capture-cache segment crosses the bridge, never a full video. */
export async function readNativeCaptureChunk(path: string, offset: number, length: number): Promise<Blob> {
  if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(length) || length < 1 || length > 5 * 1024 * 1024) {
    throw new Error("Ineffectual replicas");
  }
  const chunk = await GuidedCapture.readCaptureChunk({ path, offset, length });
  if (chunk.bytes !== length) throw new Error("The material is not read fully. Please re-select the original file");
  const text = atob(chunk.base64);
  if (text.length !== length) throw new Error("Failed to decode material");
  const bytes = Uint8Array.from(text, char => char.charCodeAt(0));
  return new Blob([bytes], { type: "application/octet-stream" });
}
