"""CPU geometry regressions; real NumPy/PLY, only COLMAP loading is stubbed."""
import importlib.util
import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def alignment(monkeypatch):
    colmap = types.ModuleType('pycolmap')
    monkeypatch.setitem(sys.modules, 'pycolmap', colmap)
    path = Path(__file__).resolve().parents[1] / 'align_worldmirror_gaussians.py'
    spec = importlib.util.spec_from_file_location('alignment_images_test', path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def image(name, center):
    matrix = np.column_stack((np.eye(3), center))
    inverse = types.SimpleNamespace(matrix=lambda: matrix)
    pose = types.SimpleNamespace(inverse=lambda: inverse)
    return types.SimpleNamespace(name=name, cam_from_world=lambda: pose)


def test_image_manifest_main_preserves_whole_gaussian_prior_without_fps(alignment, tmp_path, monkeypatch):
    source_dir = tmp_path / 'wm'
    target_dir = tmp_path / 'sfm'
    source_dir.mkdir()
    target_dir.mkdir()
    centers = np.array([[0,0,0], [1,0,0], [0,1,0], [0,0,1],
                        [1,1,0], [1,0,1], [0,1,1], [1,1,1]], dtype=float)
    entries = [{'name': f'wm_frame_{i:08}.png', 'source_frame_index': i}
               for i in range(len(centers))]
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'input_kind': 'images', 'source_fps': None,
                                    'worldmirror_frames': entries}))
    reconstructions = {}
    for directory, positions in ((source_dir, centers), (target_dir, 2*centers + [10,-2,3])):
        images = {i+1: image(entry['name'], center)
                  for i, (entry, center) in enumerate(zip(entries, positions))}
        reconstructions[str(directory)] = types.SimpleNamespace(
            reg_image_ids=lambda imgs=images: list(imgs), image=images.__getitem__)
    alignment.pycolmap.Reconstruction = reconstructions.__getitem__
    source_ply = tmp_path / 'original.ply'
    header = ('ply\nformat binary_little_endian 1.0\nelement vertex 2\n' +
              ''.join(f'property float {p}\n' for p in alignment.EXPECTED_PROPERTIES) +
              'end_header\n').encode()
    values = np.zeros((2,17), dtype='<f4')
    values[:, :3] = [[0,0,0], [1,2,3]]
    values[:, 13] = 1
    source_bytes = header + values.tobytes()
    source_ply.write_bytes(source_bytes)
    output = tmp_path / 'aligned.ply'
    report = tmp_path / 'alignment.json'
    monkeypatch.setattr(sys, 'argv', ['align', '--worldmirror-sparse', str(source_dir),
        '--worldmirror-manifest', str(manifest), '--worldmirror-gaussians', str(source_ply),
        '--target-sparse', str(target_dir), '--output-gaussians', str(output),
        '--report', str(report), '--min-inliers', '6', '--ransac-iterations', '30'])
    alignment.main()
    result = json.loads(report.read_text())
    assert result['inliers'] == 8 and result['gaussians'] == 2
    assert result['source_fps'] is None and result['target_fps'] is None
    assert result['matching_basis'] == 'image-identity'
    assert result['chosen_offset'] == 0 and len(result['offset_candidates']) == 1
    assert all(p['match_mode'] == 'exact-image-name' for p in result['pairs'])
    assert source_ply.read_bytes() == source_bytes
    with output.open('rb') as stream:
        alignment._read_ply_header(stream)
        transformed = np.fromfile(stream, dtype='<f4').reshape(2,17)
    np.testing.assert_allclose(transformed[:, :3], [[10,-2,3],[12,2,9]], atol=1e-6)
    np.testing.assert_allclose(transformed[:, 10:13], np.log(2), atol=1e-6)
    np.testing.assert_allclose(transformed[:, 13:17], values[:, 13:17], atol=1e-6)


def test_missing_photo_is_not_matched_by_invented_video_time(alignment):
    entries = [({'name': 'wm_frame_00000030.png', 'source_frame_index': 30}, image('wm', [0,0,0]))]
    target = {'00000008.png': image('00000008.png', [1,0,0])}
    result = alignment._correspondences(entries, target, None, 8, 0, 2)
    assert len(result[0]) == 0 and result[4] == []


def test_legacy_video_time_matching_is_preserved(alignment):
    entries = [({'name': 'wm_frame_00000030.png', 'source_frame_index': 30}, image('wm', [0,0,0]))]
    target = {'00000008.png': image('00000008.png', [1,0,0])}
    result = alignment._correspondences(entries, target, 30, 8, 0, 2)
    assert len(result[0]) == 1 and result[4][0]['match_mode'] == 'nearest-video-time'
    assert result[4][0]['predicted_target_index'] == 8


@pytest.mark.parametrize('kind,fps,expected', [('images',None,None), ('images',30,None),
                                             ('video',30,30), (None,29.97,29.97)])
def test_manifest_matching_basis(alignment, kind, fps, expected):
    manifest = {'source_fps': fps}
    if kind is not None:
        manifest['input_kind'] = kind
    assert alignment._matching_source_fps(manifest) == expected


@pytest.mark.parametrize('fps', [None, 0, -1, float('nan'), float('inf'), 'invalid'])
def test_invalid_video_fps_fails_clearly(alignment, fps):
    with pytest.raises(SystemExit, match='source FPS'):
        alignment._matching_source_fps({'input_kind':'video', 'source_fps':fps})
