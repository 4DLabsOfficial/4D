import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Box, Camera, RefreshCw } from "lucide-react";
import type { Session } from "../types";
import { RECAPTURE_BASE, recaptureRequest, recaptureStage } from "../recapture";
import type { RecaptureJob, RecaptureSource, RecaptureTarget } from "../recapture";
const GaussianViewer = lazy(() => import("./GaussianViewer").then(module => ({ default: module.GaussianViewer })));

/** Retained projects and derived jobs live alongside the platform cards. */
export function RecapturePanel({ session, onSources, onRecapture, refreshVersion }: {
  session: Session; onSources: (sources: RecaptureSource[]) => void;
  onRecapture: (target: RecaptureTarget) => void; refreshVersion: number;
}) {
  const [sources, setSources] = useState<RecaptureSource[]>([]);
  const [jobs, setJobs] = useState<RecaptureJob[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [viewer, setViewer] = useState<{ url: string; bytes: number; job: string; original: boolean } | null>(null);
  const alive = useRef(true);
  const inFlight = useRef(false);
  const refresh = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const [available, history] = await Promise.all([
        recaptureRequest<{ sources: RecaptureSource[] }>(session, "/sources"),
        recaptureRequest<{ jobs: RecaptureJob[] }>(session, "/jobs"),
      ]);
      if (!alive.current) return;
      setSources(available.sources); onSources(available.sources); setJobs(history.jobs); setError(null);
    } catch (caught) { if (alive.current) setError(caught instanceof Error ? caught.message : "Failed to read catch job"); }
    finally { inFlight.current = false; }
  }, [session, onSources]);
  useEffect(() => {
    alive.current = true;
    void refresh();
    const interval = window.setInterval(() => void refresh(), 5000);
    return () => { alive.current = false; clearInterval(interval); };
  }, [refresh]);
  useEffect(() => { void refresh(); }, [refresh, refreshVersion]);

  const openModel = async (job: string, original = false) => {
    try {
      const ticket = await recaptureRequest<{ path: string; bytes: number }>(session, `/${original ? "sources" : "jobs"}/${job}/model-ticket`, { method: "POST" });
      if (alive.current) setViewer({ url: RECAPTURE_BASE + ticket.path, bytes: ticket.bytes, job, original });
    } catch (caught) { if (alive.current) setError(caught instanceof Error ? caught.message : "Model not available for now"); }
  };
  const derived = new Set(jobs.map(job => job.derived_source_id).filter(Boolean));
  const roots = sources.filter(source => !derived.has(source.source_id));

  return <section className="recapture-panel">
    <div className="recapture-history-heading"><h2>Back-up test records.</h2><button className="icon-button" aria-label="Refresh the record." onClick={() => void refresh()}><RefreshCw size={18} /></button></div>
    <p className="recapture-note">Independent testing area, original project and original results remain.</p>
    {error && <div className="inline-error" role="alert">{error}</div>}
    <div className="job-list">
      {roots.map(source => <article className="job-card" data-source-id={source.source_id} key={source.source_id}>
        <button className="job-card-open" onClick={() => void openModel(source.source_id, true)}><span className="job-icon"><Box size={22} /></span>
          <span className="job-copy"><b>{source.name}</b><small>Complete project saved · Original Model</small><small className="job-id">{source.source_id}</small></span><span className="job-percent">Completed</span></button>
        <div className="job-card-actions"><button type="button" onClick={() => void openModel(source.source_id, true)}>View Models</button>
          <button type="button" className="job-recapture" aria-label={`Recapture ${source.name}`} aria-haspopup="dialog" aria-controls="recapture-dialog"
            onClick={() => onRecapture({ name: source.name, source_id: source.source_id, dataset_id: source.dataset_id })}><Camera size={16} /><span>Recapture</span></button></div>
      </article>)}
      {jobs.map(job => <article className="job-card recapture-job-card" data-recapture-job-id={job.job_id} key={job.job_id}>
        <div className="recapture-job-summary"><b>{job.filename}</b><small className="job-id">{job.job_id}</small>
          <p>{recaptureStage(job.stage)} · {job.progress.toFixed(1)}%</p><progress max={100} value={job.progress} />
          <p>Actual processing {(job.processing_seconds / 60).toFixed(1)} min · Wait. {(job.queue_wait_seconds / 60).toFixed(1)} min</p>
          {job.registered_new_images != null && <p>New Registration {job.registered_new_images} Chang! · Total {job.registered_total_images} Chang! · {job.gaussians?.toLocaleString()} Goss.</p>}
          {job.error && <p className="inline-error">{job.error}</p>}</div>
        <div className="job-card-actions">
          {job.status === "completed" && <button type="button" onClick={() => void openModel(job.job_id)}>View Models</button>}
          <button type="button" className="job-recapture" aria-label={`Go on, get back on the camera. ${job.filename}`} aria-haspopup="dialog" aria-controls="recapture-dialog"
            disabled={job.status !== "completed" || !job.derived_source_id} onClick={() => onRecapture({name: job.filename, source_id: job.derived_source_id})}><Camera size={16} /><span>Recapture</span></button>
          {!["completed", "failed", "cancelled", "interrupted"].includes(job.status) && <button type="button" disabled={job.status === "cancelling"} onClick={() => {
            if (window.confirm("Stop this by-election? The original model won’t be deleted.")) void recaptureRequest(session, `/jobs/${job.job_id}/cancel`, { method: "POST" }).then(() => refresh()).catch(error => setError(String(error)));
          }}>Undo the catch.</button>}
        </div>
      </article>)}
    </div>
    {!roots.length && !jobs.length && !error && <p className="recapture-note">There’s no refilling of the project and the record.</p>}
    {viewer && <div className="recapture-viewer"><button className="secondary-button" onClick={() => setViewer(null)}>Close{viewer.original ? "Original Model" : "Backup Model"}</button><Suspense fallback={<p>Loading3DViewer…</p>}><GaussianViewer key={viewer.url} url={viewer.url} totalBytes={viewer.bytes} filename="model.ply" onRetry={() => void openModel(viewer.job, viewer.original)} /></Suspense></div>}
  </section>;
}
