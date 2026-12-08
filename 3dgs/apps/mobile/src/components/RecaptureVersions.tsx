import { useEffect, useRef, useState } from "react";
import { Camera, ChevronDown, CopyPlus, LoaderCircle, Trash2 } from "lucide-react";
import { ApiError, cloneRecaptureAsNew, deleteRecaptureVersion, getCloudDataset, getDatasetResultFiles, getRecaptureSummary } from "../api";
import { clearCloudDatasetCache } from "../cloudMedia";
import { clearCloneDraft, prepareCloneDraft, readCloneDraft, recaptureRunning, saveCloneResult } from "../recaptureManagement";
import type { CloneDraft } from "../recaptureManagement";
import type { PlatformDataset, RecaptureSummary, RecaptureVersion, Session } from "../types";

export function RecaptureVersions({ session, root, onOpen, onCloned, onRemoved, onUpdated, onSessionExpired }: {
  session: Session; root: PlatformDataset;
  onOpen: (dataset: PlatformDataset) => void;
  onCloned: (dataset: PlatformDataset) => void;
  onRemoved: (root: PlatformDataset, datasetId: number) => void;
  onUpdated: (dataset: PlatformDataset) => void;
  onSessionExpired: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [summary, setSummary] = useState<RecaptureSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [target, setTarget] = useState<{ mode: "clone" | "delete"; version: RecaptureVersion } | null>(null);
  const [name, setName] = useState("");
  const [draft, setDraft] = useState<CloneDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const openedId = useRef<number | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const [denied, setDenied] = useState({ clone: false, delete: false });
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const fail = (caught: unknown) => {
    if (!mounted.current) return;
    if (caught instanceof ApiError && caught.status === 401) onSessionExpired();
    else setError(caught instanceof Error ? caught.message : String(caught));
  };
  const refresh = async () => {
    setLoading(true);
    try {
      const next = await getRecaptureSummary(session, root.dataset_id);
      if (!mounted.current) return;
      setSummary(next);
      if (openedId.current && next.versions.some(row => row.dataset_id === openedId.current)) {
        const updated = await getCloudDataset(session, openedId.current);
        if (mounted.current) onUpdated(updated);
      }
    } catch (caught) { fail(caught); }
    finally { if (mounted.current) setLoading(false); }
  };
  useEffect(() => {
    if (!expanded) return;
    setError(null); void refresh();
    const timer = window.setInterval(() => { if (!inFlight.current) void refresh(); }, 30_000);
    return () => window.clearInterval(timer);
    // The summary is lazy-loaded; other cards never download all versions.
  }, [expanded, root.dataset_id, session]);
  useEffect(() => {
    if (target) { if (!dialog.current?.open) dialog.current?.showModal(); }
    else dialog.current?.close();
  }, [target]);
  const open = async (version: RecaptureVersion) => {
    if (inFlight.current) return;
    inFlight.current = true; setError(null);
    try {
      const dataset = version.is_original ? root : await getCloudDataset(session, version.dataset_id);
      if (mounted.current) { openedId.current = version.dataset_id; onOpen(dataset); }
    } catch (caught) { fail(caught); }
    finally { inFlight.current = false; }
  };
  const choose = (mode: "clone" | "delete", version: RecaptureVersion) => {
    if (inFlight.current || version.is_original || version.dataset_id === root.dataset_id) return;
    setError(null); setNotice(null);
    try {
      const pending = mode === "clone" ? readCloneDraft(session, root.dataset_id, version.dataset_id) : null;
      setDraft(pending); setName(pending?.name ?? `${version.name.replace(/[\\/]/g, "-").slice(0, 270)} · Independent reconstruction`);
      setTarget({ mode, version });
    } catch (caught) { fail(caught); }
  };
  const confirm = async () => {
    if (!target || inFlight.current) return;
    inFlight.current = true; setBusy(true); setError(null);
    const childId = target.version.dataset_id;
    try {
      if (target.mode === "clone") {
        let pending = prepareCloneDraft(session, root.dataset_id, childId, name);
        setDraft(pending);
        if (!pending.result) {
          const result = await cloneRecaptureAsNew(session, root.dataset_id, childId, pending);
          pending = saveCloneResult(session, root.dataset_id, childId, pending, result);
          if (mounted.current) setDraft(pending);
        }
        const dataset = await getCloudDataset(session, pending.result!.new_dataset_id);
        if (!mounted.current) return;
        clearCloneDraft(session, root.dataset_id, childId);
        setTarget(null); setNotice(`Created a stand-alone data set ${dataset.dataset_id}Start standard reconstruction.`); onCloned(dataset);
      } else {
        // Resolve only this child's file IDs before irreversible deletion.
        const files = await getDatasetResultFiles(session, childId);
        await deleteRecaptureVersion(session, root.dataset_id, childId);
        if (!mounted.current) return;
        clearCloneDraft(session, root.dataset_id, childId);
        openedId.current = null; setTarget(null); onRemoved(root, childId);
        try { await clearCloudDatasetCache(files); setNotice(`Recapture version ${childId} Deleted, the original result is unaffected.`); }
        catch { setNotice("The catch-up version has been deleted and the machine cache clean-up is not complete; no request for deletion will be submitted again."); }
        await refresh();
      }
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 403) setDenied(previous => ({ ...previous, [target.mode]: true }));
      if (caught instanceof ApiError && [404, 409].includes(caught.status)) void refresh();
      fail(caught);
    } finally { inFlight.current = false; if (mounted.current) setBusy(false); }
  };
  const versions = summary?.versions.filter(version => !version.is_original) ?? [];
  return <section className="recapture-versions" aria-label={`Dataset ${root.dataset_id} Recapture version`}>
    <button className="recapture-versions-toggle" type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
      <Camera size={17}/><span>Recapture version</span>
      <ChevronDown size={17} className={expanded ? "expanded" : ""}/>
    </button>
    {expanded && <div className="recapture-version-list">
      {loading && !summary && <p className="inline-notice"><LoaderCircle className="spin" size={16}/> Reading Version</p>}
      {versions.map(version => <article className="recapture-version" key={version.dataset_id} data-version-id={version.dataset_id}>
        <button className="recapture-version-open" type="button" aria-label={`View complementary versions ${version.dataset_id}: ${version.name}`} onClick={() => void open(version)}>
          <b>{version.name.trim() || "Recapture version"}</b>
          <small>Recapture #{version.dataset_id}</small>
        </button>
        {!version.is_original && <div className="recapture-version-actions">
          {session.canUpdateFiles !== false && !denied.clone && <button type="button" disabled={busy} onClick={() => choose("clone", version)}><CopyPlus size={15}/>Process as a new data set</button>}
          {session.canDeleteFiles !== false && !denied.delete && <button type="button" className="danger" disabled={busy} onClick={() => choose("delete", version)}><Trash2 size={15}/>Delete</button>}
        </div>}
      </article>)}
      {summary && versions.length === 0 && <p className="inline-notice">Unfinished version</p>}
      {notice && <p className="inline-notice" role="status">{notice}</p>}
      {error && !target && <p className="inline-error" role="alert">{error}<button type="button" onClick={() => void refresh()}>Refresh</button></p>}
    </div>}
    {target && <dialog ref={dialog} className="cloud-rerun-dialog recapture-manage-dialog" onCancel={event => { if (inFlight.current) event.preventDefault(); }}
      onClose={() => { if (!inFlight.current) setTarget(null); }} aria-label={target?.mode === "clone" ? "Process as a new data set" : "Remove Backup Version"}>
      <h2>{target?.mode === "clone" ? "Process as a new data set" : "Delete this by-election version?"}</h2>
      {target?.mode === "clone" ? <>
        <p>Only the original video or photo set of the re-emergence was used for independent reconstruction and did not contain the material of the original mission and did not need to be re-published.</p>
        <label>Name of the new data set<input aria-label="Name of the new data set" value={name} maxLength={300} disabled={busy || !!draft} onChange={event => setName(event.target.value)}/></label>
        <p>Standard Reconstruction · The original mission and the catch-up result were retained.</p>
        {draft && <p className="inline-notice">{draft.result ? `Created Data Set ${draft.result.new_dataset_id}, retry only to refresh the task.` : "This operation number has been saved and retrying will not be created again."}</p>}
      </> : <p>{target && recaptureRunning(target.version) ? "The by-election version is still being rebuilt. The deletion will cancel the task and clean up the original document and reconstruction results of the version." : "The original document and the reconstruction results of the by-election version will be permanently deleted."}The original task and the rest of the by-election version were not affected and the deletion could not be restored.</p>}
      {error && <p className="inline-error" role="alert">{error}</p>}
      <div className="cloud-rerun-actions"><button type="button" disabled={busy} onClick={() => setTarget(null)}>Cancel</button>
        <button type="button" className={target?.mode === "delete" ? "cloud-delete-confirm" : "cloud-rerun-confirm"} disabled={busy} onClick={() => void confirm()}>
          {busy ? <><LoaderCircle className="spin" size={16}/>Presenting</> : target?.mode === "clone" ? draft?.result ? "View New Tasks" : "Starting independent reconstruction" : "Confirm Delete"}
        </button></div>
    </dialog>}
  </section>;
}
