import { Capacitor, registerPlugin } from "@capacitor/core";
import type { PluginListenerHandle } from "@capacitor/core";
import { getFileDownload, platformUrl } from "./api";
import type { CloudResultFile, Session } from "./types";

export interface ModelDownloadProgress { loadedBytes: number; totalBytes: number; percent: number }

interface CloudResultsPlugin {
  prepareModel(options: { url: string; cacheKey: string; expectedBytes: number; requestId: string; refresh: boolean }): Promise<{ path: string }>;
  cancelModel(options: { requestId: string }): Promise<void>;
  openDownload(options: { url: string }): Promise<void>;
  thumbnail(options: { url: string; cacheKey: string }): Promise<{ dataUrl: string }>;
  clearFiles(options: { fileIds: number[] }): Promise<void>;
  addListener(event: "modelDownloadProgress", callback: (event: ModelDownloadProgress & { requestId: string }) => void): Promise<PluginListenerHandle>;
}

const CloudResults = registerPlugin<CloudResultsPlugin>("CloudResults");
const removedFiles = new Set<number>();
const browserModels = new Map<number, Set<string>>();
function requireLive(file: CloudResultFile): void {
  if (removedFiles.has(file.file_id)) throw new Error("The version has been deleted, see the original results");
}

export async function clearCloudDatasetCache(files: CloudResultFile[]): Promise<void> {
  const fileIds = [...new Set(files.map(file => file.file_id))];
  if (fileIds.some(id => !Number.isSafeInteger(id) || id <= 0)) throw new Error("File number is invalid");
  for (const id of fileIds) {
    removedFiles.add(id);
    for (const url of browserModels.get(id) ?? []) URL.revokeObjectURL(url);
    browserModels.delete(id);
  }
  if (fileIds.length && Capacitor.isNativePlatform() && Capacitor.isPluginAvailable("CloudResults")) {
    await CloudResults.clearFiles({ fileIds });
  }
}

export async function requestCloudThumbnail(session: Session, file: CloudResultFile, revision?: number): Promise<{ url: string; video: boolean }> {
  requireLive(file);
  const { url } = await getFileDownload(session, file.file_id);
  validUrl(url);
  if (file.kind === "source_thumbnail") return { url, video: false };
  if (Capacitor.isNativePlatform() && Capacitor.isPluginAvailable("CloudResults")) {
    const cacheKey = `file-${file.file_id}-${file.size_bytes}-${file.content_md5 ?? "no-md5"}${revision ? `-job-${revision}` : ""}`;
    const result = await CloudResults.thumbnail({ url, cacheKey });
    requireLive(file);
    return { url: result.dataUrl, video: false };
  }
  return { url, video: true };
}

function validUrl(url: string): string {
  if (!/^https?:\/\//i.test(url)) throw new Error("Invalid file address returned by platform");
  return url;
}

export async function requestCloudModel(
  session: Session,
  file: CloudResultFile,
  options: { signal: AbortSignal; refresh: boolean; onProgress: (progress: ModelDownloadProgress) => void; revision?: number },
): Promise<string> {
  requireLive(file);
  if (!Capacitor.isNativePlatform()) return requestBrowserModel(session, file, options);
  const { url } = await getFileDownload(session, file.file_id);
  validUrl(url);
  options.signal.throwIfAborted();
  if (!Capacitor.isPluginAvailable("CloudResults")) throw new Error("Please overwrite the installation of new clouds App View the model later");
  const requestId = crypto.randomUUID();
  const cacheKey = `file-${file.file_id}-${file.size_bytes}-${file.content_md5 ?? "no-md5"}${options.revision ? `-job-${options.revision}` : ""}`;
  const listener = await CloudResults.addListener("modelDownloadProgress", (event) => {
    if (event.requestId === requestId && !options.signal.aborted) options.onProgress(event);
  });
  const cancel = () => { void CloudResults.cancelModel({ requestId }).catch(() => {}); };
  options.signal.addEventListener("abort", cancel, { once: true });
  try {
    options.signal.throwIfAborted();
    const result = await CloudResults.prepareModel({ url, cacheKey, expectedBytes: file.size_bytes, requestId, refresh: options.refresh });
    options.signal.throwIfAborted();
    requireLive(file);
    return Capacitor.convertFileSrc(result.path);
  } finally {
    options.signal.removeEventListener("abort", cancel);
    await listener.remove();
  }
}

async function requestBrowserModel(
  session: Session,
  file: CloudResultFile,
  options: { signal: AbortSignal; refresh: boolean; onProgress: (progress: ModelDownloadProgress) => void },
): Promise<string> {
  if (!Number.isSafeInteger(file.file_id) || file.file_id <= 0) throw new Error("Model file number invalid");
  const endpoint = new URL(platformUrl(session.platformBaseUrl, `/api/files/${file.file_id}/content`), window.location.href);
  if (endpoint.origin !== window.location.origin) throw new Error("Please view the interactive model from the cloud web portal.");
  const response = await fetch(endpoint, {
    headers: { Authorization: `Bearer ${session.token}` },
    signal: options.signal, cache: "no-store", credentials: "omit",
  });
  if (!response.ok) {
    if (response.status === 401) throw new Error("Login expired, please re-entry");
    if (response.status === 403) throw new Error("Current account does not have access to the model");
    if (response.status === 404) throw new Error("The cloud model file does not exist. Please refresh the task");
    throw new Error(`Model download service is not available for the time being (${response.status})Try again.`);
  }
  if (!response.body) throw new Error("Model download response empty");
  const expected = Number(file.size_bytes) > 0 ? Number(file.size_bytes) : 0;
  const reported = Number(response.headers.get("Content-Length")) || 0;
  const total = expected || reported;
  const reader = response.body.getReader();
  const chunks: BlobPart[] = [];
  let loaded = 0;
  try {
    while (true) {
      options.signal.throwIfAborted();
      const { done, value } = await reader.read();
      if (done) break;
      loaded += value.byteLength;
      if (total && loaded > total) throw new Error("Model file does not match size. Please refresh the task and try again");
      chunks.push(value);
      options.onProgress({ loadedBytes: loaded, totalBytes: total, percent: total ? Math.min(100, loaded * 100 / total) : 0 });
    }
    options.signal.throwIfAborted();
    if (!loaded || (total && loaded !== total)) throw new Error("The model download is incomplete, please redownload");
    requireLive(file);
    const url = URL.createObjectURL(new Blob(chunks, { type: "application/octet-stream" }));
    const urls = browserModels.get(file.file_id) ?? new Set<string>(); urls.add(url); browserModels.set(file.file_id, urls);
    options.onProgress({ loadedBytes: loaded, totalBytes: loaded, percent: 100 });
    return url;
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export async function openCloudDownload(session: Session, file: CloudResultFile): Promise<void> {
  // Open the browser window synchronously with the click, not after an await.
  // Android uses its system browser instead of a blank WebView popup.
  const native = Capacitor.isNativePlatform() && Capacitor.isPluginAvailable("CloudResults");
  const popup = native ? null : window.open("", "_blank");
  if (popup) popup.opener = null;
  try {
    const { url } = await getFileDownload(session, file.file_id);
    validUrl(url);
    if (native) await CloudResults.openDownload({ url });
    else if (popup) popup.location.replace(url);
    else throw new Error("Allow browser to open file download window");
  } catch (error) {
    popup?.close();
    throw error;
  }
}
