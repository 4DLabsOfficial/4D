import * as tus from "tus-js-client";

import { pauseNativeUpload, uploadNativeCapture } from "./guidedCapture";
import type { SelectedVideo } from "./guidedCapture";
import type { Session, UploadReservation } from "./types";

export interface UploadProgress {
  sent: number;
  total: number;
  percent: number;
}

export function uploadVideo(
  session: Session,
  reservation: UploadReservation,
  video: SelectedVideo,
  onProgress: (progress: UploadProgress) => void,
): { promise: Promise<void>; abort: () => Promise<void> } {
  if (video.kind === "native") {
    return {
      promise: uploadNativeCapture(session, reservation, video, onProgress),
      abort: pauseNativeUpload,
    };
  }
  const file = video.file;
  let upload: tus.Upload | null = null;
  let abortPromise: ((reason: Error) => void) | null = null;
  const promise = new Promise<void>((resolve, reject) => {
    abortPromise = reject;
    upload = new tus.Upload(file, {
      endpoint: reservation.tus_endpoint,
      retryDelays: [0, 1_000, 3_000, 5_000, 10_000, 30_000],
      chunkSize: 10 * 1024 * 1024,
      removeFingerprintOnSuccess: true,
      headers: { Authorization: `Bearer ${session.token}` },
      metadata: {
        ...reservation.tus_metadata,
        filename: file.name,
        filetype: file.type || "video/mp4",
      },
      onError: reject,
      onProgress: (sent, total) => {
        onProgress({ sent, total, percent: total ? (sent / total) * 100 : 0 });
      },
      onSuccess: () => resolve(),
    });
    upload.findPreviousUploads().then((previous) => {
      const expectedSuffix = `/${encodeURIComponent(reservation.id)}`;
      const matching = previous.find((candidate) => {
        if (!candidate.uploadUrl) return false;
        try {
          return new URL(candidate.uploadUrl).pathname.endsWith(expectedSuffix);
        } catch {
          return candidate.uploadUrl.split("?", 1)[0].endsWith(expectedSuffix);
        }
      });
      if (matching) upload?.resumeFromPreviousUpload(matching);
      upload?.start();
    }, reject);
  });
  return {
    promise,
    abort: async () => {
      await upload?.abort(false);
      abortPromise?.(new Error("Upload suspended. Click again to continue from breakpoint"));
    },
  };
}
