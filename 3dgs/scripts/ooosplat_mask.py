"""Restore the first successful experiment's 16-bit PNG Alpha decoding.

No frame/feature filtering rules. Only the decoder differs: Pillow's original
8-bit Alpha channel, exactly as used by the successful retained run.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path


def restore_alpha(images: Path, masks: Path) -> list[dict]:
    from PIL import Image

    images, masks = images.resolve(strict=True), masks.resolve(strict=True)
    backup = masks.parent / "upstream-16bit-masks"
    records = []
    for source in sorted(images.iterdir()):
        if not source.is_file():
            continue
        with source.open("rb") as stream:
            header = stream.read(26)
        if not (
            header.startswith(b"\x89PNG\r\n\x1a\n")
            and len(header) == 26
            and header[24:26] == bytes([16, 6])
        ):
            continue  # RGB, JPEG and ordinary 8-bit Alpha masks stay untouched.
        destination = masks / (source.name + ".png")
        if not destination.is_file():
            raise RuntimeError(f"missing upstream Alpha mask for {source.name}")
        with Image.open(source) as original:
            alpha = original.getchannel("A")
            with Image.open(destination) as previous:
                if previous.size != alpha.size:
                    raise RuntimeError("Alpha mask/image dimensions differ")
                same = previous.tobytes() == alpha.tobytes()
            backup.mkdir(exist_ok=True)
            retained = backup / destination.name
            if not retained.exists():
                shutil.copy2(destination, retained)
            record = {
                "image": source.name,
                "png_bit_depth": 16,
                "decoder": "Pillow.getchannel(A), first successful recipe",
                "alpha_pixel_sha256": hashlib.sha256(alpha.tobytes()).hexdigest(),
                "changed_from_upstream": not same,
                "original_upstream_mask": str(retained),
            }
            if not same:
                alpha.save(destination)
            records.append(record)
    if records:
        (masks.parent / "alpha-decoder-receipt.json").write_text(
            json.dumps(records, indent=2) + "\n"
        )
    return records


if __name__ == "__main__":
    records = restore_alpha(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"[SplatCapture engine] retained successful Alpha decoder: {len(records)} 16-bit PNGs")
