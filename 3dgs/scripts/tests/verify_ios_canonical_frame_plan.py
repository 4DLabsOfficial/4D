"""Fail closed if a phone manifest differs from A100's ordered frame plan."""

import argparse
from fractions import Fraction
import json
from pathlib import Path


def check(expected, actual):
    if actual.get('profile') != 'ffmpeg-6.1.1-canonical-v1':
        raise ValueError('Not the intended canonical iOS profile')
    expected_count = expected.get('decoded_total_frames', expected['candidate_count'])
    if actual['decodedFrames'] != expected_count:
        raise ValueError(f"Frame inventory mismatch: {actual['decodedFrames']} != {expected_count}")
    reference = expected['selected_source_indices']
    frames = actual['selected']
    indices = [row['sourceIndex'] for row in frames]
    if indices != reference:
        differences = [(i, ref, got) for i, (ref, got) in enumerate(zip(reference, indices)) if ref != got]
        raise ValueError(f'Ordered selection mismatch ({len(reference)} vs {len(indices)} frames): {differences[:6]}')
    times = [Fraction(row['ptsValue'] * row['ptsNumerator'], row['ptsTimescale']) for row in frames]
    if any(t1 > t2 for t1, t2 in zip(times, times[1:])):
        raise ValueError('JPEG frame timestamps are not ordered')
    for row in frames:
        if row['filename'] != f"frame_{row['sourceIndex']:010d}.jpg" or not 0 < max(row['width'], row['height']) <= 1920:
            raise ValueError('JPEG name or long-edge contract mismatch')
    return dict(decoded=expected_count, identical_indices=len(reference),
                first=indices[0] if indices else None, last=indices[-1] if indices else None)


if __name__ == '__main__':
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument('a100', type=Path)
    arg.add_argument('ios', type=Path)
    args = arg.parse_args()
    print(json.dumps(check(json.loads(args.a100.read_text()), json.loads(args.ios.read_text()))))
