import SparkMD5 from "spark-md5";

import {
  completeMultipart,
  getMultipartPartUrl,
  getMultipartStatus,
  platformUrl,
} from "./api";
import {
  hashNativeCapture,
  pauseNativeUpload,
  uploadNativeCaptureMultipart,
} from "./guidedCapture";
import type { SelectedVideo } from "./guidedCapture";
import type { DatasetReservation, Session } from "./types";

const PART_SIZE = Number(import.meta.env.VITE_MULTIPART_PART_SIZE_BYTES || 5 * 1024 * 1024);

// Only our same-origin cloud webpage has this authenticated relay. Native
// uploads and clients configured against the platform directly stay unchanged.
export function browserPartUploadUrl(session: Session, reservation: DatasetReservation, partNumber: number): string | null {
  if (typeof window === "undefined" || !window.location?.href) return null;
  const target = new URL(platformUrl(session.platformBaseUrl, `/api/files/${reservation.file_id}/parts/${partNumber}`), window.location.href);
  if (target.origin !== window.location.origin || !target.pathname.includes("/app/platform-api/api/files/")) return null;
  target.searchParams.set("upload_id", reservation.upload_id);
  return target.href;
}

export interface UploadProgress {
  sent: number;
  total: number;
  percent: number;
}

export async function md5Video(
  video: SelectedVideo,
  onProgress?: (percent: number) => void,
): Promise<string> {
  if (video.kind === "native") return hashNativeCapture(video.path, onProgress);
  const spark = new SparkMD5.ArrayBuffer();
  for (let offset = 0; offset < video.file.size; offset += PART_SIZE) {
    const chunk = await video.file.slice(offset, offset + PART_SIZE).arrayBuffer();
    spark.append(chunk);
    onProgress?.(Math.min(100, ((offset + chunk.byteLength) / video.file.size) * 100));
  }
  return spark.end();
}

export function uploadVideo(
  session: Session,
  reservation: DatasetReservation,
  video: SelectedVideo,
  onProgress: (progress: UploadProgress) => void,
): { promise: Promise<void>; abort: () => Promise<void> } {
  if (video.kind === "native") {
    return {
      promise: uploadNativeCaptureMultipart(
        session,
        reservation,
        video,
        PART_SIZE,
        onProgress,
      ),
      abort: pauseNativeUpload,
    };
  }

  const controller = new AbortController();
  const promise = (async () => {
    const status = await getMultipartStatus(session, reservation);
    const completed = new Map(
      (status.completed_parts ?? []).map((part) => [part.PartNumber, part.ETag]),
    );
    const totalParts = Math.ceil(video.file.size / PART_SIZE);
    let sent = 0;
    for (let partNumber = 1; partNumber <= totalParts; partNumber += 1) {
      const start = (partNumber - 1) * PART_SIZE;
      const end = Math.min(video.file.size, start + PART_SIZE);
      if (completed.has(partNumber)) {
        sent += end - start;
        onProgress({ sent, total: video.file.size, percent: sent * 100 / video.file.size });
        continue;
      }
      const relay = browserPartUploadUrl(session, reservation, partNumber);
      const part = relay ? null : await getMultipartPartUrl(session, reservation, partNumber);
      let lastError: unknown;
      for (let attempt = 0; attempt < 6; attempt += 1) {
        try {
          const response = await fetch(relay ?? part!.upload_url, {
            method: "PUT",
            headers: relay ? { Authorization: `Bearer ${session.token}`, "Content-Type": "application/octet-stream" } : part!.headers,
            body: video.file.slice(start, end),
            signal: controller.signal,
          });
          if (!response.ok) throw new Error(`Segment ${partNumber} Upload failed (${response.status})`);
          const etag = response.headers.get("ETag") || response.headers.get("etag");
          if (!etag) throw new Error("Object storage response missing ETagCheck it out. CORS Exposure Header Configuration");
          completed.set(partNumber, etag);
          sent += end - start;
          onProgress({ sent, total: video.file.size, percent: sent * 100 / video.file.size });
          lastError = undefined;
          break;
        } catch (error) {
          lastError = error;
          if (controller.signal.aborted || attempt === 5) break;
          await new Promise((resolve) => window.setTimeout(resolve, Math.min(30_000, 1_000 * 2 ** attempt)));
        }
      }
      if (lastError) throw lastError;
    }
    const parts = [...completed.entries()]
      .map(([PartNumber, ETag]) => ({ PartNumber, ETag }))
      .sort((left, right) => left.PartNumber - right.PartNumber);
    await completeMultipart(session, reservation, parts);
  })();
  return {
    promise,
    abort: async () => controller.abort(),
  };
}
