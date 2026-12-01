"""Create a NEW raw-model pose selection; original point tracks remain pending.

Every matrix is copied from one of the two verified estimated maps. No pose is
averaged, interpolated or extrapolated; no camera/image is deleted. The output
must undergo clear-points triangulation and joint BA before training.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from artifact_io import digest, save
from refine_relocalized import assert_intrinsics_same
from source_model import recorded_database, recorded_model
from temporal_pose_selection import refinement_source


def checked_labels(labels, original_names, proposed_changes):
    if set(labels) != set(original_names) or set(proposed_changes) != set(labels):
        raise ValueError('Selection changed registered-image identities')
    if any(type(label) is not int or label not in (0, 1) for label in labels.values()):
        raise ValueError('Only exact original/PnP binary states are supported')
    if any(labels[name] and not proposed_changes[name] for name in labels):
        raise ValueError('A nonexistent proposed update cannot be selected')
    return sum(labels.values())


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('selection', type=Path)
    parser.add_argument('source', type=Path)
    parser.add_argument('source_model', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Use a NEW private map; keep all original results')
    selection = json.loads(args.selection.read_text())
    parent = Path(selection['proposal']).resolve(strict=True)
    source = args.source.resolve(strict=True)
    if Path(selection['source']).resolve() != source or refinement_source(json.loads((parent/'complete.json').read_text())) != source:
        raise ValueError('Selection is bound to another source scene')
    intent = json.loads((parent/'intent.json').read_text())
    source_model = recorded_model(intent)
    if args.source_model.resolve(strict=True) != source_model:
        raise ValueError('Selection is bound to a different raw source map')
    frozen_hashes = {**intent['source_hashes'], **selection['source_hashes']}
    frozen_hashes.update({str(path.resolve()): digest(path) for path in
        [args.selection, *list((parent/'proposal-pending-triangulation').glob('*.bin'))]})
    assert frozen_hashes == {path:digest(Path(path)) for path in frozen_hashes}
    original = pycolmap.Reconstruction(source_model)
    proposed = pycolmap.Reconstruction(parent/'proposal-pending-triangulation')
    assert_intrinsics_same(original, proposed)
    old_views = {image.name:image for image in original.images.values()}
    new_views = {image.name:image for image in proposed.images.values()}
    if set(old_views) != set(new_views):
        raise ValueError('Proposed map camera identities differ')
    report = json.loads((parent/'localization.json').read_text())
    changed = {row['name']:row['pose_changed'] for row in report['images']}
    count = checked_labels(selection['selected'], old_views, changed)
    for name, label in selection['selected'].items():
        if label:
            image = old_views[name]
            original.frames[image.frame_id].set_cam_from_world(image.camera_id, new_views[name].cam_from_world())
    assert len(original.images) == len(selection['selected'])
    assert all(np.isfinite(image.cam_from_world().matrix()).all() for image in original.images.values())
    args.output.mkdir()
    pending = args.output/'proposal-pending-triangulation'
    pending.mkdir()
    original.write(pending)
    save(args.output/'intent.json', {**intent, 'source_hashes':frozen_hashes,
        'source_model':str(source_model), 'source_database':str(recorded_database(intent)),
        'temporal_selection':str(args.selection.resolve()), 'point_tracks_pending_retriangulation':True})
    identity_path = Path(selection.get('source_model_identity', str(parent/'source-model-identity.json')))
    save(args.output/'source-model-identity.json', json.loads(identity_path.read_text()))
    for row in report['images']:
        row['original_pnp_proposal_changed'] = row['pose_changed']
        row['pose_changed'] = bool(selection['selected'][row['name']])
        row['selection_reason'] = 'independent_image_consistency_selection' if row['pose_changed'] else 'preserved_source_estimate'
    report.update(poses_updated=count, selection_report=str(args.selection.resolve()),
                  registered_count_unchanged=True, training_permitted=False,
                  point_tracks_pending_retriangulation=True, all_source_frames_preserved=True)
    save(args.output/'localization.json', report)
    assert frozen_hashes == {path:digest(Path(path)) for path in frozen_hashes}
    print(json.dumps({'selection_imported':True, 'poses_updated':count, 'registered_images':len(original.images),
                      'training_permitted':False, 'old_tracks_pending_retriangulation':True}))


if __name__ == '__main__':
    main()
