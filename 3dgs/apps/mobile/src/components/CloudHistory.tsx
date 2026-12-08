import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Box, Camera, ChevronRight, CircleAlert, Download, History, LoaderCircle, Play, RefreshCw, RotateCcw, Trash2, X } from "lucide-react";
import { ApiError, deleteDataset, getDatasetResultFiles, getFileDownload, rerunProcessing } from "../api";
import { canRerunDataset } from "../rerun";
import { openCloudDownload, requestCloudModel, requestCloudThumbnail } from "../cloudMedia";
import type { ModelDownloadProgress } from "../cloudMedia";
import type { CloudResultFile, PlatformDataset, ProcessingRerun, Session } from "../types";
import { formatDuration, ProcessingTimeSummary, ReconstructionSummary } from "./ReconstructionSummary";
import { JobProgressBar, JobProgressDetail, measuredProgress, stageLabel } from "./JobProgress";
import { RecaptureVersions } from "./RecaptureVersions";
import { englishUserMessage as errorText } from "../userMessage";

const GaussianViewer = lazy(() => import("./GaussianViewer").then((module) => ({ default: module.GaussianViewer })));
function progressStatus(dataset: PlatformDataset): string {
  const accepted = dataset.stage === "queued" && dataset.external_job_id && measuredProgress(dataset.progress) !== null;
  return dataset.processing_status === "pending" && !dataset.source_video_uploaded && !accepted
    ? "awaiting_upload" : dataset.processing_status;
}
function label(dataset: PlatformDataset): string {
  return stageLabel(progressStatus(dataset), dataset.timing?.current_phase?.stage ?? dataset.stage, dataset.timing?.current_phase?.label ?? dataset.stage_label);
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(date);
}

function CloudThumbnail({ session, dataset }: { session: Session; dataset: PlatformDataset }) {
  const containerRef = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false);
  const [media, setMedia] = useState<{ url: string; video: boolean } | null>(null);
  const [failed, setFailed] = useState(false);
  const thumbnailId = dataset.files?.find((file) => file.kind === "source_thumbnail")?.file_id;
  const sourceId = dataset.files?.find((file) => file.kind === "source_video")?.file_id;
  const previewId = dataset.source_format === "image_zip"
    ? dataset.files?.find((file) => file.kind === "preview_video")?.file_id : undefined;
  const coverUrl = dataset.cover_url;

  useEffect(() => {
    if (!containerRef.current || typeof IntersectionObserver === "undefined") { setVisible(true); return; }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) { setVisible(true); observer.disconnect(); }
    }, { rootMargin: "160px" });
    observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setMedia(null);
    setFailed(false);
    const load = async () => {
      if (coverUrl) { if (!cancelled) setMedia({ url: coverUrl, video: false }); return; }
      const files = dataset.files ?? await getDatasetResultFiles(session, dataset.dataset_id);
      const thumbnail = files.find((file) => file.kind === "source_thumbnail");
      const source = files.find((file) => file.kind === "source_video")
        ?? (dataset.source_format === "image_zip" ? files.find((file) => file.kind === "preview_video") : undefined);
      const file = thumbnail ?? source;
      if (!file) throw new Error("No material cover entered");
      const next = await requestCloudThumbnail(session, file, dataset.processing_job_id ?? undefined);
      if (!cancelled) setMedia(next);
    };
    void load().catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
    // New list objects on polling must not renew the URL or reload this video.
  }, [coverUrl, dataset.dataset_id, dataset.processing_job_id, dataset.source_format, session, sourceId, previewId, thumbnailId, visible]);

  return (
    <span ref={containerRef} className={`job-thumbnail${failed ? " failed" : ""}`}>
      {!failed && media && (media.video ? (
        // A paused first frame is usable even when OBS disallows canvas CORS.
        // Metadata/range reads avoid downloading the entire source movie.
        <video className="source-thumbnail-video" src={media.url} muted playsInline preload="metadata" aria-label="Enter material preview"
          onLoadedMetadata={(event) => { const video = event.currentTarget; video.currentTime = Math.min(0.1, Number.isFinite(video.duration) ? video.duration / 2 : 0.1); }}
          onError={() => setFailed(true)} />
      ) : <img src={media.url} alt="Enter material preview" loading="lazy" onError={() => setFailed(true)} />)}
      {!media && !failed && <LoaderCircle className="spin" size={17} />}
    </span>
  );
}

export function CloudHistory({ session, datasets, loading, onRefresh, onOpen, onDeleted, onRerun, onSessionExpired, onRecapture, onCloned, onRecaptureDeleted, onVersionUpdated }: {
  session: Session;
  datasets: PlatformDataset[];
  loading: boolean;
  onRefresh: () => void;
  onOpen: (dataset: PlatformDataset) => void;
  onDeleted: (datasetId: number) => void;
  onRerun: (dataset: PlatformDataset, job?: ProcessingRerun) => void;
  onSessionExpired: () => void;
  onRecapture?: (dataset: PlatformDataset) => void;
  onCloned: (dataset: PlatformDataset) => void;
  onRecaptureDeleted: (root: PlatformDataset, datasetId: number) => void;
  onVersionUpdated: (dataset: PlatformDataset) => void;
}) {
  const deleteDialogRef = useRef<HTMLDialogElement>(null);
  const deletingRef = useRef(false);
  const [deleteTarget, setDeleteTarget] = useState<PlatformDataset | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const rerunDialogRef = useRef<HTMLDialogElement>(null);
  const rerunningRef = useRef(false);
  const [rerunTarget, setRerunTarget] = useState<PlatformDataset | null>(null);
  const [rerunning, setRerunning] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [deniedReruns, setDeniedReruns] = useState<Set<number>>(() => new Set());
  const supportsDelete = session.platformApiMode === "platform" && Number.isSafeInteger(session.customerId) && Number(session.customerId) > 0;
  useEffect(() => {
    const dialog = deleteDialogRef.current;
    if (deleteTarget && dialog) {
      if (!dialog.open) dialog.showModal();
      dialog.querySelector<HTMLButtonElement>(".cloud-delete-cancel")?.focus();
    } else dialog?.close();
  }, [deleteTarget]);
  useEffect(() => {
    const dialog = rerunDialogRef.current;
    if (rerunTarget && dialog) {
      if (!dialog.open) dialog.showModal();
      dialog.querySelector<HTMLButtonElement>(".cloud-rerun-cancel")?.focus();
    } else dialog?.close();
  }, [rerunTarget]);
  const confirmRerun = async () => {
    if (!rerunTarget || rerunningRef.current || deletingRef.current) return;
    rerunningRef.current = true;
    setRerunning(true); setRerunError(null); setNotice(null);
    try {
      const job = await rerunProcessing(session, rerunTarget.dataset_id, "balanced");
      onRerun(rerunTarget, job);
      setRerunTarget(null);
      setNotice("A reprocession has been submitted, and please see the progress of the new assignment.");
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) {
        onSessionExpired();
      } else if (caught instanceof ApiError && caught.status === 409) {
        onRerun(rerunTarget);
        setRerunTarget(null);
        setNotice("The data set has been re-established and is being updated.");
      } else if (caught instanceof ApiError && caught.status === 404) {
        setRerunTarget(null);
        setNotice("This data set does not exist. Please refresh the task list.");
        onRefresh();
      } else {
        if (caught instanceof ApiError && caught.status === 403) {
          setDeniedReruns(current => new Set(current).add(rerunTarget.dataset_id));
        }
        setRerunError(errorText(caught));
      }
    } finally {
      rerunningRef.current = false;
      setRerunning(false);
    }
  };
  const confirmDelete = async () => {
    if (!deleteTarget || deletingRef.current) return;
    const datasetId = deleteTarget.dataset_id;
    deletingRef.current = true;
    setDeleting(true); setDeleteError(null);
    try {
      await deleteDataset(session, datasetId);
      onDeleted(datasetId);
      setDeleteTarget(null);
    } catch (caught) {
      setDeleteError(errorText(caught));
    } finally {
      deletingRef.current = false;
      setDeleting(false);
    }
  };
  return (
    <section className="jobs-panel">
      <div className="section-heading jobs-heading"><div><p>Rebuild Record</p><span>The server will continue after departure from the application.</span></div><button onClick={onRefresh} aria-label="Refresh"><RefreshCw className={loading ? "spin" : ""} size={19} /></button></div>
      {notice && <p className="inline-notice" role="status">{notice}</p>}
      {datasets.length === 0 ? <div className="empty-state"><History size={30} /><b>There’s no reconstruction mission yet.</b><span>The video or photo set will be shown here when submitted</span></div> : (
        <div className="job-list">{datasets.map((dataset) => {
          const complete = dataset.processing_status === "success";
          const active = ["pending", "processing", "awaiting_upload"].includes(dataset.processing_status);
          const progress = measuredProgress(dataset.progress);
          const statusText = complete ? "Completed" : dataset.processing_status === "cancelled" ? "Canceled" : dataset.processing_status === "failed" ? "Failed"
            : progress !== null ? `${Math.round(progress)}%` : dataset.processing_status === "processing" ? "Processing" : "Waiting";
          return <article className="job-card" key={dataset.dataset_id} data-dataset-id={dataset.dataset_id} data-status={dataset.processing_status}>
            <button className={`job-card-open${complete || active ? "" : " without-media"}`} onClick={() => onOpen(dataset)}>
              {complete && <CloudThumbnail session={session} dataset={dataset} />}
              {active && <span className="job-icon"><LoaderCircle className="spin" size={21} /></span>}
              <span className="job-copy">
                <span><b>{dataset.latest_recapture ? "Original Results · " : ""}{label(dataset)}</b><time title={dataset.display_time_kind === "completed" ? "Completion of current round" : dataset.display_time_kind === "processing" ? "Present round of submissions" : "Upload Time"}>
                  {dataset.display_time_kind === "completed" ? "Completed on " : dataset.display_time_kind === "processing" ? "Submitted at " : "Uploaded at "}
                  {formatDate(dataset.display_at ?? dataset.created_at)}
                </time></span>
                <small>{dataset.files?.find((file) => file.kind === "source_video" || file.kind === "source_images_archive")?.file_name ?? dataset.name}</small>
                <small>Clouds · Dataset {dataset.dataset_id}{dataset.gpu_index != null ? ` · A100 GPU ${dataset.gpu_index}` : ""}</small>
                <small className="job-id">Task number {dataset.external_job_id ?? dataset.dataset_id}</small>
                {dataset.processing_seconds != null && <small>Actual processing {formatDuration(dataset.processing_seconds)}</small>}
                {active && <JobProgressBar value={progress} />}
              </span>
              <span className="job-percent">{statusText}</span><ChevronRight size={18} />
            </button>
            {!dataset.recapture_root_dataset_id && <RecaptureVersions session={session} root={dataset} onOpen={onOpen}
              onCloned={onCloned} onRemoved={onRecaptureDeleted} onUpdated={onVersionUpdated} onSessionExpired={onSessionExpired}/>}
            {dataset.recapture_lookup_error && <p className="inline-notice">The latest recapitulation information is not loaded and can be retried; the original results are not affected.</p>}
            {(supportsDelete || canRerunDataset(session, dataset) || onRecapture) && <div className="job-card-actions">
              {canRerunDataset(session, dataset) && !deniedReruns.has(dataset.dataset_id) && <button type="button" className="job-rerun"
                aria-label={`Reprocess cloud-end data sets ${dataset.dataset_id}`} aria-haspopup="dialog" aria-controls="cloud-rerun-dialog" disabled={deleting || rerunning}
                onClick={() => { setRerunError(null); setRerunTarget(dataset); }}><RotateCcw size={16} /><span>Reprocess</span></button>}
              {onRecapture && <button type="button" className="job-recapture" aria-label={`Complement cloud-end data sets ${dataset.dataset_id}`}
                aria-haspopup="dialog" aria-controls="recapture-dialog" disabled={!complete || deleting || rerunning}
                title={complete ? "Take or upload additional material for this task" : "We can’t do it until we’ve rebuilt it."} onClick={() => onRecapture(dataset)}><Camera size={16} /><span>Recapture</span></button>}
              {supportsDelete && <button type="button" className="job-delete" aria-label={`Remove Cloud Data Set ${dataset.dataset_id}`} aria-haspopup="dialog" aria-controls="cloud-delete-dialog" disabled={deleting || rerunning}
                onClick={() => { setDeleteError(null); setDeleteTarget(dataset); }}><Trash2 size={17} /><span>Delete</span></button>}
            </div>}
          </article>;
        })}</div>
      )}
      <dialog ref={deleteDialogRef} id="cloud-delete-dialog" className="cloud-delete-dialog" aria-labelledby="cloud-delete-title" aria-describedby="cloud-delete-warning"
        onCancel={(event) => { if (deletingRef.current) event.preventDefault(); }}
        onClose={() => { if (!deletingRef.current && !deleteDialogRef.current?.open) setDeleteTarget(null); }}>
        <h2 id="cloud-delete-title">Remove Cloud Data Set {deleteTarget?.dataset_id}?</h2>
        <p className="delete-input-name">{deleteTarget?.name}</p>
        <p id="cloud-delete-warning">Platform records, cloud-based videos or photo sets will be deleted, and PLY, SOGcan’t go through App Restore, save the required documents first.</p>
        {deleteTarget && ["pending", "processing"].includes(deleteTarget.processing_status) && <p>If reconstruction is initiated, the platform sends a request for cancellation to the algorithm service.</p>}
        {deleteError && <div className="inline-error" role="alert"><CircleAlert size={16} />{deleteError}</div>}
        <div className="cloud-delete-actions">
          <button type="button" className="cloud-delete-cancel" autoFocus disabled={deleting} onClick={() => setDeleteTarget(null)}>Keep Data</button>
          <button type="button" className="cloud-delete-confirm" disabled={deleting} onClick={() => void confirmDelete()}>
            {deleting ? <><LoaderCircle className="spin" size={17} />Deleting</> : "Confirm Delete"}
          </button>
        </div>
      </dialog>
      <dialog ref={rerunDialogRef} id="cloud-rerun-dialog" className="cloud-rerun-dialog" aria-labelledby="cloud-rerun-title" aria-describedby="cloud-rerun-warning"
        onCancel={event => { if (rerunningRef.current) event.preventDefault(); }}
        onClose={() => { if (!rerunningRef.current && !rerunDialogRef.current?.open) setRerunTarget(null); }}>
        <h2 id="cloud-rerun-title">Reprocess this data set?</h2>
        <p className="rerun-input-name">{rerunTarget?.name}</p>
        <p>Use the original video or photo set that the platform has saved, without re-uploading.</p>
        <p id="cloud-rerun-warning">The new process will cover the existing one when it is successfully processed PLY, SOG and preview the video. Download the results you want to keep first.</p>
        {rerunError && <div className="inline-error" role="alert"><CircleAlert size={16} />{rerunError}</div>}
        <div className="cloud-rerun-actions">
          <button type="button" className="cloud-rerun-cancel" autoFocus disabled={rerunning} onClick={() => setRerunTarget(null)}>Not yet.</button>
          <button type="button" className="cloud-rerun-confirm" disabled={rerunning || (rerunTarget != null && deniedReruns.has(rerunTarget.dataset_id))}
            onClick={() => void confirmRerun()}>{rerunning ? <><LoaderCircle className="spin" size={17} />Presenting</> : "Confirm Reprocessing"}</button>
        </div>
      </dialog>
    </section>
  );
}

export function CloudJobDetail({ session, dataset, onClose }: { session: Session; dataset: PlatformDataset; onClose: () => void }) {
  const [extraFiles, setExtraFiles] = useState<CloudResultFile[] | null>(null);
  const files = dataset.files ?? extraFiles ?? [];
  const model = files.find((file) => file.kind === "mobile_sog");
  const preview = files.find((file) => file.kind === "preview_video");
  const ply = files.find((file) => file.kind === "source_ply");
  const [resultMode, setResultMode] = useState<"model" | "video">(dataset.sog_ready ? "model" : "video");
  const [modelUrl, setModelUrl] = useState<string | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [loadingModel, setLoadingModel] = useState(false);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [modelFailed, setModelFailed] = useState(false);
  const [progress, setProgress] = useState<ModelDownloadProgress | null>(null);
  const [modelVersion, setModelVersion] = useState(0);
  const [previewVersion, setPreviewVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const modelId = model?.file_id;
  const modelBytes = model?.size_bytes ?? 0;
  const modelMd5 = model?.content_md5;
  const previewId = preview?.file_id;
  const complete = dataset.processing_status === "success";

  useEffect(() => {
    if (modelId && !previewId) setResultMode("model");
    else if (previewId && !modelId) setResultMode("video");
  }, [modelId, previewId]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (!complete || dataset.files !== undefined) return;
    let cancelled = false;
    getDatasetResultFiles(session, dataset.dataset_id)
      .then((next) => { if (!cancelled) setExtraFiles(next); })
      .catch((caught) => { if (!cancelled) setError(errorText(caught)); });
    return () => { cancelled = true; };
  }, [complete, dataset.dataset_id, dataset.files !== undefined, session]);

  useEffect(() => {
    if (!complete || resultMode !== "model" || !model) return;
    const controller = new AbortController();
    let browserModel: string | null = null;
    setLoadingModel(true); setModelUrl(null); setModelFailed(false); setError(null); setProgress(null);
    requestCloudModel(session, model, { signal: controller.signal, refresh: modelVersion > 0, onProgress: setProgress,
      revision: dataset.processing_job_id ?? undefined })
      .then((url) => {
        if (controller.signal.aborted) { if (url.startsWith("blob:")) URL.revokeObjectURL(url); return; }
        browserModel = url;
        setModelUrl(url);
      })
      .catch((caught) => { if (!controller.signal.aborted) { setError(errorText(caught)); setModelFailed(true); } })
      .finally(() => { if (!controller.signal.aborted) setLoadingModel(false); });
    return () => {
      controller.abort();
      if (browserModel?.startsWith("blob:")) URL.revokeObjectURL(browserModel);
    };
    // Use stable file metadata, not the recreated files array from list polls.
  }, [complete, dataset.dataset_id, dataset.processing_job_id, modelId, modelBytes, modelMd5, modelVersion, resultMode, session]);

  useEffect(() => {
    if (!complete || resultMode !== "video" || !previewId) return;
    let cancelled = false;
    setLoadingPreview(true); setPreviewUrl(null); setPreviewFailed(false); setError(null);
    getFileDownload(session, previewId)
      .then(({ url }) => { if (!cancelled) setPreviewUrl(url); })
      .catch((caught) => { if (!cancelled) { setError(errorText(caught)); setPreviewFailed(true); } })
      .finally(() => { if (!cancelled) setLoadingPreview(false); });
    return () => { cancelled = true; };
  }, [complete, dataset.dataset_id, previewId, previewVersion, resultMode, session]);

  const download = (file: CloudResultFile) => { setError(null); void openCloudDownload(session, file).catch((caught) => setError(errorText(caught))); };
  const metrics = dataset.metrics;
  const result = metrics?.algorithm_path && metrics.validation_scope ? {
    algorithm_path: metrics.algorithm_path,
    validation_scope: metrics.validation_scope,
    psnr: metrics.psnr ?? null,
    ssim: metrics.ssim ?? null,
    gaussians: metrics.gaussians ?? null,
    training_views: metrics.training_views ?? null,
    input_images: metrics.input_images ?? null,
    sfm_registration_ratio: metrics.sfm_registration_ratio ?? null,
  } : null;
  return (
    <div className="detail-backdrop" onClick={onClose}>
      <article className="detail-sheet" role="dialog" aria-modal="true" aria-label="Reconstruction mission details" onClick={(event) => event.stopPropagation()}>
        <div className="sheet-handle" />
        <header><div><p>{label(dataset)}</p><span>Cloud-based data sets {dataset.dataset_id} · Task number {dataset.external_job_id ?? dataset.dataset_id}</span></div><button onClick={onClose} aria-label="Close Details"><X size={21} /></button></header>
        <ProcessingTimeSummary key={`${dataset.dataset_id}:${dataset.processing_job_id ?? "none"}`} timing={dataset.timing} />
        {complete ? <>
          <ReconstructionSummary result={result} />
          <div className="result-tabs">
            {model && <button className={resultMode === "model" ? "active" : ""} onClick={() => setResultMode("model")}><Box size={16} />Interactive model</button>}
            {preview && <button className={resultMode === "video" ? "active" : ""} onClick={() => setResultMode("video")}><Play size={16} />Preview video</button>}
          </div>
          {!model && !preview && <div className="viewer-message"><LoaderCircle className="spin" size={22} />We’re in the process of getting the cloud product. Please refresh it later.</div>}
          {resultMode === "model" && loadingModel && (progress ? <div className="gaussian-viewer"><div className="viewer-download"><span className="download-spinner" /><b>Downloading models {Math.round(progress.percent)}%</b><progress aria-label="Download progress of models" max={100} value={progress.percent} /><small>{(progress.loadedBytes / 1048576).toFixed(1)} / {(progress.totalBytes / 1048576).toFixed(1)} MB</small></div></div>
            : <div className="viewer-message"><LoaderCircle className="spin" />Retrieving models…</div>)}
          {resultMode === "model" && !loadingModel && modelUrl && <Suspense fallback={<div className="viewer-message"><LoaderCircle className="spin" />Starting 3D viewer…</div>}><GaussianViewer key={modelUrl} url={modelUrl} totalBytes={modelBytes} onRetry={() => setModelVersion((value) => value + 1)} /></Suspense>}
          {resultMode === "model" && !loadingModel && modelFailed && <div className="viewer-message retry-message"><CircleAlert size={21} /><span>Model Download Interrupted</span><button onClick={() => setModelVersion((value) => value + 1)}>Redownload</button></div>}
          {resultMode === "video" && loadingPreview && <div className="viewer-message"><LoaderCircle className="spin" />Fetching preview video…</div>}
          {resultMode === "video" && !loadingPreview && previewUrl && !previewFailed && <video className="result-video" src={previewUrl} controls playsInline preload="metadata" onLoadedMetadata={(event) => { event.currentTarget.playbackRate = 1; }} onError={() => setPreviewFailed(true)} />}
          {resultMode === "video" && !loadingPreview && previewFailed && <div className="viewer-message retry-message"><CircleAlert size={21} /><span>Preview video download aborted</span><button onClick={() => setPreviewVersion((value) => value + 1)}>Reload</button></div>}
          <div className="artifact-actions">
            {ply && <button onClick={() => download(ply)}><Download size={17} />Full PLY</button>}
            {model && <button onClick={() => download(model)}><Download size={17} />SOG Model</button>}
          </div>
        </> : <JobProgressDetail status={progressStatus(dataset)} stage={dataset.stage}
          stageName={dataset.timing?.current_phase?.label ?? dataset.stage_label}
          phaseId={dataset.timing?.current_phase?.stage}
          progress={dataset.progress} errorCode={dataset.error_code} errorDisplayCode={dataset.error_display_code} />}
        {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
      </article>
    </div>
  );
}
