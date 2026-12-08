"""Opt-in binary pose selection against independent video observations.

Choose ONLY between the actual original and PnP-estimated poses; never smooth,
interpolate, delete frames, or remove global loop matches. A chain dynamic
program minimizes robust epipolar error on half of the KLT tracks. The other
half is held out for evaluation. Missing/textureless evidence is unknown, not
proof of consistency. This is our experiment, NOT an upstream default or pose
ground truth. All source artifacts are read-only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from artifact_io import digest, save
from motion_audit import PIXEL_CONVENTION, epipolar_errors, opencv_to_colmap, resize_for_colmap
from review_refinement import transform_camera


def choose_chain(allowed, edges):
    """Exact binary-chain minimum, ties prefer fewer changes to the original.

    edges[i][a,b] relates source-order nodes i and i+1. None is an unknown
    relation, not a successful epipolar observation. Changed poses without any
    useful incident observation cannot win the tie against their original.
    """
    if not allowed or len(edges) != len(allowed) - 1:
        raise ValueError('A nonempty ordered chain and its exact edge count are required')
    costs = [(0., 0), (0., 1) if allowed[0] else (float('inf'), 1)]
    parents = []
    for index, edge in enumerate(edges, 1):
        if edge is not None:
            edge = np.asarray(edge, dtype=float)
            if edge.shape != (2, 2) or np.isnan(edge).any() or (edge < 0).any():
                raise ValueError('Expected nonnegative 2x2 pose-pair costs; invalid poses use infinity')
        previous, costs, parent = costs, [], []
        for state in (0, 1):
            options = [(previous[old][0] + (0. if edge is None else float(edge[old, state])),
                        previous[old][1] + state, old) for old in (0, 1)]
            winner = min(options)
            if state and not allowed[index]:
                winner = (float('inf'), winner[1], winner[2])
            costs.append(winner[:2])
            parent.append(winner[2])
        parents.append(parent)
    state = min((0, 1), key=lambda item: costs[item])
    if not np.isfinite(costs[state][0]):
        raise ValueError('No supported original/proposed pose assignment')
    objective = costs[state]
    labels = [state]
    for parent in reversed(parents):
        state = parent[state]
        labels.append(state)
    return list(reversed(labels)), objective


def track_pair(first, second):
    """Tracks never enter SfM or PnP fitting; analysis only, at long edge640."""
    import cv2
    images, intrinsics = [], []
    for view in (first, second):
        image = cv2.imread(view['path'], cv2.IMREAD_GRAYSCALE)
        if image is None:
            return None
        image, k = resize_for_colmap(image, view)
        images.append(image)
        intrinsics.append(k)
    if images[0].shape != images[1].shape:
        return None
    points = cv2.goodFeaturesToTrack(images[0], 1500, .01, 7)
    if points is None:
        return None
    forward, good1, _ = cv2.calcOpticalFlowPyrLK(images[0], images[1], points, None,
                                              winSize=(31, 31), maxLevel=4)
    if forward is None:
        return None
    backward, good2, _ = cv2.calcOpticalFlowPyrLK(images[1], images[0], forward, None,
                                               winSize=(31, 31), maxLevel=4)
    if backward is None:
        return None
    keep = ((good1.ravel() == 1) & (good2.ravel() == 1)
            & (np.linalg.norm(points[:, 0] - backward[:, 0], axis=1) <= 1))
    # Split before evaluating ANY pose, so no residual determines membership.
    # Both halves still come from the same image pair: not independent 3D GT.
    identifiers = np.flatnonzero(keep)
    return (opencv_to_colmap(points[:, 0][keep]), opencv_to_colmap(forward[:, 0][keep]),
            intrinsics, identifiers % 2 == 0)


def edge_scores(tracks, first_poses, second_poses, minimum_per_split=10):
    if tracks is None:
        return None
    first, second, intrinsics, fitting = tracks
    if np.count_nonzero(fitting) < minimum_per_split or np.count_nonzero(~fitting) < minimum_per_split:
        return None
    costs = np.full((2, 2), np.inf)
    heldout = np.full((2, 2), np.inf)
    for i, a in enumerate(first_poses):
        for j, b in enumerate(second_poses):
            errors = epipolar_errors(first, second, *intrinsics, a, b)
            if errors is None or not np.isfinite(errors).all():
                continue  # A zero baseline must NEVER win by returning zero error.
            costs[i, j] = np.median(np.log1p(errors[fitting]))
            heldout[i, j] = np.median(errors[~fitting])
    if not np.isfinite(costs[0, 0]):
        return None  # Original geometry gives no scale-free epipolar comparison.
    return costs, heldout, int(fitting.sum()), int((~fitting).sum())


def raw_control_views(source, identity):
    scale = identity['scale']
    r, t = np.array(identity['rotation']), np.array(identity['translation'])
    views = json.loads((source / 'job/cameras.json').read_text())['views']
    for view in views:
        view['w2c'] = transform_camera(view['w2c'], 1 / scale, r.T, -r.T @ t / scale).tolist()
    return views


def refinement_source(completed):
    paths = {Path(completed[key]).resolve() for key in ['source', 'geometry_refinement_source'] if completed.get(key)}
    if len(paths) != 1:
        raise ValueError('Missing or contradictory source binding; never guess a scene')
    return paths.pop()


def main():
    import cv2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('proposal', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--source-model-identity', type=Path,
                        help='Separate verified identity receipt for legacy completed jobs; never rewrite their receipts')
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Keep previous evidence; use a new selection output')
    source, proposal = args.source.resolve(strict=True), args.proposal.resolve(strict=True)
    completed = json.loads((proposal / 'complete.json').read_text())
    if refinement_source(completed) != source:
        raise ValueError('Proposal is not bound to the requested source')
    identity_path = args.source_model_identity or proposal / 'source-model-identity.json'
    identity = json.loads(identity_path.read_text())
    assert identity['all_camera_and_point_identities_verified'] and identity['all_points_checked']
    if args.source_model_identity is not None:
        from source_model import recorded_model
        intent = json.loads((proposal / 'intent.json').read_text())
        if Path(identity['raw_model']).resolve() != recorded_model(intent):
            raise ValueError('Identity receipt refers to a different raw map')
        native = Path(json.loads((source / 'native-result.json').read_text())['projectPath']) / 'work/brush/dataset/sparse/0'
        if Path(identity['native_model']).resolve() != native.resolve():
            raise ValueError('Identity receipt refers to a different native training map')
        assert identity['source_hashes'] == {path: digest(Path(path)) for path in identity['source_hashes']}
    paths = [proposal / name for name in ['intent.json', 'cameras-triangulated.json', 'localization.json']]
    paths += [source / 'job/cameras.json', source / 'motion-audit-source-order.json', identity_path]
    hashes = {str(path): digest(path) for path in paths}
    old = {view['name']: view for view in raw_control_views(source, identity)}
    new = {view['name']: view for view in json.loads((proposal / 'cameras-triangulated.json').read_text())['views']}
    if set(old) != set(new):
        raise ValueError('Source/proposed registered camera identities changed')
    order = json.loads((source / 'motion-audit-source-order.json').read_text())
    if len(order) != len(set(order)) or not set(old) <= set(order):
        raise ValueError('Invalid complete prepared frame order')
    changes = {row['name']: row['pose_changed'] for row in json.loads((proposal / 'localization.json').read_text())['images']}
    cv2.setNumThreads(4)
    cv2.setRNGSeed(42)
    records, selected = [], {}
    run = []

    def finish_run(names):
        if not names:
            return
        observations = []
        for first, second in zip(names, names[1:]):
            for name in (first, second):
                if any(old[name][key] != new[name][key] for key in ['K', 'width', 'height', 'path', 'timestamp']):
                    raise ValueError('Independent observations or pixel calibration changed')
            observations.append(edge_scores(track_pair(old[first], old[second]),
                [np.array(old[first]['w2c']), np.array(new[first]['w2c'])],
                [np.array(old[second]['w2c']), np.array(new[second]['w2c'])]))
        labels, _ = choose_chain([changes[name] for name in names],
                                 [item[0] if item is not None else None for item in observations])
        selected.update(zip(names, labels))
        for index, item in enumerate(observations):
            a, b = labels[index:index + 2]
            row = {'first': names[index], 'second': names[index + 1],
                   'timestamp': old[names[index]]['timestamp'], 'unknown': item is None}
            if item is not None:
                costs, heldout, nfit, ntest = item
                row.update(fitting_tracks=nfit, heldout_tracks=ntest,
                    fitting_score_before=float(costs[0, 0]), fitting_score_proposal=float(costs[1, 1]),
                    fitting_score_selected=float(costs[a, b]),
                    heldout_median_before=float(heldout[0, 0]),
                    heldout_median_proposal=float(heldout[1, 1]),
                    heldout_median_selected=float(heldout[a, b]), selected_labels=[a, b])
                # Unavailable proposal metrics are explicitly null, never NaN/Infinity.
                for key, value in list(row.items()):
                    if isinstance(value, float) and not np.isfinite(value):
                        row[key] = None
            records.append(row)

    for name in order:
        if name in old:
            run.append(name)
        else:
            finish_run(run)
            run = []  # Never pretend two frames separated by missing data are adjacent.
    finish_run(run)
    assert set(selected) == set(old)
    assert hashes == {path: digest(Path(path)) for path in hashes}
    save(args.output, {'source': str(source), 'proposal': str(proposal), 'source_hashes': hashes,
        'source_model_identity': str(identity_path.resolve()),
        'scope': 'Experimental original/PnP binary selection, NOT upstream default or pose ground truth',
        'pixel_convention': PIXEL_CONVENTION,
        'all_frames_preserved': True, 'poses_interpolated': False, 'loop_matches_removed': False,
        'fitting_observation_partition': 'original good-feature identity parity even; never residual-dependent',
        'heldout_observation_partition': 'parity odd, never used in selection; same image pairs, NOT 3D GT',
        'minimum_tracks_per_partition': 10, 'unknown_is_success': False,
        'selected': selected, 'proposed_updates': sum(changes.values()), 'accepted_updates': sum(selected.values()),
        'observations': records})
    print(json.dumps({'selection_complete': True, 'registered_images': len(selected),
                      'proposed_updates': sum(changes.values()), 'accepted_updates': sum(selected.values())}))


if __name__ == '__main__':
    main()
