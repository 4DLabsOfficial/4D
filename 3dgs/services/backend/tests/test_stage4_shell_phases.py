"""Run the actual Bash DAG against tiny fake algorithm executables.

This is orchestration/argument parity coverage, not a reconstruction benchmark.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

FAKE_PYTHON = r'''
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
if a[0] == '-':
    os.execv(sys.executable, [sys.executable, *a])
def value(flag): return a[a.index(flag)+1]
def put(path, content='output'):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content)
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps({'args': a, 'gpu': os.getenv('CUDA_VISIBLE_DEVICES')})+'\n')
if any('prepare_scene_' in x for x in a):
    for flag in ['--dense-dir', '--worldmirror-dir']:
        put(Path(value(flag))/'image.png')
    put(value('--manifest'), '{}')
elif any('select_sfm_keyframes.py' in x for x in a):
    put(value('--manifest'), '{}')
elif 'torch.distributed.run' in a or 'hyworld2.worldrecon.pipeline' in a:
    root = Path(value('--strict_output_path'))
    for name in ['gaussians.ply','sparse/0/cameras.bin','sparse/0/images.bin']:
        put(root/name)
elif any('register_scene_frames.py' in x for x in a):
    root = Path(value('--work-dir')); root.mkdir(exist_ok=True)
    put(root/'seed/cameras.bin')
    if value('--phase') in ('mapping', 'all'):
        if os.getenv('FALLBACK'):
            put(root/'fallback_request.json', '{}'); sys.exit(42)
        put(root/'registration.json', '{}')
        Path(value('--dataset-dir')).mkdir()
elif any('run_colmap42_two_level.py' in x for x in a):
    put(Path(value('--source-path'))/'colmap42_two_level_manifest.json','{}')
elif any('align_worldmirror_gaussians.py' in x for x in a):
    put(value('--report'), '{}'); put(value('--output-gaussians'))
elif any('compose_stage2_fallback_report.py' in x for x in a):
    mode = os.environ['FALLBACK']
    put(value('--output'), json.dumps({
        'training_initialization': 'sfm' if mode == 'sfm' else 'ffgs',
        'training_dataset': 'native-worldmirror' if mode == 'native'
                            else 'independent-two-level-sfm'}))
elif any('simple_trainer' in x for x in a):
    root = Path(value('--result-dir'))
    if '--ckpt' not in a:
        for rank in range(4): put(root/f'ckpts/ckpt_9999_rank{rank}.pt')
    else: put(root/'stats/val_step9999.json', '{}')
elif any('merge_distributed_gsplat.py' in x for x in a):
    put(value('--output-checkpoint')); put(value('--output-ply'))
elif any('render_distributed_gsplat_video.py' in x for x in a):
    put(value('--output'))
elif any('summarize_scene_hybrid.py' in x for x in a):
    put(Path(value('--project-dir'))/'summary.json','{}')
'''


@pytest.mark.parametrize("fallback", ["", "sfm", "aligned", "native"])
@pytest.mark.parametrize("variant,wm_gpu,phased", [
    ("stage4", "5", False),
    ("stage4", "4,5", True),
    ("stage5", "4", True),
    ("stage5", "5", True),
])
def test_phase_isolation_and_preserved_training_and_fallback(
    tmp_path, fallback, variant, wm_gpu, phased,
):
    executable = tmp_path / "fake-python"
    executable.write_text(f"#!{sys.executable}\n" + FAKE_PYTHON)
    executable.chmod(0o700)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(f"#!{sys.executable}\n" + """
import os, sys
if 'rev-parse' in sys.argv:
    print(os.environ['HY_COMMIT'] if 'hyrepo' in sys.argv[2] else os.environ['REFINE_COMMIT'])
""")
    git.chmod(0o700)
    pins = (REPO / "pins.env").read_text()
    def pin(name):
        return re.search(rf"^{name}=['\"]?([a-z0-9]+)", pins, re.MULTILINE)[1]
    files = [
        "hyrepo/hyworld2/worldrecon/pipeline.py", "weights/HY-WorldMirror-2.0/model.safetensors",
        "vocab.tree", "refine/submodules/gsplat/examples/simple_trainer_worldmirror.py",
        "pycolmap/pycolmap2/__init__.py", "input.mp4",
    ]
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    root = tmp_path / "job"
    calls = tmp_path / "calls.jsonl"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}", "DATA_ROOT": str(tmp_path),
        "STORAGE_ROOT": str(tmp_path),
        "WORLDMIRROR_PYTHON": str(executable), "COLMAP42_PYTHON": str(executable),
        "WORLDMIRROR_REFINE_PYTHON": str(executable),
        "WORLDMIRROR_REPO": str(tmp_path / "hyrepo"),
        "WORLDMIRROR_REFINE_REPO": str(tmp_path / "refine"),
        "WORLDMIRROR_MODEL_ROOT": str(tmp_path / "weights"),
        "WORLDMIRROR_PYCOLMAP_ROOT": str(tmp_path / "pycolmap"),
        "SFM_VOCAB_TREE_PATH": str(tmp_path / "vocab.tree"),
        "HY_COMMIT": pin("HY_WORLD_COMMIT"), "REFINE_COMMIT": pin("WORLDMIRROR_REFINE_COMMIT"),
        "STAGE4_ATTEMPT_TOKEN": "f" * 32, "CALLS": str(calls), "FALLBACK": fallback,
        "GPUS": "0,1,2,3", "WORLDMIRROR_GPUS": wm_gpu,
        "SCENE_HYBRID_VARIANT": variant,
        "WORLDMIRROR_MAX_FRAMES": "32" if variant == "stage5" else "64",
    }
    phases = {
        "prepare": "", "worldmirror": wm_gpu, "features": "4,5", "matching": "4,5",
        "mapping": "5", "training": "0,1,2,3", "merge": "", "render": "5",
    }
    if not phased:
        phases = {"all": ""}
    script = REPO / "scripts/run_scene_hybrid_experiment.sh"
    for phase, gpu in phases.items():
        result = subprocess.run(
            ["bash", str(script), str(tmp_path / "input.mp4"), str(root)],
            env=env | {"SCENE_HYBRID_PHASE": phase, "CUDA_VISIBLE_DEVICES": gpu},
            capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == 0, (phase, result.stdout, result.stderr)
    records = [json.loads(line) for line in calls.read_text().splitlines()]
    def matching(text):
        return [r for r in records if any(text in a for a in r["args"])]
    assert len(matching("prepare_scene_hybrid_frames.py")) == 1
    assert len(matching("select_sfm_keyframes.py")) == 1
    if phased and variant == "stage4":
        assert matching("--nproc_per_node=2")[0]["gpu"] == "4,5"
    else:
        assert not matching("--nproc_per_node")
        assert matching("hyworld2.worldrecon.pipeline")[0]["gpu"] == wm_gpu
    sfm = matching("register_scene_frames.py")
    assert [r["gpu"] for r in sfm] == (["4,5", "4,5", "5"] if phased else ["0"])
    if fallback:
        fallback_args = matching("run_colmap42_two_level.py")[0]["args"]
        for flag, relative in {
            "--reuse-database": "registration/database.db",
            "--reuse-cache-manifest": "registration/feature-cache.json",
        }.items():
            assert fallback_args[fallback_args.index(flag) + 1] == str(root / relative)
    train, evaluate = matching("simple_trainer")
    assert train["gpu"] == "0,1,2,3" and evaluate["gpu"] == ("5" if phased else "0")
    args = train["args"]
    for flag, value in {
        "--batch-size": "2", "--max-steps": "10000", "--sh-degree": "3",
        "--sh-degree-interval": "1000", "--strategy.prune-opa": "0.005",
        "--init-type": "sfm" if fallback == "sfm" else "ffgs",
    }.items():
        assert args[args.index(flag) + 1] == value
    assert matching("merge_distributed_gsplat.py")[0]["gpu"] == ""
    assert (root / "results/trajectory_color.mp4").is_file()
    assert (root / "summary.json").is_file()
