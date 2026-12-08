import requirements from "../../../services/backend/src/gsplat_service/photo_requirements.json";

export const MIN_NEW_RECONSTRUCTION_PHOTOS = requirements.new_reconstruction_minimum;

export function checkNewPhotoCount(count: number): void {
  if (count < MIN_NEW_RECONSTRUCTION_PHOTOS) {
    throw new Error(`At least. ${MIN_NEW_RECONSTRUCTION_PHOTOS} A picture of the same scene. ${count} Chang. Please by-election before uploading.`);
  }
}

type ReadRange = (offset: number, length: number) => Promise<Blob>;
const MAX_METADATA_BYTES = 16 * 1024 * 1024;
const NATIVE_READ_BYTES = 1024 * 1024;

// Read metadata only, without inflating any entries or reading the whole ZIP
// across the mobile bridge. Use the same reader for browser and native files.
export async function countArchivePhotos(size: number, read: ReadRange): Promise<number> {
  const { Reader, ZipReader } = await import("@zip.js/zip.js/lib/zip-core-external.js");
  class ArchiveReader extends Reader<undefined> {
    constructor() { super(undefined); this.size = size; }
    async readUint8Array(offset: number, length: number) {
      if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length)
          || offset < 0 || offset > size || length < 0 || length > MAX_METADATA_BYTES) {
        throw new Error("Invalid ZIP metadata range");
      }
      const bytes = new Uint8Array(Math.min(length, size - offset));
      for (let start = 0; start < bytes.length; start += NATIVE_READ_BYTES) {
        const amount = Math.min(bytes.length - start, NATIVE_READ_BYTES);
        const chunk = await (await read(offset + start, amount)).arrayBuffer();
        if (chunk.byteLength !== amount) throw new Error("Incomplete ZIP metadata");
        bytes.set(new Uint8Array(chunk), start);
      }
      return bytes;
    }
  }

  const zip = new ZipReader(new ArchiveReader());
  const names = new Set<string>();
  try {
    let entries = 0;
    for await (const entry of zip.getEntriesGenerator()) {
      if (++entries > 20_000) throw new Error("Too many ZIP entries");
      const parts = entry.filename.split("/").filter(part => part && part !== ".");
      const name = parts.at(-1) ?? "";
      if (entry.directory || name.startsWith(".") || parts.includes("__MACOSX")) continue;
      if (!/\.(jpe?g|png|webp)$/i.test(name)) continue;
      if (!entry.uncompressedSize || entry.encrypted || parts.includes("..") || /^\/|[\\:]/.test(entry.filename)
          || ((entry.externalFileAttributes >>> 16) & 0xf000) === 0xa000) continue;
      names.add(name.toLowerCase());
    }
  } catch {
    throw new Error("Could not close temporary folder: %s ZIP, please confirm that the compression package is complete and unencrypted.");
  } finally { await zip.close(); }
  return names.size;
}
