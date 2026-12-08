/** Uncompressed ZIP using Blob/File parts; never buffer the whole dataset in JS. */
const crcTable = Uint32Array.from({ length: 256 }, (_, n) => {
  let value = n;
  for (let k = 0; k < 8; k++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
  return value >>> 0;
});

async function crc32(file: File): Promise<number> {
  let crc = 0xffffffff;
  const reader = file.stream().getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      for (const byte of value) crc = (crc >>> 8) ^ crcTable[(crc ^ byte) & 255];
    }
  } finally { reader.releaseLock(); }
  return (crc ^ 0xffffffff) >>> 0;
}

export async function packImages(files: File[], progress: (percent: number) => void): Promise<File> {
  if (files.length < 2 || files.length > 10000) throw new Error("Choose2to10000A photo.");
  if (files.some(f => !/\.(jpe?g|png|webp)$/i.test(f.name))) throw new Error("Photos only supportJPG, PNG, WebP");
  const names = files.map(f => f.name.toLowerCase());
  if (new Set(names).size !== names.length) throw new Error("Please select a picture of the scene.");
  const encoder = new TextEncoder();
  const local: BlobPart[] = [];
  const central: BlobPart[] = [];
  let offset = 0;
  let centralSize = 0;
  const total = files.reduce((n, f) => n + f.size, 0);
  if (total + files.length * 1024 >= 0xffffffff) throw new Error("Select the upper limit for multiple photo packs4GB, please upload the larger data set to the readyZIP");
  let processed = 0;
  for (const file of files) {
    const name = encoder.encode(file.name);
    if (name.length > 255 || /[/\\]/.test(file.name)) throw new Error("Photo file name is too long or contains path");
    const crc = await crc32(file);
    const header = new Uint8Array(30 + name.length);
    const h = new DataView(header.buffer);
    h.setUint32(0, 0x04034b50, true); h.setUint16(4, 20, true);
    h.setUint16(6, 0x800, true); h.setUint32(14, crc, true);
    h.setUint32(18, file.size, true); h.setUint32(22, file.size, true);
    h.setUint16(26, name.length, true); header.set(name, 30);
    const entry = new Uint8Array(46 + name.length);
    const c = new DataView(entry.buffer);
    c.setUint32(0, 0x02014b50, true); c.setUint16(4, 20, true); c.setUint16(6, 20, true);
    c.setUint16(8, 0x800, true); c.setUint32(16, crc, true);
    c.setUint32(20, file.size, true); c.setUint32(24, file.size, true);
    c.setUint16(28, name.length, true); c.setUint32(42, offset, true); entry.set(name, 46);
    local.push(header, file); central.push(entry);
    offset += header.length + file.size; centralSize += entry.length;
    processed += file.size; progress(total ? processed / total * 100 : 100);
  }
  const end = new Uint8Array(22);
  const e = new DataView(end.buffer);
  e.setUint32(0, 0x06054b50, true); e.setUint16(8, files.length, true);
  e.setUint16(10, files.length, true); e.setUint32(12, centralSize, true); e.setUint32(16, offset, true);
  return new File([...local, ...central, end], "photos.zip", { type: "application/zip", lastModified: Date.now() });
}
