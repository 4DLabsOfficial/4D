import type { RecaptureClone, RecaptureVersion, Session } from "./types";

export interface CloneDraft { name: string; request_id: string; result?: RecaptureClone }

export function recaptureRunning(version: RecaptureVersion): boolean {
  return ["pending", "running"].includes(version.latest_job?.status ?? "")
    || ["queued", "running", "retry_wait"].includes(version.latest_job?.lifecycle_status ?? "");
}

function key(session: Session, rootId: number, childId: number): string {
  return "splat-recapture-clone-v1:" + JSON.stringify([session.platformBaseUrl, session.customerId, session.username, rootId, childId]);
}

export function readCloneDraft(session: Session, rootId: number, childId: number): CloneDraft | null {
  const raw = localStorage.getItem(key(session, rootId, childId));
  if (!raw) return null;
  const body = JSON.parse(raw) as CloneDraft;
  if (typeof body.name !== "string" || typeof body.request_id !== "string") throw new Error("This creation record is invalid. Do not repeat");
  return body;
}

export function prepareCloneDraft(session: Session, rootId: number, childId: number, name: string): CloneDraft {
  const old = readCloneDraft(session, rootId, childId);
  if (old) return old; // An ambiguous previous operation always keeps its UUID and payload.
  name = name.trim();
  if (!name || [...name].length > 300 || /[\\/]/.test(name)) throw new Error("Name cannot be empty, more than300Character or slash");
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6]! & 15) | 64; bytes[8] = (bytes[8]! & 63) | 128;
  const hex = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
  const draft = { name, request_id: `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}` };
  // Persist intent BEFORE POST, including on native patched fetch timeouts.
  localStorage.setItem(key(session, rootId, childId), JSON.stringify(draft));
  return draft;
}

export function saveCloneResult(session: Session, rootId: number, childId: number, draft: CloneDraft, result: RecaptureClone): CloneDraft {
  const next = { ...draft, result };
  localStorage.setItem(key(session, rootId, childId), JSON.stringify(next));
  return next;
}

export function clearCloneDraft(session: Session, rootId: number, childId: number): void {
  localStorage.removeItem(key(session, rootId, childId));
}
