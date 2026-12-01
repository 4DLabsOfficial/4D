import {
  ChangeEvent,
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Box,
  Camera,
  ChevronRight,
  CircleAlert,
  CloudUpload,
  Download,
  Film,
  History,
  Images,
  LoaderCircle,
  LogOut,
  Pause,
  Play,
  RefreshCw,
  Server,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";

import {
  ApiError,
  cancelJob,
  completeUpload,
  createJob,
  createUpload,
  deleteJobData,
  getRenderedImage,
  getRenderedImageCount,
  getUpload,
  listJobs,
  login,
  requestArtifactUrl,
  requestJobThumbnailUrl,
  retryJob,
} from "./api";
import { CaptureInstructions } from "./components/CaptureInstructions";
import {
  browserVideoSource,
  deleteNativeCapture,
  guidedCaptureHostAvailable,
  releaseVideoSource,
  selectNativeVideo,
  startGuidedCapture,
} from "./guidedCapture";
import type { SelectedVideo } from "./guidedCapture";
import type { Artifact, Job, Session, UploadReservation } from "./types";
import { requestPreviewPlaybackUrl } from "./previewPlayback";
import { uploadVideo } from "./upload";
import { packImages } from "./imageArchive";
import { formatDuration, ProcessingTimeSummary, ReconstructionSummary } from "./components/ReconstructionSummary";
import { JobProgressBar, JobProgressDetail, STAGE_LABELS } from "./components/JobProgress";

const SESSION_KEY = "gsplat-capture-session-v1";
const PENDING_UPLOAD_KEY = "gsplat-capture-pending-upload-v1";
const DEFAULT_API = (
  import.meta.env.VITE_API_BASE_URL || "http://47.100.214.203:7080/gsplat"
).replace(/\/+$/, "");
const TERMINAL = new Set(["completed", "failed", "cancelled"]);
const GaussianViewer = lazy(() =>
  import("./components/GaussianViewer").then((module) => ({ default: module.GaussianViewer })),
);

function readSession(): Session | null {
  try {
    const value = localStorage.getItem(SESSION_KEY);
    const session = value ? (JSON.parse(value) as Session) : null;
    if (!session) return null;
    if (session.baseUrl.replace(/\/+$/, "") !== DEFAULT_API) {
      localStorage.removeItem(SESSION_KEY);
      return null;
    }
    return { ...session, baseUrl: DEFAULT_API };
  } catch {
    return null;
  }
}

interface PendingUpload {
  baseUrl: string;
  username: string;
  fileName: string;
  fileSize: number;
  lastModified: number;
  validated: boolean;
  reservation: UploadReservation;
}

function readPendingUpload(session: Session, video: SelectedVideo): PendingUpload | null {
  try {
    const value = localStorage.getItem(PENDING_UPLOAD_KEY);
    const pending = value ? (JSON.parse(value) as PendingUpload) : null;
    return pending
      && pending.baseUrl === session.baseUrl
      && pending.username === session.username
      && pending.fileName === video.name
      && pending.fileSize === video.size
      && pending.lastModified === video.lastModified
      ? pending
      : null;
  } catch {
    return null;
  }
}

function savePendingUpload(session: Session, video: SelectedVideo, reservation: UploadReservation, validated: boolean) {
  localStorage.setItem(PENDING_UPLOAD_KEY, JSON.stringify({
    baseUrl: session.baseUrl,
    username: session.username,
    fileName: video.name,
    fileSize: video.size,
    lastModified: video.lastModified,
    validated,
    reservation,
  } satisfies PendingUpload));
}

function clearPendingUpload(uploadId?: string) {
  if (!uploadId) {
    localStorage.removeItem(PENDING_UPLOAD_KEY);
    return;
  }
  try {
    const value = localStorage.getItem(PENDING_UPLOAD_KEY);
    const pending = value ? (JSON.parse(value) as PendingUpload) : null;
    if (pending?.reservation.id === uploadId) localStorage.removeItem(PENDING_UPLOAD_KEY);
  } catch {
    localStorage.removeItem(PENDING_UPLOAD_KEY);
  }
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

function formatDate(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

function LoginScreen({ onLogin }: { onLogin: (session: Session) => void }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onLogin(await login(DEFAULT_API, username, password));
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login-shell">
      <section className="login-card">
        <div className="brand-mark"><Sparkles size={27} /></div>
        <p className="eyebrow">CLOUD SCAN</p>
        <h1>Put a video<br />It’s becoming a vagrant space.</h1>
        <p className="login-copy">Uploads a video, and the server automatically generates interactive three-dimensional models.</p>
        <form onSubmit={submit} className="login-form">
          <label>Username<input value={username} onChange={(e) => setUsername(e.target.value)} autoCapitalize="none" /></label>
          <label>Password<input value={password} onChange={(e) => setPassword(e.target.value)} type="password" /></label>
          {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
          <button className="primary-button" disabled={busy || !password}>
            {busy ? <LoaderCircle className="spin" size={19} /> : <Server size={19} />}
            Connect to the Rebuild Server
          </button>
        </form>
      </section>
    </main>
  );
}

function CapturePanel({ session, onJobCreated }: { session: Session; onJobCreated: (job: Job) => void }) {
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const libraryInputRef = useRef<HTMLInputElement>(null);
  const imagesInputRef = useRef<HTMLInputElement>(null);
  const archiveInputRef = useRef<HTMLInputElement>(null);
  const imageSourceDialogRef = useRef<HTMLDialogElement>(null);
  const [packProgress, setPackProgress] = useState<number | null>(null);
  const abortRef = useRef<(() => Promise<void>) | null>(null);
  const [video, setVideo] = useState<SelectedVideo | null>(null);
  const [reservation, setReservation] = useState<UploadReservation | null>(null);
  const [validated, setValidated] = useState(false);
  const [captureBusy, setCaptureBusy] = useState(false);
  const [phase, setPhase] = useState<"idle" | "reserving" | "uploading" | "validating" | "queued">("idle");
  const [uploadProgress, setUploadProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const hasGuidedCapture = guidedCaptureHostAvailable();

  useEffect(() => {
    return () => releaseVideoSource(video);
  }, [video]);

  const selectVideo = (selected: SelectedVideo) => {
    const pending = readPendingUpload(session, selected);
    setVideo(selected);
    setReservation(pending?.reservation ?? null);
    setValidated(pending?.validated ?? false);
    setError(null);
    setUploadProgress(0);
    setPhase("idle");
  };

  const chooseFile = (event: ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files?.[0] ?? null;
    if (selected) selectVideo(browserVideoSource(selected));
  };

  const chooseImages = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    if (!files.length) return;
    setCaptureBusy(true); setError(null); setPackProgress(0);
    try { selectVideo(browserVideoSource(await packImages(files, setPackProgress))); }
    catch (caught) { setError(errorText(caught)); }
    finally { setCaptureBusy(false); setPackProgress(null); }
  };

  const chooseArchive = (event: ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files?.[0];
    if (!selected) return;
    if (!selected.name.toLowerCase().endsWith(".zip")) {
      setError("Choose ZIP Formatted Photo Compressor Package");
      return;
    }
    if (!selected.size) {
      setError("Picture compression package cannot be empty");
      return;
    }
    selectVideo(browserVideoSource(selected));
  };

  const beginGuidedCapture = async () => {
    if (!hasGuidedCapture) {
      cameraInputRef.current?.click();
      return;
    }
    setCaptureBusy(true);
    setError(null);
    try {
      const outcome = await startGuidedCapture();
      if (outcome.status === "captured") {
        selectVideo(outcome.video);
      } else if (outcome.status === "unsupported") {
        setError(outcome.reason);
      }
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setCaptureBusy(false);
    }
  };

  const beginVideoSelection = async (source: "video" | "images" | "archive" = "video") => {
    imageSourceDialogRef.current?.close();
    if (!hasGuidedCapture) {
      (source === "images" ? imagesInputRef : source === "archive" ? archiveInputRef : libraryInputRef).current?.click();
      return;
    }
    setCaptureBusy(true);
    setError(null);
    try {
      const outcome = await selectNativeVideo(source, setPackProgress);
      if (outcome.status === "captured") selectVideo(outcome.video);
      else if (outcome.status === "unsupported") setError(outcome.reason);
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setCaptureBusy(false);
      setPackProgress(null);
    }
  };

  const submit = async () => {
    if (!video) return;
    setError(null);
    try {
      setPhase("reserving");
      let activeReservation = reservation;
      let uploadValidated = validated;
      let receivedBytes = activeReservation?.received_bytes ?? 0;
      if (activeReservation) {
        try {
          const current = await getUpload(session, activeReservation.id);
          uploadValidated = uploadValidated || current.status === "ready";
          receivedBytes = current.received_bytes;
          if (current.status === "failed" || current.status === "terminated") {
            clearPendingUpload(activeReservation.id);
            setReservation(null);
            throw new Error(current.error_message || "Last upload is invalid. Please click again to start new upload");
          }
        } catch (caught) {
          if (!(caught instanceof ApiError) || caught.status !== 404) throw caught;
          clearPendingUpload(activeReservation.id);
          activeReservation = null;
          uploadValidated = false;
          receivedBytes = 0;
        }
      }
      if (!activeReservation) {
        activeReservation = await createUpload(session, video);
        setReservation(activeReservation);
      }
      savePendingUpload(session, video, activeReservation, uploadValidated);
      if (!uploadValidated) {
        if (receivedBytes < video.size) {
          setUploadProgress(video.size ? (receivedBytes / video.size) * 100 : 0);
          setPhase("uploading");
          const activeUpload = uploadVideo(session, activeReservation, video, ({ percent }) => setUploadProgress(percent));
          abortRef.current = activeUpload.abort;
          await activeUpload.promise;
          abortRef.current = null;
        }
        setPhase("validating");

        let completed = false;
        for (let attempt = 0; attempt < 10 && !completed; attempt += 1) {
          try {
            await completeUpload(session, activeReservation.id);
            completed = true;
          } catch (caught) {
            if (!(caught instanceof ApiError) || caught.status !== 409 || attempt === 9) throw caught;
            await new Promise((resolve) => window.setTimeout(resolve, 500));
          }
        }
        setValidated(true);
        savePendingUpload(session, video, activeReservation, true);
      }
      const job = await createJob(session, activeReservation.id, "auto", "balanced");
      clearPendingUpload(activeReservation.id);
      if (video.kind === "native") await deleteNativeCapture(video.path);
      setPhase("queued");
      onJobCreated(job);
    } catch (caught) {
      abortRef.current = null;
      setPhase("idle");
      setError(errorText(caught));
    }
  };

  const clear = () => {
    if (video?.kind === "native") void deleteNativeCapture(video.path);
    setVideo(null);
    setReservation(null);
    setValidated(false);
    clearPendingUpload();
    setError(null);
    setUploadProgress(0);
    if (cameraInputRef.current) cameraInputRef.current.value = "";
    if (libraryInputRef.current) libraryInputRef.current.value = "";
    if (imagesInputRef.current) imagesInputRef.current.value = "";
    if (archiveInputRef.current) archiveInputRef.current.value = "";
  };

  const busy = phase !== "idle" || captureBusy;
  const phaseText = {
    idle: "Upload and start reconstruction",
    reserving: "Creating Upload Tasks",
    uploading: `Uploading ${uploadProgress.toFixed(0)}%`,
    validating: "Validation of material",
    queued: "Entered GPU Queue",
  }[phase];

  return (
    <section className="capture-panel">
      {!video ? (
        <div className="capture-hero">
          <button
            type="button"
            className="capture-ring"
            onClick={() => void beginGuidedCapture()}
            disabled={captureBusy}
            aria-label={hasGuidedCapture ? "Guided capture" : "Shoot video"}
            title={hasGuidedCapture ? "Guided capture" : "Shoot video"}
          >
            {captureBusy ? <LoaderCircle className="spin" size={34} /> : <Camera size={34} />}
          </button>
          <strong>Add Video or Photo Data Set</strong>
          <small>Transverse mobile phones, with a reference for the chest; sweep, medium, high, low, sequentially filmed, as required</small>
          <div className="capture-actions">
            <button type="button" className="capture-action library" onClick={() => void beginVideoSelection()} disabled={captureBusy}>
              <Film size={28} />Select video
            </button>
            <button type="button" className="capture-action library" onClick={() => imageSourceDialogRef.current?.showModal()} disabled={captureBusy} aria-haspopup="dialog" aria-controls="image-source-picker">
              <Images size={28} />Select images
            </button>
          </div>
          {packProgress !== null && <small>I’m sorting out the photos. {packProgress.toFixed(0)}%</small>}
        </div>
      ) : (
        <div className="video-card">
          {video.name.toLowerCase().endsWith(".zip")
            ? <p>Photo data set: use all photos directly.ZIPPlease include only one scene, one resolution photo catalogue.</p>
            : <video src={video.previewUrl} controls playsInline preload="metadata" />}
          <button className="close-button" onClick={clear} disabled={busy} aria-label="Remove Video"><X size={19} /></button>
          <div className="file-row"><Film size={16} /><span>{video.name}</span><b>{formatBytes(video.size)}</b></div>
          {video.kind === "native" && video.guided && video.guidanceEngine !== "arcore_room_guide" && video.guidanceEngine !== "arkit_native" && video.videoSource !== "camerax" && (
            <div className="capture-quality-row">
              <span>Effective perspectives {video.effectiveViews}</span>
              <span>Override the whole process effectively {video.coverage}%</span>
            </div>
          )}
          {video.kind === "native" && (video.guidanceEngine === "arcore_room_guide" || video.guidanceEngine === "arkit_native" || video.videoSource === "camerax") && <small>
            {video.gallerySaved === false ? "Original video can be uploaded, but saved to the system album is not complete." : "The original video has been saved to the album and does not contain a lead mark."}
          </small>}
        </div>
      )}
      <dialog ref={imageSourceDialogRef} id="image-source-picker" className="image-source-dialog" aria-labelledby="image-source-heading"
        onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
        <h2 id="image-source-heading">Select Image Data Set</h2>
        <button type="button" data-image-source="images" onClick={() => void beginVideoSelection("images")}>Select Multiple Pictures</button>
        <button type="button" data-image-source="archive" onClick={() => void beginVideoSelection("archive")}>Selection ZIP Compressor Package</button>
        <button type="button" className="image-source-cancel" onClick={() => imageSourceDialogRef.current?.close()}>Cancel</button>
      </dialog>
      <input ref={imagesInputRef} className="hidden-input" type="file" multiple accept="image/jpeg,image/png,image/webp" onChange={event => void chooseImages(event)} />
      <input ref={archiveInputRef} className="hidden-input" type="file" accept=".zip,application/zip,application/x-zip-compressed" onChange={chooseArchive} />
      <input
        ref={cameraInputRef}
        className="hidden-input"
        type="file"
        accept="video/*"
        capture="environment"
        onChange={chooseFile}
      />
      <input
        ref={libraryInputRef}
        className="hidden-input"
        type="file"
        accept="video/mp4,video/quicktime,video/*"
        onChange={chooseFile}
      />

      <CaptureInstructions />
      {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
      <button className="primary-button action-button" onClick={submit} disabled={!video || busy}>
        {busy ? <LoaderCircle className="spin" size={19} /> : <CloudUpload size={19} />}{phaseText}
      </button>
      {phase === "uploading" && (
        <div className="upload-status">
          <div><span style={{ width: `${uploadProgress}%` }} /></div>
          <button onClick={() => abortRef.current?.()}><Pause size={15} />Pause</button>
        </div>
      )}
    </section>
  );
}

function JobThumbnail({ session, job }: { session: Session; job: Job }) {
  const thumbnailArtifactId = job.artifacts.find((item) => item.kind === "source_thumbnail")?.id;
  const containerRef = useRef<HTMLSpanElement | null>(null);
  const [visible, setVisible] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const element = containerRef.current;
    if (!element || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "160px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setUrl(null);
    setFailed(false);
    const request = thumbnailArtifactId
      ? requestArtifactUrl(session, thumbnailArtifactId)
      : requestJobThumbnailUrl(session, job.id);
    request
      .then((next) => { if (!cancelled) setUrl(next); })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, [job.id, session, thumbnailArtifactId, visible]);

  return (
    <span ref={containerRef} className={`job-thumbnail${failed ? " failed" : ""}`}>
      {url ? <img src={url} alt="Enter material preview" loading="lazy" onError={() => setFailed(true)} /> : !failed && <LoaderCircle className="spin" size={17} />}
    </span>
  );
}

function JobCard({
  session,
  job,
  deleting,
  onOpen,
  onDelete,
}: {
  session: Session;
  job: Job;
  deleting: boolean;
  onOpen: (job: Job) => void;
  onDelete: (job: Job) => void;
}) {
  const active = !TERMINAL.has(job.status);
  const local = job.source !== "platform";
  const showThumbnail = local && job.status === "completed";
  const showStatusIcon = active;
  const hasLeadingMedia = showThumbnail || showStatusIcon;
  const source = job.source === "platform"
    ? `Clouds · Dataset ${job.platform_dataset_id ?? "-"}`
    : job.input_kind === "images" ? "Photo Data Set" : "Local Upload";
  return (
    <article className="job-card">
      <button className={`job-card-open${hasLeadingMedia ? "" : " without-media"}`} onClick={() => onOpen(job)}>
        {showThumbnail && <JobThumbnail session={session} job={job} />}
        {showStatusIcon && <span className={`job-icon ${job.status}`}><LoaderCircle className="spin" size={21} /></span>}
        <span className="job-copy">
          <span><b>{STAGE_LABELS[job.stage] ?? job.stage}</b><time>{formatDate(job.created_at)}</time></span>
          {job.input_name && <small>{job.input_name}</small>}
          <small>{source}{job.gpu_index !== null ? ` · A100 GPU ${job.gpu_index}` : ""}</small>
          <small className="job-id">Task number {job.id}</small>
          {job.timing?.processing_seconds != null && <small>Actual processing {formatDuration(job.timing.processing_seconds)}</small>}
          {active && <JobProgressBar value={job.progress} />}
        </span>
        <span className="job-percent">{job.status === "completed" ? "Completed" : `${Math.round(job.progress)}%`}</span>
        <ChevronRight size={18} />
      </button>
      {TERMINAL.has(job.status) && (
        <button
          className="job-delete"
          type="button"
          aria-label="Delete Tasks and Server Data"
          disabled={deleting}
          onClick={() => onDelete(job)}
        >
          {deleting ? <LoaderCircle className="spin" size={17} /> : <Trash2 size={17} />}
        </button>
      )}
    </article>
  );
}

function JobsPanel({
  session,
  jobs,
  loading,
  onRefresh,
  onOpen,
  onDeleted,
}: {
  session: Session;
  jobs: Job[];
  loading: boolean;
  onRefresh: () => void;
  onOpen: (job: Job) => void;
  onDeleted: (jobIds: string[]) => void;
}) {
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const remove = async (job: Job) => {
    const confirmation = job.source === "platform"
      ? "_Other Organiser A100 Local records, residue catalogues and caches on the site, which could not be restored; platform/The model products that China receives in the clouds will not be deleted. Are you sure you want to continue?"
      : "_Other Organiser A100 The source document on it, all reconstruction attempts and all results, cannot be restored. Are you sure?";
    const confirmed = window.confirm(
      confirmation,
    );
    if (!confirmed) return;
    setDeletingJobId(job.id);
    setDeleteError(null);
    try {
      const result = await deleteJobData(session, job.id);
      onDeleted(result.deleted_job_ids);
      if (result.storage_cleanup_pending) {
        setDeleteError("Job records deleted, but some disk files remain to be cleaned");
      }
    } catch (caught) {
      setDeleteError(errorText(caught));
    } finally {
      setDeletingJobId(null);
    }
  };

  return (
    <section className="jobs-panel">
      <div className="section-heading jobs-heading"><div><p>Rebuild Record</p><span>The server will continue after departure from the application.</span></div><button onClick={onRefresh} aria-label="Refresh"><RefreshCw className={loading ? "spin" : ""} size={19} /></button></div>
      {deleteError && <div className="inline-error"><CircleAlert size={16} />{deleteError}</div>}
      {jobs.length === 0 ? <div className="empty-state"><History size={30} /><b>There’s no reconstruction mission yet.</b><span>The first scan will be shown here when it’s submitted.</span></div> : <div className="job-list">{jobs.map((job) => <JobCard key={job.id} session={session} job={job} deleting={deletingJobId === job.id} onOpen={onOpen} onDelete={(item) => void remove(item)} />)}</div>}
    </section>
  );
}

function JobDetail({ session, job, onClose, onChanged }: { session: Session; job: Job; onClose: () => void; onChanged: (job: Job) => void }) {
  const [resultMode, setResultMode] = useState<"model" | "video">("model");
  const [modelUrl, setModelUrl] = useState<string | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [loadingModel, setLoadingModel] = useState(false);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewLoadError, setPreviewLoadError] = useState(false);
  const [modelRequestVersion, setModelRequestVersion] = useState(0);
  const [previewRequestVersion, setPreviewRequestVersion] = useState(0);
  const [imageInventory, setImageInventory] = useState<{ jobId: string; count: number } | null>(null);
  const [imageIndex, setImageIndex] = useState(0);
  const [renderedImage, setRenderedImage] = useState<{ jobId: string; index: number; dataUrl: string } | null>(null);
  const [loadingRenderedImage, setLoadingRenderedImage] = useState(false);
  const [renderedImageError, setRenderedImageError] = useState(false);
  const [renderedImageRequestVersion, setRenderedImageRequestVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const artifacts = useMemo(() => Object.fromEntries(job.artifacts.map((item) => [item.kind, item])) as Record<string, Artifact>, [job.artifacts]);
  // Active jobs refresh the job list every three seconds and replace artifact
  // object identities. Effects must depend on stable IDs, otherwise every poll
  // issues a new ticket and restarts an in-flight model download from byte zero.
  const modelArtifactId = artifacts.mobile_sog?.id ?? null;
  const modelArtifactBytes = artifacts.mobile_sog?.size_bytes ?? 0;
  const previewArtifactId = artifacts.preview_video?.id ?? artifacts.preview_ppisp?.id ?? null;

  useEffect(() => {
    let cancelled = false;
    if (job.status !== "completed" || resultMode !== "model" || !modelArtifactId) return;
    setLoadingModel(true);
    setModelUrl(null);
    setError(null);
    requestArtifactUrl(session, modelArtifactId)
      .then((url) => { if (!cancelled) setModelUrl(url); })
      .catch((caught) => { if (!cancelled) setError(errorText(caught)); })
      .finally(() => { if (!cancelled) setLoadingModel(false); });
    return () => { cancelled = true; };
  }, [job.id, job.status, modelArtifactId, modelRequestVersion, resultMode, session]);

  useEffect(() => {
    let cancelled = false;
    if (job.status !== "completed" || resultMode !== "video" || !previewArtifactId || job.input_kind === "images") return;
    setLoadingPreview(true);
    setPreviewLoadError(false);
    setPreviewUrl(null);
    setError(null);
    requestPreviewPlaybackUrl(session, previewArtifactId)
      .then((url) => { if (!cancelled) setPreviewUrl(url); })
      .catch((caught) => {
        if (!cancelled) {
          setPreviewLoadError(true);
          setError(errorText(caught));
        }
      })
      .finally(() => { if (!cancelled) setLoadingPreview(false); });
    return () => { cancelled = true; };
  }, [job.id, job.status, job.input_kind, previewArtifactId, previewRequestVersion, resultMode, session]);

  useEffect(() => {
    let cancelled = false;
    setImageInventory(null);
    setImageIndex(0);
    if (job.status !== "completed" || resultMode !== "video" || job.input_kind !== "images" || !previewArtifactId) return;
    setLoadingRenderedImage(true);
    setRenderedImageError(false);
    getRenderedImageCount(session, job.id)
      .then(({ count }) => {
        if (!cancelled) {
          if (count < 1) throw new Error("No re-establishment pictures to show");
          setImageInventory({ jobId: job.id, count });
        }
      })
      .catch(() => { if (!cancelled) { setRenderedImageError(true); setLoadingRenderedImage(false); } });
    return () => { cancelled = true; };
  }, [job.id, job.status, job.input_kind, previewArtifactId, renderedImageRequestVersion, resultMode, session]);

  useEffect(() => {
    if (imageInventory?.jobId !== job.id || resultMode !== "video" || job.input_kind !== "images") return;
    let cancelled = false;
    setLoadingRenderedImage(true);
    setRenderedImageError(false);
    setRenderedImage(null);
    getRenderedImage(session, job.id, imageIndex)
      .then((image) => {
        if (!cancelled) setRenderedImage({ jobId: job.id, index: imageIndex, dataUrl: image.data_url });
      })
      .catch(() => { if (!cancelled) setRenderedImageError(true); })
      .finally(() => { if (!cancelled) setLoadingRenderedImage(false); });
    return () => { cancelled = true; };
  }, [imageInventory, imageIndex, job.id, job.input_kind, resultMode, session]);

  const act = async (kind: "cancel" | "retry") => {
    setError(null);
    try { onChanged(kind === "cancel" ? await cancelJob(session, job.id) : await retryJob(session, job.id)); }
    catch (caught) { setError(errorText(caught)); }
  };

  const openArtifact = async (artifact?: Artifact) => {
    if (!artifact) return;
    try { window.open(await requestArtifactUrl(session, artifact.id), "_blank", "noopener"); }
    catch (caught) { setError(errorText(caught)); }
  };

  const platformJob = job.source === "platform";
  const hasResultArtifact = Boolean(modelArtifactId || previewArtifactId || artifacts.source_ply || artifacts.checkpoint);

  return (
    <div className="detail-backdrop" onClick={onClose}>
      <article className="detail-sheet" onClick={(event) => event.stopPropagation()}>
        <div className="sheet-handle" />
        <header><div><p>{STAGE_LABELS[job.stage] ?? job.stage}</p><span>{platformJob ? `Cloud-based data sets ${job.platform_dataset_id ?? "-"} · ` : ""}Task number {job.id}</span></div><button onClick={onClose}><X size={21} /></button></header>
        <ProcessingTimeSummary timing={job.timing} />
        {job.status === "completed" ? (
          <>
            <ReconstructionSummary result={job.result_summary} />
            {hasResultArtifact && <div className="result-tabs">
              {modelArtifactId && <button className={resultMode === "model" ? "active" : ""} onClick={() => setResultMode("model")}><Box size={16} />Interactive model</button>}
              {previewArtifactId && <button className={resultMode === "video" ? "active" : ""} onClick={() => setResultMode("video")}>{job.input_kind === "images" ? <Images size={16} /> : <Play size={16} />}{job.input_kind === "images" ? "Rebuild Picture" : "Preview video"}</button>}
            </div>}
            {!hasResultArtifact && platformJob && <div className="viewer-message"><Server size={22} /><span>Cloud task completed and products managed by platform cloud storage</span></div>}
            {resultMode === "model" && loadingModel && <div className="viewer-message"><LoaderCircle className="spin" />Retrieving models…</div>}
            {resultMode === "video" && job.input_kind !== "images" && loadingPreview && <div className="viewer-message"><LoaderCircle className="spin" />Fetching preview video…</div>}
            {resultMode === "video" && job.input_kind === "images" && loadingRenderedImage && <div className="viewer-message"><LoaderCircle className="spin" />Fetching reconstruction pictures…</div>}
            {!loadingModel && resultMode === "model" && modelUrl && (
              <Suspense fallback={<div className="viewer-message"><LoaderCircle className="spin" />Starting 3D viewer…</div>}>
                <GaussianViewer
                  key={modelUrl}
                  url={modelUrl}
                  totalBytes={modelArtifactBytes}
                  onRetry={() => setModelRequestVersion((version) => version + 1)}
                />
              </Suspense>
            )}
            {!loadingPreview && resultMode === "video" && job.input_kind !== "images" && previewUrl && !previewLoadError && (
              <video
                className="result-video"
                src={previewUrl}
                controls
                playsInline
                onError={() => setPreviewLoadError(true)}
              />
            )}
            {!loadingPreview && resultMode === "video" && job.input_kind !== "images" && previewLoadError && (
              <div className="viewer-message retry-message">
                <CircleAlert size={21} />
                <span>Preview video download aborted</span>
                <button type="button" onClick={() => setPreviewRequestVersion((version) => version + 1)}>Redownload</button>
              </div>
            )}
            {resultMode === "video" && job.input_kind === "images" && !loadingRenderedImage && !renderedImageError && renderedImage?.jobId === job.id && renderedImage.index === imageIndex && imageInventory?.jobId === job.id && (
              <div className="rendered-image-gallery">
                <img src={renderedImage.dataUrl} alt={`I don’t think so. ${imageIndex + 1} Chang Reconstruction Rendering Chart`} onError={() => setRenderedImageError(true)} />
                <div className="rendered-image-controls">
                  <button type="button" disabled={imageIndex === 0} onClick={() => setImageIndex((index) => index - 1)}>Previous</button>
                  <span>{imageIndex + 1} / {imageInventory.count}</span>
                  <button type="button" disabled={imageIndex + 1 >= imageInventory.count} onClick={() => setImageIndex((index) => index + 1)}>Next</button>
                </div>
              </div>
            )}
            {resultMode === "video" && job.input_kind === "images" && !loadingRenderedImage && renderedImageError && (
              <div className="viewer-message retry-message">
                <CircleAlert size={21} /><span>Failed to reload image</span>
                <button type="button" onClick={() => setRenderedImageRequestVersion((version) => version + 1)}>Try again</button>
              </div>
            )}
            <div className="artifact-actions">
              {artifacts.source_ply && <button onClick={() => openArtifact(artifacts.source_ply)}><Download size={17} />Full PLY</button>}
              {artifacts.checkpoint && <button onClick={() => openArtifact(artifacts.checkpoint)}><Download size={17} />Checkpoint</button>}
            </div>
          </>
        ) : (
          <JobProgressDetail status={job.status} stage={job.stage} progress={job.progress} error={job.error_message}>
            {!platformJob && !TERMINAL.has(job.status) && <button className="secondary-button" onClick={() => act("cancel")}><X size={17} />Cancel Task</button>}
            {!platformJob && (job.status === "failed" || job.status === "cancelled") && <button className="primary-button" onClick={() => act("retry")}><RefreshCw size={17} />Rebuilding</button>}
          </JobProgressDetail>
        )}
        {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
      </article>
    </div>
  );
}

export default function App() {
  const [session, setSession] = useState<Session | null>(() => readSession());
  const [tab, setTab] = useState<"capture" | "jobs">("capture");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selectedJob, setSelectedJob] = useState<Job | null>(null);
  const [loadingJobs, setLoadingJobs] = useState(false);

  const logout = useCallback(() => {
    localStorage.removeItem(SESSION_KEY);
    setSession(null); setJobs([]); setSelectedJob(null);
  }, []);

  const refreshJobs = useCallback(async () => {
    if (!session) return;
    setLoadingJobs(true);
    try {
      const next = await listJobs(session);
      setJobs(next);
      setSelectedJob((current) => current ? next.find((item) => item.id === current.id) ?? current : null);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) logout();
    } finally { setLoadingJobs(false); }
  }, [logout, session]);

  useEffect(() => {
    if (!session) return;
    void refreshJobs();
  }, [refreshJobs, session]);

  const hasActiveJob = jobs.some((job) => !TERMINAL.has(job.status));
  useEffect(() => {
    if (!session || !hasActiveJob) return;
    const timer = window.setInterval(() => void refreshJobs(), 3_000);
    return () => window.clearInterval(timer);
  }, [hasActiveJob, refreshJobs, session]);

  if (!session) return <LoginScreen onLogin={(next) => { localStorage.setItem(SESSION_KEY, JSON.stringify(next)); setSession(next); }} />;

  const mergeJob = (job: Job) => {
    setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)]);
    setSelectedJob(job); setTab("jobs");
  };

  const removeJobs = (jobIds: string[]) => {
    const removed = new Set(jobIds);
    setJobs((current) => current.filter((job) => !removed.has(job.id)));
    setSelectedJob((current) => current && removed.has(current.id) ? null : current);
  };

  return (
    <main className="app-shell">
      <header className="topbar"><div><span className="mini-brand"><Sparkles size={18} /></span><span><b>SplatCapture Local</b><small>{session.username} · A100</small></span></div><button onClick={logout} aria-label="Exit"><LogOut size={19} /></button></header>
      <div className="content">
        {tab === "capture" ? <CapturePanel session={session} onJobCreated={mergeJob} /> : <JobsPanel session={session} jobs={jobs} loading={loadingJobs} onRefresh={() => void refreshJobs()} onOpen={setSelectedJob} onDeleted={removeJobs} />}
      </div>
      <nav className="bottom-nav">
        <button className={tab === "capture" ? "active" : ""} onClick={() => setTab("capture")}><Camera size={22} /><span>Capture</span></button>
        <button className={tab === "jobs" ? "active" : ""} onClick={() => setTab("jobs")}><History size={22} /><span>Jobs</span>{jobs.some((job) => !TERMINAL.has(job.status)) && <i />}</button>
      </nav>
      {selectedJob && <JobDetail session={session} job={selectedJob} onClose={() => setSelectedJob(null)} onChanged={mergeJob} />}
    </main>
  );
}
