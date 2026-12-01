import {
  ChangeEvent,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { Capacitor } from "@capacitor/core";
import {
  Camera,
  CircleAlert,
  CloudUpload,
  Film,
  History,
  Images,
  LoaderCircle,
  LogOut,
  Pause,
  Server,
  Sparkles,
  X,
} from "lucide-react";

import { VideoFrameStageControls } from "./components/VideoFrameStageControls";
import { englishUserMessage as errorText } from "./userMessage";

import {
  ApiError,
  createDataset,
  createTask,
  listDatasets,
  login,
  logout as platformLogout,
  startProcessing,
  getPlatformRecaptureSource,
  startPlatformRecapture,
} from "./api";
import {
  browserVideoSource,
  deleteNativeCapture,
  guidedCaptureHostAvailable,
  releaseVideoSource,
  readNativeCaptureChunk,
  selectNativeVideo,
  startGuidedCapture,
  captureGuideChoiceAvailable,
  nativeFrameStageAvailable,
  prepareNativeVideoFrames,
  cancelNativeVideoFrames,
} from "./guidedCapture";
import { platformSessionForStorage } from "./platformSession";
import type { CaptureGuideMode, PreparedVideoFrames, SelectedVideo, VideoFrameProgress } from "./guidedCapture";
import type {
  DatasetReservation,
  PlatformDataset,
  Session,
  ProcessingRerun,
} from "./types";
import { md5Video, uploadVideo } from "./upload";
import { CloudHistory, CloudJobDetail } from "./components/CloudHistory";
import { CAPTURE_GUIDE_LABELS, CaptureInstructions } from "./components/CaptureInstructions";
import { reconcileRerunDataset } from "./rerun";
import type { PendingRerun } from "./rerun";
import { packImages } from "./imageArchive";
import { checkNewPhotoCount, countArchivePhotos, MIN_NEW_RECONSTRUCTION_PHOTOS } from "./photoRequirements";
import { RECAPTURE_BASE, RECAPTURE_ENABLED, RECAPTURE_PLATFORM, RECAPTURE_TEST, recaptureRequest, sourceForDataset, uploadRecapture } from "./recapture";
import type { RecaptureSource, RecaptureTarget } from "./recapture";
import { RecapturePanel } from "./components/RecapturePanel";

const SESSION_KEY = RECAPTURE_TEST ? "splat-capture-recapture-session-v1" : "splat-capture-platform-session-v2";
const PENDING_UPLOAD_KEY = "splat-capture-platform-pending-v2";
const PLATFORM_API = (
  import.meta.env.VITE_PLATFORM_API_BASE_URL || "https://neux-omnidata.neuvision.cn/api"
).replace(/\/+$/, "");

interface PendingUpload {
  platformBaseUrl: string;
  username: string;
  taskId: number;
  fileName: string;
  fileSize: number;
  lastModified: number;
  contentMd5: string;
  reservation: DatasetReservation;
}

function readSession(): Session | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    const session = raw ? (JSON.parse(raw) as Session) : null;
    // Older saved sessions may include an unused orchestration URL. Keep the
    // platform login valid without depending on that URL or forcing a logout.
    if (!session || session.platformBaseUrl !== PLATFORM_API) {
      localStorage.removeItem(SESSION_KEY);
      return null;
    }
    const clean = platformSessionForStorage(session);
    localStorage.setItem(SESSION_KEY, JSON.stringify(clean));
    return clean;
  } catch {
    return null;
  }
}

function readPending(session: Session, video: SelectedVideo, key = PENDING_UPLOAD_KEY): PendingUpload | null {
  try {
    const raw = localStorage.getItem(key);
    const pending = raw ? (JSON.parse(raw) as PendingUpload) : null;
    return pending
      && pending.platformBaseUrl === session.platformBaseUrl
      && pending.username === session.username
      && Number.isSafeInteger(pending.taskId) && pending.taskId > 0
      && pending.reservation?.task_id === pending.taskId
      && pending.fileName === video.name
      && pending.fileSize === video.size
      && pending.lastModified === video.lastModified
      ? pending
      : null;
  } catch {
    return null;
  }
}

function savePending(session: Session, video: SelectedVideo, pending: Omit<PendingUpload, "platformBaseUrl" | "username" | "fileName" | "fileSize" | "lastModified">, key = PENDING_UPLOAD_KEY) {
  localStorage.setItem(key, JSON.stringify({
    platformBaseUrl: session.platformBaseUrl,
    username: session.username,
    fileName: video.name,
    fileSize: video.size,
    lastModified: video.lastModified,
    ...pending,
  } satisfies PendingUpload));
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

function LoginScreen({ onLogin }: { onLogin: (session: Session) => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onLogin(await login(PLATFORM_API, username, password));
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
        <h1>Rebuild real spaces<br />in 3D</h1>
        <p className="login-copy">Upload a video or image set to create an interactive 3D scan.</p>
        <form onSubmit={submit} className="login-form">
          <label>Username<input value={username} onChange={(event) => setUsername(event.target.value)} autoCapitalize="none" /></label>
          <label>Password<input value={password} onChange={(event) => setPassword(event.target.value)} type="password" /></label>
          {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
          <button className="primary-button" disabled={busy || !username || !password}>
            {busy ? <LoaderCircle className="spin" size={19} /> : <Server size={19} />}
            Login to a collection platform
          </button>
        </form>
      </section>
    </main>
  );
}

function CapturePanel({
  session,
  onSubmitted,
  recapture,
  onBusyChange,
}: {
  session: Session;
  onSubmitted: () => void;
  recapture?: RecaptureTarget;
  onBusyChange?: (busy: boolean) => void;
}) {
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const libraryInputRef = useRef<HTMLInputElement>(null);
  const imagesInputRef = useRef<HTMLInputElement>(null);
  const archiveInputRef = useRef<HTMLInputElement>(null);
  const imageSourceDialogRef = useRef<HTMLDialogElement>(null);
  const captureGuideDialogRef = useRef<HTMLDialogElement>(null);
  const captureGuideDialogId = useId();
  const [packProgress, setPackProgress] = useState<number | null>(null);
  const abortRef = useRef<(() => Promise<void>) | null>(null);
  const submittingRef = useRef(false);
  const autoTaskRef = useRef<{ video: SelectedVideo; taskId: number } | null>(null);
  const [video, setVideo] = useState<SelectedVideo | null>(null);
  const [preparedFrames, setPreparedFrames] = useState<PreparedVideoFrames | null>(null);
  const [frameProgress, setFrameProgress] = useState<VideoFrameProgress | null>(null);
  const preparingFrames = useRef(false);
  const preparedPath = useRef<string | null>(null);
  const [captureBusy, setCaptureBusy] = useState(false);
  const [phase, setPhase] = useState<"idle" | "hashing" | "reserving" | "uploading" | "submitting" | "queued">("idle");
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const hasGuidedCapture = guidedCaptureHostAvailable();
  const canChooseGuide = !recapture && captureGuideChoiceAvailable();
  const recaptureAbortRef = useRef<AbortController | null>(null);
  const aliveRef = useRef(true);
  const stageVideo = !recapture && video?.kind === "native" && /\.mp4$/i.test(video.name) && nativeFrameStageAvailable();

  useEffect(() => () => releaseVideoSource(video), [video]);
  useEffect(() => { aliveRef.current = true; return () => {
    aliveRef.current = false;
    recaptureAbortRef.current?.abort();
    if (preparingFrames.current) void cancelNativeVideoFrames().catch(() => {});
    // Retain a derived ZIP if platform upload already started; a pending
    // reservation must never be replayed against bytes from a new archive.
    if (preparedPath.current && !autoTaskRef.current) void deleteNativeCapture(preparedPath.current);
  }; }, []);

  const prepareFrames = async () => {
    if (!stageVideo || video?.kind !== "native" || preparingFrames.current || submittingRef.current || autoTaskRef.current) return;
    preparingFrames.current = true;
    setError(null);
    setFrameProgress({ phase: "scoring", percent: 0 });
    try {
      const result = await prepareNativeVideoFrames(video, MIN_NEW_RECONSTRUCTION_PHOTOS, value => {
        if (aliveRef.current) setFrameProgress(value);
      });
      if (!result) return;
      if (aliveRef.current) {
        preparedPath.current = result.input.path;
        setPreparedFrames(result);
      } else await deleteNativeCapture(result.input.path);
    } catch (caught) {
      if (aliveRef.current) setError(errorText(caught));
    } finally {
      preparingFrames.current = false;
      if (aliveRef.current) setFrameProgress(null);
    }
  };

  const discardPreparedFrames = () => {
    if (autoTaskRef.current || submittingRef.current) return;
    if (preparedPath.current) void deleteNativeCapture(preparedPath.current);
    preparedPath.current = null;
    setPreparedFrames(null);
    setError(null);
  };

  const selectVideo = (selected: SelectedVideo) => {
    if (!(recapture && RECAPTURE_TEST ? /\.(mp4|mov|zip)$/i : /\.(mp4|zip)$/i).test(selected.name) || !selected.size) {
      setError("Please select non-empty MP4 Video or ZIP Photo Collection");
      releaseVideoSource(selected);
      return;
    }
    setVideo(selected);
    setError(null);
    setProgress(0);
    setPhase("idle");
  };

  const selectArchive = async (selected: SelectedVideo) => {
    setError(null);
    setCaptureBusy(true);
    try {
      if (!recapture) {
        const count = await countArchivePhotos(selected.size, (offset, length) => selected.kind === "browser"
          ? Promise.resolve(selected.file.slice(offset, offset + length))
          : readNativeCaptureChunk(selected.path, offset, length));
        checkNewPhotoCount(count);
      }
      selectVideo(selected);
    } catch (caught) {
      releaseVideoSource(selected);
      if (selected.kind === "native") await deleteNativeCapture(selected.path);
      setError(errorText(caught));
    } finally { setCaptureBusy(false); }
  };

  const chooseFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const selected = browserVideoSource(file);
    if (/\.zip$/i.test(file.name)) void selectArchive(selected);
    else selectVideo(selected);
  };

  const chooseImages = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length) return;
    if (recapture && (files.length < 2 || files.length > 600 || files.some(file => !/\.(jpe?g|png)$/i.test(file.name)))) {
      setError("Please choose2–600Chang!JPGorPNGPhoto, or choose a pictureZIP");
      return;
    }
    setCaptureBusy(true); setError(null); setPackProgress(0);
    try {
      if (!recapture) checkNewPhotoCount(files.filter(file => file.size > 0 && /\.(jpe?g|png|webp)$/i.test(file.name)).length);
      selectVideo(browserVideoSource(await packImages(files, setPackProgress)));
    }
    catch (caught) { setError(errorText(caught)); }
    finally { setCaptureBusy(false); setPackProgress(null); }
  };

  const chooseArchive = (event: ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files?.[0];
    event.target.value = "";
    if (!selected) return;
    if (!selected.name.toLowerCase().endsWith(".zip")) {
      setError("Choose ZIP Formatted Photo Compressor Package");
      return;
    }
    void selectArchive(browserVideoSource(selected));
  };

  const beginGuidedCapture = async (mode?: CaptureGuideMode) => {
    if (canChooseGuide && !mode) {
      captureGuideDialogRef.current?.showModal();
      return;
    }
    captureGuideDialogRef.current?.close();
    if (!hasGuidedCapture) {
      if (Capacitor.getPlatform() === "android") {
        setError("No guide filming component loaded. Please re-install the complete component App, or select the video from the album.");
      } else {
        cameraInputRef.current?.click();
      }
      return;
    }
    setCaptureBusy(true);
    setError(null);
    try {
      const outcome = await startGuidedCapture(mode);
      if (outcome.status === "captured") selectVideo(outcome.video);
      else if (outcome.status === "unsupported") setError(outcome.reason);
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
      const outcome = await selectNativeVideo(source, setPackProgress, recapture
        ? { maxImages: 600, jpegPngOnly: true } : { minImages: MIN_NEW_RECONSTRUCTION_PHOTOS });
      if (outcome.status === "captured") {
        if (/\.zip$/i.test(outcome.video.name)) await selectArchive(outcome.video);
        else selectVideo(outcome.video);
      }
      else if (outcome.status === "unsupported") setError(outcome.reason);
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      setCaptureBusy(false);
      setPackProgress(null);
    }
  };

  const submit = async () => {
    if (!video || submittingRef.current || preparingFrames.current) return;
    submittingRef.current = true;
    setError(null);
    setProgress(0);
    if (recapture) {
      const abort = new AbortController();
      recaptureAbortRef.current = abort;
      abortRef.current = async () => { abort.abort(); };
      try {
        if (!recapture.source_id) throw new Error("The task has not yet retained the complete project for replicability.");
        if (RECAPTURE_PLATFORM && !RECAPTURE_TEST) {
          if (!recapture.dataset_id || !recapture.task_id) throw new Error("Missing cloud-related information for the original task");
          const key = `splat-platform-recapture-upload:${session.customerId}:${session.username}:${recapture.source_id}`;
          const cached = readPending(session, video, key);
          setPhase("hashing");
          const contentMd5 = cached?.contentMd5 ?? await md5Video(video, setProgress);
          abort.signal.throwIfAborted();
          setPhase("reserving");
          const reservation = cached?.reservation ?? await createDataset(session, recapture.task_id, {
            name: `${video.name.replace(/\.(mp4|mov|zip)$/i, "")} · Recapture`.slice(0,180),
            fileName: video.name, fileSize: video.size, contentMd5,
            sourceFormat: video.name.toLowerCase().endsWith(".zip") ? "image_zip" : "video_mp4",
          });
          savePending(session, video, { taskId: recapture.task_id, contentMd5, reservation }, key);
          abort.signal.throwIfAborted();
          setPhase("uploading");
          const upload = uploadVideo(session, reservation, video, event => setProgress(event.percent));
          abortRef.current = async () => { abort.abort(); await upload.abort(); };
          await upload.promise;
          abort.signal.throwIfAborted();
          setPhase("submitting");
          // This endpoint marks the new dataset uploaded AND dispatches the
          // recapture. Never call ordinary upload-complete first (double job).
          const accepted = await startPlatformRecapture(session, reservation.dataset_id, {
            source_dataset_id: recapture.dataset_id, source_job_id: recapture.source_id,
            model_condition: "good", camera_relation: "unsure",
          });
          if (!accepted.accepted) throw new Error(accepted.error?.message || "Platform does not accept backups");
          localStorage.removeItem(key);
          if (aliveRef.current) { setPhase("queued"); onSubmitted(); }
          return;
        }
        setPhase("uploading");
        const upload = await uploadRecapture(session, video.kind === "browser" ? video.file : {
          name: video.name, size: video.size, lastModified: video.lastModified,
          slice: (start, end) => readNativeCaptureChunk(video.path, start, end - start),
        }, value => { if (aliveRef.current) setProgress(value); }, abort.signal);
        abort.signal.throwIfAborted();
        const key = `recapture-submit-v1:${RECAPTURE_BASE}:${session.customerId}:${session.username}`;
        const identity = JSON.stringify([upload, recapture.source_id, "joint-superpoint-lightglue-brush-v1"]);
        let previous: { identity?: string; job_id?: string } | null = null;
        try { previous = JSON.parse(localStorage.getItem(key) || "null"); } catch { /* discard only invalid local bookkeeping */ }
        const job_id = previous?.identity === identity && previous.job_id ? previous.job_id : `app-${crypto.randomUUID()}`;
        localStorage.setItem(key, JSON.stringify({ identity, job_id }));
        setPhase("submitting");
        await recaptureRequest(session, "/jobs", { method: "POST", signal: abort.signal,
          body: JSON.stringify({ job_id, source_id: recapture.source_id, upload_id: upload,
            model_condition: "good", camera_relation: "unsure" }) });
        // Keep the capture cache for retry if submission is interrupted; gallery originals are never removed.
        if (aliveRef.current) { setPhase("queued"); onSubmitted(); }
      } catch (caught) {
        if (aliveRef.current) {
          setPhase("idle");
          setError(abort.signal.aborted ? "Uploading has been suspended and re-click can continue from breakpoint; accepted tasks will not be created again" : errorText(caught));
        }
      } finally {
        submittingRef.current = false; abortRef.current = null; recaptureAbortRef.current = null;
      }
      return;
    }
    setPhase("hashing");
    const input = preparedFrames?.input ?? video;
    try {
      const cached = readPending(session, input);
      const contentMd5 = cached?.contentMd5 ?? await md5Video(input, setProgress);
      setPhase("reserving");
      const datasetName = input.name.replace(/\.(mp4|zip)$/i, "").slice(0, 180) || `scene_${Date.now()}`;
      let taskId = cached?.taskId ?? (autoTaskRef.current?.video === input ? autoTaskRef.current.taskId : null);
      if (taskId === null) {
        // Platform tasks are still required, but naming/selection is no longer
        // a user step. Retries reuse the same task and multipart reservation.
        const created = await createTask(session, datasetName);
        taskId = created.task_id;
      }
      autoTaskRef.current = { video: input, taskId };
      const reservation = cached?.reservation ?? await createDataset(session, taskId, {
        name: datasetName,
        fileName: input.name,
        fileSize: input.size,
        contentMd5,
        sourceFormat: input.name.toLowerCase().endsWith(".zip") ? "image_zip" : "video_mp4",
      });
      savePending(session, input, { taskId, contentMd5, reservation });
      setProgress(0);
      setPhase("uploading");
      const activeUpload = uploadVideo(session, reservation, input, ({ percent }) => setProgress(percent));
      abortRef.current = activeUpload.abort;
      await activeUpload.promise;
      abortRef.current = null;
      setPhase("submitting");
      const result = await startProcessing(session, reservation.dataset_id, "balanced");
      if (!result.accepted) throw new Error(result.error?.message || "Algorithmic service not accepted");
      localStorage.removeItem(PENDING_UPLOAD_KEY);
      if (input.kind === "native") await deleteNativeCapture(input.path);
      preparedPath.current = null;
      setPhase("queued");
      onSubmitted();
    } catch (caught) {
      abortRef.current = null;
      setPhase("idle");
      setError(errorText(caught));
    } finally {
      submittingRef.current = false;
    }
  };

  const clear = () => {
    if (video?.kind === "native") void deleteNativeCapture(video.path);
    if (preparedPath.current) void deleteNativeCapture(preparedPath.current);
    preparedPath.current = null;
    setPreparedFrames(null);
    setVideo(null);
    autoTaskRef.current = null;
    setError(null);
    setProgress(0);
    localStorage.removeItem(PENDING_UPLOAD_KEY);
    if (cameraInputRef.current) cameraInputRef.current.value = "";
    if (libraryInputRef.current) libraryInputRef.current.value = "";
    if (imagesInputRef.current) imagesInputRef.current.value = "";
    if (archiveInputRef.current) archiveInputRef.current.value = "";
  };

  const busy = phase !== "idle" || captureBusy || frameProgress !== null;
  useEffect(() => { onBusyChange?.(busy); }, [busy, onBusyChange]);
  const phaseText = {
    idle: recapture ? "Upload recapture and start reconstruction" : preparedFrames ? "Upload selected frames and start reconstruction" : "Upload and start reconstruction",
    hashing: `Validation of material ${progress.toFixed(0)}%`,
    reserving: "Creating cloud dataset",
    uploading: `${recapture ? "Uploading recapture" : "Uploading"} ${progress.toFixed(0)}%`,
    submitting: "Submitting reconstruction",
    queued: recapture ? "Recapture submitted" : "Reconstruction submitted",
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
            aria-haspopup={canChooseGuide ? "dialog" : undefined}
            aria-controls={canChooseGuide ? captureGuideDialogId : undefined}
          >
            {captureBusy ? <LoaderCircle className="spin" size={34} /> : <Camera size={34} />}
          </button>
          <strong>{recapture ? "Add recapture media" : "Add a video or image dataset"}</strong>
          <small>{recapture ? "Start in an already captured area, then move to the missing region. Keep old and new views overlapping."
            : canChooseGuide ? "Choose a capture guide when you open the camera."
            : nativeFrameStageAvailable() ? "Pan in place, sweep up and down along the walls, then capture any missing details."
            : "Hold the phone in landscape. Scan at eye level, high and low, then capture any missing details."}</small>
          <div className="capture-actions">
            <button type="button" className="capture-action library" onClick={() => void beginVideoSelection()} disabled={captureBusy}>
              <Film size={28} />Select video
            </button>
            <button type="button" className="capture-action library" onClick={() => imageSourceDialogRef.current?.showModal()} disabled={captureBusy} aria-haspopup="dialog" aria-controls="image-source-picker">
              <Images size={28} />Select images
            </button>
          </div>
          {packProgress !== null && <small>Preparing images {packProgress.toFixed(0)}%</small>}
        </div>
      ) : (
        <div className="video-card">
          {video.name.toLowerCase().endsWith(".zip")
            ? <p>Include images of one scene. Keep the original images and their capture order.</p>
            : <video src={video.previewUrl} controls playsInline preload="metadata" />}
          <button className="close-button" onClick={clear} disabled={busy} aria-label="Remove material"><X size={19} /></button>
          <div className="file-row">{video.name.toLowerCase().endsWith(".zip") ? <Images size={16} /> : <Film size={16} />}<span>{video.name}</span><b>{formatBytes(video.size)}</b></div>
          {video.kind === "native" && video.guided && video.guidanceEngine !== "arcore_room_guide" && video.guidanceEngine !== "arkit_native" && video.videoSource !== "camerax" && <div className="capture-quality-row"><span>Effective perspectives {video.effectiveViews}</span><span>Override the whole process effectively {video.coverage}%</span></div>}
          {video.kind === "native" && (video.guidanceEngine === "arcore_room_guide" || video.guidanceEngine === "arkit_native" || video.videoSource === "camerax") && <small>
            {video.gallerySaved === false ? "You can upload the original video, but it was not saved to your photo library." : "Original video saved to your photo library without guide overlays."}
          </small>}
          {stageVideo && <VideoFrameStageControls
            progress={frameProgress}
            result={preparedFrames ? {
              summary: `Selected ${preparedFrames.selected} / ${preparedFrames.candidates} frames · ${formatBytes(preparedFrames.input.size)}`,
              timing: `Analysis: ${preparedFrames.scoringSeconds.toFixed(1)} s · Export: ${preparedFrames.exportSeconds.toFixed(1)} s`,
              largerThanSource: preparedFrames.input.size >= video.size,
            } : null}
            busy={busy}
            uploadStarted={Boolean(autoTaskRef.current)}
            onStart={() => void prepareFrames()}
            onCancel={() => void cancelNativeVideoFrames().catch(caught => setError(errorText(caught)))}
            onUseOriginal={discardPreparedFrames}
          />}
        </div>
      )}
      {canChooseGuide && <dialog ref={captureGuideDialogRef} id={captureGuideDialogId} className="image-source-dialog capture-mode-dialog"
        aria-labelledby={`${captureGuideDialogId}-title`}
        onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
        <h2 id={`${captureGuideDialogId}-title`}>Choose a capture guide</h2>
        <p>Pick the route that fits the room.</p>
        <button type="button" className="capture-mode-option" data-guide-mode="wall_sweep" onClick={() => void beginGuidedCapture("wall_sweep")} disabled={captureBusy}>
          <strong>{CAPTURE_GUIDE_LABELS.wall_sweep}</strong>
          <small>Stand in one spot and tilt the camera up and down. Then step sideways and repeat.</small>
        </button>
        <button type="button" className="capture-mode-option" data-guide-mode="multi_height" onClick={() => void beginGuidedCapture("multi_height")} disabled={captureBusy}>
          <strong>{CAPTURE_GUIDE_LABELS.multi_height}</strong>
          <small>Walk along the walls with the camera facing into the room. Repeat at three heights.</small>
        </button>
        <button type="button" className="image-source-cancel" onClick={() => captureGuideDialogRef.current?.close()}>Cancel</button>
      </dialog>}
      <dialog ref={imageSourceDialogRef} id="image-source-picker" className="image-source-dialog" aria-labelledby="image-source-heading"
        onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
        <h2 id="image-source-heading">Select Image Data Set</h2>
        {!recapture && <p>Select at least {MIN_NEW_RECONSTRUCTION_PHOTOS} images of the same scene, or upload them as a ZIP file.</p>}
        <button type="button" data-image-source="images" onClick={() => void beginVideoSelection("images")}>Select Multiple Pictures</button>
        <button type="button" data-image-source="archive" onClick={() => void beginVideoSelection("archive")}>Selection ZIP Compressor Package</button>
        <button type="button" className="image-source-cancel" onClick={() => imageSourceDialogRef.current?.close()}>Cancel</button>
      </dialog>
      <input ref={imagesInputRef} className="hidden-input" type="file" multiple accept={recapture ? "image/jpeg,image/png" : "image/jpeg,image/png,image/webp"} onChange={event => void chooseImages(event)} />
      <input ref={archiveInputRef} className="hidden-input" type="file" accept=".zip,application/zip,application/x-zip-compressed" onChange={chooseArchive} />
      <input ref={cameraInputRef} className="hidden-input" type="file" accept="video/mp4" capture="environment" onChange={chooseFile} />
      <input ref={libraryInputRef} className="hidden-input" type="file" accept={recapture && RECAPTURE_TEST ? "video/mp4,video/quicktime,.mp4,.mov" : "video/mp4"} onChange={chooseFile} />
      <CaptureInstructions recapture={Boolean(recapture)} wallGuide={nativeFrameStageAvailable()} guideChoice={canChooseGuide} />
      {error && <div className="inline-error"><CircleAlert size={16} />{error}</div>}
      <button className="primary-button action-button" onClick={() => void submit()} disabled={!video || busy}>
        {busy ? <LoaderCircle className="spin" size={19} /> : <CloudUpload size={19} />}{phaseText}
      </button>
      {phase === "uploading" && <div className="upload-status"><div><span style={{ width: `${progress}%` }} /></div><button onClick={() => abortRef.current?.()}><Pause size={15} />Pause</button></div>}
    </section>
  );
}

function RecaptureDialog({ session, target, onClose, onSubmitted }: {
  session: Session; target: RecaptureTarget; onClose: () => void; onSubmitted: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { dialog.current?.showModal(); return () => dialog.current?.close(); }, []);
  return <dialog ref={dialog} id="recapture-dialog" className="recapture-dialog" aria-labelledby="recapture-dialog-title"
    onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}
    onClick={event => { if (event.target === event.currentTarget && !busy) onClose(); }}>
    <div className="recapture-dialog-heading"><div><h2 id="recapture-dialog-title">Rebuilding of the Reproduction</h2><p>{target.name}</p></div>
      <button type="button" className="icon-button" disabled={busy} onClick={onClose} aria-label="Close the catch."><X size={22} /></button></div>
    <p className="recapture-note">The original results are retained every time they are based on original reconstruction; only the latest results are retained, with the addition of a second one.</p>
    {target.loading ? <p role="status"><LoaderCircle className="spin" size={18} />Querying for a backup project for this task…</p>
      : target.source_id ? <CapturePanel session={session} recapture={target} onBusyChange={setBusy} onSubmitted={onSubmitted} />
      : <div className="inline-error" role="alert">{target.reason || "The task is not linked to the full reconstruction work available.PLYorSOGNo incremental replica; no alternative to other mission models or submission for reconstruction."}</div>}
  </dialog>;
}

export default function App() {
  const [session, setSession] = useState<Session | null>(() => readSession());
  const [tab, setTab] = useState<"capture" | "jobs">(RECAPTURE_TEST ? "jobs" : "capture");
  const [recaptureSources, setRecaptureSources] = useState<RecaptureSource[]>([]);
  const [recaptureTarget, setRecaptureTarget] = useState<RecaptureTarget | null>(null);
  const [recaptureRefresh, setRecaptureRefresh] = useState(0);
  const [recaptureNotice, setRecaptureNotice] = useState(false);
  const [datasets, setDatasets] = useState<PlatformDataset[]>([]);
  const [selectedDataset, setSelectedDataset] = useState<PlatformDataset | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const deletedDatasetIdsRef = useRef(new Set<number>());
  const pendingRerunsRef = useRef(new Map<number, PendingRerun>());
  const rerunRefreshTimerRef = useRef<number | null>(null);
  const currentSessionRef = useRef(session);
  const refreshingSessionRef = useRef<Session | null>(null);
  currentSessionRef.current = session;
  const receiveRecaptureSources = useCallback((sources: RecaptureSource[]) => {
    if (currentSessionRef.current === session) setRecaptureSources(sources);
  }, [session]);

  const clearSession = useCallback(() => {
    currentSessionRef.current = null;
    deletedDatasetIdsRef.current.clear();
    pendingRerunsRef.current.clear();
    if (rerunRefreshTimerRef.current != null) window.clearTimeout(rerunRefreshTimerRef.current);
    rerunRefreshTimerRef.current = null;
    localStorage.removeItem(SESSION_KEY);
    setSession(null);
    setDatasets([]);
    setSelectedDataset(null);
    setLoadError(null);
    setRecaptureTarget(null);
    setRecaptureSources([]);
    setRecaptureNotice(false);
  }, []);

  const refresh = useCallback(async () => {
    if (!session || refreshingSessionRef.current === session) return;
    refreshingSessionRef.current = session;
    setLoading(true);
    setLoadError(null);
    try {
      const loaded = await listDatasets(session);
      // A response belonging to a logged-out account must never replace the
      // current account's rows or clear a newer login.
      if (currentSessionRef.current !== session) return;
      const nextDatasets = loaded.filter((item) => !deletedDatasetIdsRef.current.has(item.dataset_id)).map(item => {
        const pending = pendingRerunsRef.current.get(item.dataset_id);
        return pending ? reconcileRerunDataset(item, pending) : item;
      });
      setDatasets(nextDatasets);
      setSelectedDataset((current) => current ? nextDatasets.flatMap(item => item.latest_recapture
        ? [item, item.latest_recapture] : [item]).find(item => item.dataset_id === current.dataset_id) ?? current : null);
    } catch (caught) {
      if (currentSessionRef.current !== session) return;
      if (caught instanceof ApiError && caught.status === 401) clearSession();
      else setLoadError("Could not close temporary folder: %s: " + errorText(caught));
    } finally {
      if (refreshingSessionRef.current === session) refreshingSessionRef.current = null;
      if (currentSessionRef.current === session) setLoading(false);
    }
  }, [clearSession, session]);

  useEffect(() => { if (session) void refresh(); }, [refresh, session]);
  const hasActive = useMemo(
    () => datasets.some(dataset => [dataset, dataset.latest_recapture].some(item => item
      && (item.processing_status === "processing" || item.processing_status === "pending"))),
    [datasets],
  );
  useEffect(() => {
    if (!session || !hasActive) return;
    const timer = window.setInterval(() => void refresh(), 60_000);
    return () => window.clearInterval(timer);
  }, [hasActive, refresh, session]);
  useEffect(() => () => {
    if (rerunRefreshTimerRef.current != null) window.clearTimeout(rerunRefreshTimerRef.current);
  }, []);

  useEffect(() => {
    if (!session) return;
    const onResume = () => { if (document.visibilityState !== "hidden") void refresh(); };
    window.addEventListener("focus", onResume);
    document.addEventListener("visibilitychange", onResume);
    return () => {
      window.removeEventListener("focus", onResume);
      document.removeEventListener("visibilitychange", onResume);
    };
  }, [refresh, session]);

  if (!session) {
    return <LoginScreen onLogin={async (next) => {
      const platformSession = platformSessionForStorage(next);
      localStorage.setItem(SESSION_KEY, JSON.stringify(platformSession));
      setSession(platformSession);
    }} />;
  }

  const logout = async () => {
    try { await platformLogout(session); } catch { /* Local logout still clears expired sessions. */ }
    clearSession();
  };

  const onDeleted = (datasetId: number) => {
    deletedDatasetIdsRef.current.add(datasetId);
    pendingRerunsRef.current.delete(datasetId);
    setDatasets((current) => current.filter((item) => item.dataset_id !== datasetId));
    setSelectedDataset((current) => current?.dataset_id === datasetId ? null : current);
    try {
      const raw = localStorage.getItem(PENDING_UPLOAD_KEY);
      const pending = raw ? JSON.parse(raw) as PendingUpload : null;
      if (pending?.platformBaseUrl === session.platformBaseUrl && pending.username === session.username
        && pending.reservation?.dataset_id === datasetId) localStorage.removeItem(PENDING_UPLOAD_KEY);
    } catch { /* An invalid resume record is not needed after deletion. */ }
  };

  const onRerun = (dataset: PlatformDataset, job?: ProcessingRerun) => {
    if (currentSessionRef.current !== session) return;
    const pending: PendingRerun = { previousJobId: dataset.processing_job_id ?? null, job, submittedAt: new Date().toISOString() };
    pendingRerunsRef.current.set(dataset.dataset_id, pending);
    setDatasets(current => current.map(item => item.dataset_id === dataset.dataset_id ? reconcileRerunDataset(item, pending) : item));
    setSelectedDataset(null);
    setTab("jobs");
    if (rerunRefreshTimerRef.current != null) window.clearTimeout(rerunRefreshTimerRef.current);
    rerunRefreshTimerRef.current = window.setTimeout(() => { rerunRefreshTimerRef.current = null; void refresh(); }, 2000);
  };

  const openRecapture = async (dataset: PlatformDataset) => {
    const rootId = dataset.recapture_root_dataset_id ?? dataset.dataset_id;
    const target: RecaptureTarget = {name: `${dataset.name} · Original data set ${rootId}`, dataset_id: rootId, task_id: dataset.task_id};
    if (RECAPTURE_TEST) {
      setRecaptureTarget({...target, source_id: sourceForDataset(recaptureSources,dataset)?.source_id});
      return;
    }
    setRecaptureTarget({...target, loading:true});
    try {
      const source = await getPlatformRecaptureSource(session, rootId);
      if (source.dataset_id !== rootId) throw new Error("The project returned from the platform is not an original task");
      setRecaptureTarget(current => current?.dataset_id === rootId && currentSessionRef.current === session
        ? {...target, source_id:source.available ? source.source_job_id : undefined, reason:source.reason} : current);
    } catch (error) {
      if (currentSessionRef.current !== session) return;
      const reason = error instanceof ApiError && error.status === 404 ? "The platform ’ s back-up interface has not yet been opened and the platform is requested to test it once it has been completed; the original photo upload and reprocessing is not affected." : errorText(error);
      setRecaptureTarget(current => current?.dataset_id === rootId ? {...target,reason} : current);
    }
  };

  return (
    <main className={`app-shell${RECAPTURE_TEST ? " recapture-test" : ""}`}>
      <header className="topbar"><div><span className="mini-brand"><Sparkles size={18} /></span><span><b>{RECAPTURE_TEST ? "SplatCapture A complementary test." : "SplatCapture Cloud"}</b><small>{session.username} · Cloud platform</small></span></div><button onClick={() => void logout()} aria-label="Exit"><LogOut size={19} /></button></header>
      <div className="content">
        {loadError && <div className="inline-error"><CircleAlert size={16} />{loadError}</div>}
        {RECAPTURE_ENABLED && recaptureNotice && <p className="inline-notice" role="status">The backup has been submitted and the server will continue to process it. The new results will be shown in the mission log and the original model will be maintained.</p>}
        {tab === "capture"
          ? <CapturePanel session={session} onSubmitted={() => { setTab("jobs"); void refresh(); }} />
          : <><CloudHistory session={session} datasets={datasets} loading={loading} onRefresh={() => void refresh()} onOpen={setSelectedDataset} onDeleted={onDeleted}
            onCloned={dataset => {
              if (currentSessionRef.current !== session) return;
              setDatasets(previous => [dataset, ...previous.filter(row => row.dataset_id !== dataset.dataset_id)]);
              setSelectedDataset(dataset); setTab("jobs"); void refresh();
            }}
            onVersionUpdated={dataset => {
              if (currentSessionRef.current === session && !deletedDatasetIdsRef.current.has(dataset.dataset_id)) {
                setSelectedDataset(current => current?.dataset_id === dataset.dataset_id ? dataset : current);
              }
            }}
            onRecaptureDeleted={(root, childId) => {
              if (currentSessionRef.current !== session) return;
              deletedDatasetIdsRef.current.add(childId);
              setSelectedDataset(current => current?.dataset_id === childId ? root : current);
              setDatasets(previous => previous.map(row => row.latest_recapture?.dataset_id === childId ? { ...row, latest_recapture: null } : row));
              void refresh();
            }}
            onRerun={onRerun} onSessionExpired={clearSession} onRecapture={RECAPTURE_ENABLED ? dataset => void openRecapture(dataset) : undefined} />
            {RECAPTURE_TEST && <RecapturePanel key={`${session.customerId}:${session.username}`} session={session}
              onSources={receiveRecaptureSources} onRecapture={setRecaptureTarget} refreshVersion={recaptureRefresh} />}</>}
      </div>
      <nav className="bottom-nav">
        <button className={tab === "capture" ? "active" : ""} onClick={() => setTab("capture")}><Camera size={22} /><span>Capture</span></button>
        <button className={tab === "jobs" ? "active" : ""} onClick={() => setTab("jobs")}><History size={22} /><span>Jobs</span>{hasActive && <i />}</button>
      </nav>
      {RECAPTURE_ENABLED && recaptureTarget && <RecaptureDialog key={`${session.customerId}:${session.username}:${recaptureTarget.dataset_id ?? recaptureTarget.source_id}`}
        session={session} target={recaptureTarget} onClose={() => setRecaptureTarget(null)} onSubmitted={() => {
          if (currentSessionRef.current !== session) return;
          setRecaptureTarget(null); setRecaptureNotice(true); setRecaptureRefresh(value => value + 1); setTab("jobs");
          if (RECAPTURE_PLATFORM && !RECAPTURE_TEST) void refresh();
        }} />}
      {selectedDataset && <CloudJobDetail key={`${selectedDataset.dataset_id}:${selectedDataset.processing_job_id ?? "legacy"}`} session={session} dataset={selectedDataset} onClose={() => setSelectedDataset(null)} />}
    </main>
  );
}
