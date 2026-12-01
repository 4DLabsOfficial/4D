import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { packImages } from '../apps/mobile-local/src/imageArchive.ts';

const directory = await mkdtemp(path.join(tmpdir(), 'stage4-image-zip-'));
try {
  const progress = [];
  const file = await packImages([
    new File(['first-image-bytes'], 'Photos01.png'),
    new File(['second-image-bytes'], '02.jpg'),
  ], value => progress.push(value));
  assert.equal(file.type, 'application/zip');
  assert.equal(progress.at(-1), 100);
  const archive = path.join(directory, 'photos.zip');
  await writeFile(archive, Buffer.from(await file.arrayBuffer()));
  const result = spawnSync('python3', ['-c',
    'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None; '
    + 'assert z.read("Photos01.png")==b"first-image-bytes"; '
    + 'assert z.read("02.jpg")==b"second-image-bytes"', archive], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  await assert.rejects(packImages([new File(['x'], 'single.png')], () => {}));
  await assert.rejects(packImages([
    new File(['a'], 'same.png'), new File(['b'], 'SAME.PNG'),
  ], () => {}));
  await assert.rejects(packImages([
    new File(['a'], '../outside.png'), new File(['b'], 'valid.png'),
  ], () => {}));
  await assert.rejects(packImages([
    new File(['a'], 'Photo'.repeat(100) + '.png'), new File(['b'], 'valid.png'),
  ], () => {}));
  // Reject overflow before reading bytes. This is a virtual 4-GiB size,
  // not a claim that a 4-GiB upload has been tested on a physical phone.
  const oversized = new File(['small fixture'], 'large.png');
  Object.defineProperty(oversized, 'size', { value: 0xffffffff });
  oversized.stream = () => { throw new Error('overflow must be rejected before IO'); };
  await assert.rejects(packImages([oversized, new File(['b'], 'valid.png')], () => {}), /4GB/);

  // Exercise ZIP32 entry counts, offsets, names and streamed CRC at the full
  // advertised count limit. Fixtures are arbitrary bytes, not reconstruction
  // photos; Python validates the ZIP container rather than image decoding.
  const many = Array.from({ length: 10000 }, (_, i) =>
    new File([String(i)], `${String(i).padStart(5, '0')}.png`));
  for (const image of many) {
    image.arrayBuffer = () => { throw new Error('must use File.stream()'); };
  }
  const largeProgress = [];
  const boundary = await packImages(many, value => largeProgress.push(value));
  const boundaryPath = path.join(directory, '10000-entries.zip');
  await writeFile(boundaryPath, Buffer.from(await boundary.arrayBuffer()));
  assert.equal(largeProgress.length, 10000);
  assert.equal(largeProgress.at(-1), 100);
  assert(largeProgress.every((v, i) => v >= 0 && v <= 100 && (!i || v >= largeProgress[i - 1])));
  const boundaryResult = spawnSync('python3', ['-c',
    'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert len(z.infolist())==10000; '
    + 'assert z.testzip() is None; '
    + 'assert all(z.read(f"{i:05d}.png")==str(i).encode() for i in range(10000))',
    boundaryPath], { encoding: 'utf8' });
  assert.equal(boundaryResult.status, 0, boundaryResult.stderr);
  await assert.rejects(packImages([...many, new File(['x'], 'overflow.png')], () => {}), /10000/);
  console.log('Image ZIP: CRC, Unicode, exact bytes, streaming, 10000-entry boundary, '
    + 'progress, unsafe names and virtual size overflow passed; no GPU or network upload');
} finally {
  await rm(directory, { recursive: true });
}
