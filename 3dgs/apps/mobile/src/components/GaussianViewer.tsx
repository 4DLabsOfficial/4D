import { Suspense, useCallback, useEffect, useState } from "react";
import { Application, Entity } from "@playcanvas/react";
import { Camera, GSplat, Script } from "@playcanvas/react/components";
import { useSplat } from "@playcanvas/react/hooks";
import { CameraControls } from "playcanvas/scripts/esm/camera-controls.mjs";

interface DownloadProgress {
  loadedBytes: number;
  totalBytes: number;
  percent: number;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = units[0];
  for (let index = 1; value >= 1024 && index < units.length; index += 1) {
    value /= 1024;
    unit = units[index];
  }
  return `${value.toFixed(value >= 100 ? 0 : 1)} ${unit}`;
}

function Scene({
  url,
  filename,
  totalBytes,
  onProgress,
  onReady,
  onError,
}: {
  url: string;
  filename: string;
  totalBytes: number;
  onProgress: (progress: DownloadProgress) => void;
  onReady: () => void;
  onError: (message: string) => void;
}) {
  const { asset, error, subscribe } = useSplat(url, { file: { filename } });

  useEffect(() => subscribe((meta) => {
    const percent = Math.min(100, Math.max(0, Number(meta.progress ?? 0) * 100));
    const reportedTotal = Number(meta.totalRequired ?? 0);
    const effectiveTotal = reportedTotal > 0 ? reportedTotal : totalBytes;
    const reportedLoaded = Number(meta.totalReceived ?? 0);
    const loadedBytes = reportedLoaded > 0
      ? reportedLoaded
      : effectiveTotal * (percent / 100);
    onProgress({ loadedBytes, totalBytes: effectiveTotal, percent });
  }), [onProgress, subscribe, totalBytes]);

  useEffect(() => {
    if (asset) onReady();
  }, [asset, onReady]);

  useEffect(() => {
    if (error) onError(error);
  }, [error, onError]);

  if (!asset) return null;
  return (
    <>
      <Entity name="Camera" position={[0, 0, 3]}>
        <Camera clearColor="#07110f" fov={52} nearClip={0.01} farClip={10_000} />
        <Script script={CameraControls} attributes={{ inertiaFactor: 0.12 }} />
      </Entity>
      <Entity name="Gaussian model" rotation={[0, 0, 180]}>
        <GSplat asset={asset} unified />
      </Entity>
    </>
  );
}

export function GaussianViewer({
  url,
  filename = "model.sog",
  totalBytes,
  onRetry,
}: {
  url: string;
  filename?: string;
  totalBytes: number;
  onRetry: () => void;
}) {
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<DownloadProgress>({
    loadedBytes: 0,
    totalBytes,
    percent: 0,
  });

  const onProgress = useCallback((next: DownloadProgress) => setProgress(next), []);
  const onReady = useCallback(() => {
    setProgress((current) => ({
      loadedBytes: current.totalBytes || totalBytes,
      totalBytes: current.totalBytes || totalBytes,
      percent: 100,
    }));
    setReady(true);
  }, [totalBytes]);
  const onError = useCallback((message: string) => setError(message), []);

  useEffect(() => {
    setReady(false);
    setError(null);
    setProgress({ loadedBytes: 0, totalBytes, percent: 0 });
  }, [totalBytes, url]);

  return (
    <div className="gaussian-viewer">
      <Application graphicsDeviceOptions={{ antialias: false }}>
        <Suspense fallback={null}>
          <Scene
            url={url}
            filename={filename}
            totalBytes={totalBytes}
            onProgress={onProgress}
            onReady={onReady}
            onError={onError}
          />
        </Suspense>
      </Application>
      {!ready && !error && (
        <div className="viewer-download">
          <span className="download-spinner" />
          <b>{progress.percent >= 100 ? "Parsing Models…" : `Downloading models ${Math.round(progress.percent)}%`}</b>
          <progress aria-label="Download progress of models" max={100} value={progress.percent} />
          <small>{formatBytes(progress.loadedBytes)} / {formatBytes(progress.totalBytes)}</small>
        </div>
      )}
      {error && (
        <div className="viewer-download error-message">
          <b>Model Download Interrupted</b>
          <small>{error}</small>
          <button type="button" className="viewer-retry-button" onClick={onRetry}>Redownload</button>
        </div>
      )}
      <div className="viewer-hint">A single-mean rotation. · Double-finger horizontal and zoom</div>
    </div>
  );
}
