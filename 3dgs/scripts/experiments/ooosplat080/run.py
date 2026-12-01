"""Cold SfM replay of verified video frames with the official 0.8 core.

Copies RGB frames only. No production writes, platform dispatch, or old camera
initialization. The final preview retains the original video's real timestamps.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))
UPSTREAM = "ef1a386ff19058e6a8f19754d85722d7c90cd114"
ONLINE = "dea5945e18200594e56143a1d08e99d5d2460a34"
PRODUCTION = Path("/data1/axzt/projects/gsplat-recapture-gpu-ba-20261106/3dgs")
SCOPE = Path("/data1/axzt/3dgs_experiments")
SOURCE_SHA = "6489adb93914fe637bded6c9368770413c92504d534260e519855c0e4735f5d4"


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            value.update(block)
    return value.hexdigest()


def save(path, value, *, exclusive=False):
    encoded = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if exclusive:
        with path.open("x") as stream:
            stream.write(encoded)
    else:
        pending = path.with_name(path.name + ".pending")
        pending.write_text(encoded)
        pending.replace(path)


def validate_selection(plan, paths, *, expected_sha=SOURCE_SHA, expected_count=1200):
    indices = plan["selected_source_indices"]
    if (not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or not 2 <= expected_count <= 1200
            or plan["source_sha256"] != expected_sha or plan["selected_count"] != expected_count
            or len(indices) != expected_count or len(paths) != expected_count
            or sorted(set(indices)) != indices or plan.get("bridge_backfill_enabled") is not False):
        raise ValueError("Expected the exact pinned-video frame inventory without backfill")
    actual = []
    for path in paths:
        match = re.fullmatch(r"frame_(\d+)\.jpg", path.name)
        if not match or path.is_symlink() or not path.is_file():
            raise ValueError("Unexpected original prepared video frame")
        actual.append(int(match[1]))
    if actual != indices:
        raise ValueError("Video frame indices do not match the selection manifest")
    return indices


def production_identity():
    head = subprocess.check_output(["git", "-C", str(PRODUCTION), "rev-parse", "HEAD"], text=True).strip()
    if head != ONLINE:
        raise RuntimeError("Actual online baseline changed; audit before running")
    state = subprocess.check_output(["systemctl", "show", "gsplat-api.service",
        "gsplat-ooosplat-worker.service", "-p", "Id", "-p", "MainPID", "-p", "ActiveState"], text=True)
    if state.count("ActiveState=active") != 2:
        raise RuntimeError("Production service identity check failed")
    return {"head": head, "services": state}


@contextmanager
def lease(gpu):
    if gpu not in {1, 3, 4}:
        raise ValueError("Use only available GPUs1/3/4; active2 and reserved0/5/6/7 untouched")
    started = time.monotonic()
    while time.monotonic() - started < 21600:
        with Path("/data1/axzt/3dgs_app/locks/scene-accuracy.lock").open("a") as shared, \
                Path(f"/data1/axzt/3dgs_app/stage5/gpu-locks/gpu-{gpu}.lock").open("a") as card:
            try:
                fcntl.flock(shared, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(card, fcntl.LOCK_EX | fcntl.LOCK_NB)
                used, utilization = subprocess.check_output(["nvidia-smi", "-i", str(gpu),
                    "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"], text=True).strip().split(",")
                ready = int(used) <= 512 and int(utilization) <= 10
            except BlockingIOError:
                ready = False
            if ready:
                yield time.monotonic() - started
                return
        time.sleep(5)
    raise TimeoutError("No free GPU; no running work was interrupted")


def environment(root, gpu, profile):
    # No platform/API secrets, proxy, old main-first hook, selected-frame CLI
    # patch, two-level adapter, or LightGlue configuration enters this child.
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ"}}
    env.update(GPU=str(gpu), CUDA_VISIBLE_DEVICES=str(gpu), CUDA_DEVICE_ORDER="PCI_BUS_ID",
        OMP_NUM_THREADS="8", OMP_THREAD_LIMIT="32", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", RUST_LOG="error",
        PYTHONPATH=str(REPO / "scripts"), OOOSPLAT_COLMAP_BACKEND="ooosplat-060",
        SPLATCAPTURE_080_SFM_PROFILE=profile, SPLATCAPTURE_080_DATA_ROOT=str(root),
        SPLATCAPTURE_080_COMMAND_LOG=str(root / "engine-commands.jsonl"))
    for variable, name in [("XDG_DATA_HOME", "data"), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache")]:
        target = root / "xdg" / name
        target.mkdir(parents=True)
        env[variable] = str(target)
    return env


def prepare_engines(root):
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    config = verify_colmap(configuration({}))
    latest = REPO / "third_party/ooosplat-080/engines/manifest.linux.json"
    original = REPO / "third_party/ooosplat/engines/manifest.linux.json"
    if json.loads(latest.read_text()) != json.loads(original.read_text()):
        raise RuntimeError("Official engine manifest changed; do not silently reuse old binaries")
    engines = root / "job/engines"
    engines.mkdir(parents=True)
    shutil.copy2(latest, engines / "manifest.linux.json")
    for name in ("ffmpeg", "ffprobe"):
        shutil.copy2(shutil.which(name), engines / name)
    wrapper = REPO / "scripts/ooosplat_080_engine.py"
    for relative in ("linux/colmap/bin/colmap", "linux/brush/brush_app"):
        target = engines / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        # A copy, not a symlink: imports are explicitly bound via PYTHONPATH.
        shutil.copy2(wrapper, target)
        target.chmod(0o755)
    tree = Path(config["binary"]).parents[1] / "lib/colmap/vocab_tree_faiss_flickr100K_words256K.bin"
    target = engines / "linux/colmap/lib/colmap" / tree.name
    target.parent.mkdir(parents=True)
    shutil.copy2(tree, target)
    if digest(target) != "96ca8ec8ea60b1f73465aaf2c401fd3b3ca75cdba2d3c50d6a2f6f760f275ddc":
        raise RuntimeError("Vocabulary identity mismatch")
    return engines, config


def execute(root, phase, argv, env):
    save(root / f"{phase}-command.json", {"argv": argv, "time": time.time()}, exclusive=True)
    started = time.monotonic()
    # Native completion is not end-to-end completion: cameras, MP4 and SOG
    # still follow. Do not leave an old native 100% event as the current phase.
    save(root / "status.json", {"time": time.time(), "phase": phase,
        "phase_elapsed_seconds": 0, "event": {"stage": "reconstructing" if phase == "pipeline" else "exporting",
            "progress": None, "message": f"Starting {phase}"}})
    log_name = "pipeline.log" if phase == "pipeline" else f"{phase}.log"
    with (root / log_name).open("x") as output:
        process = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, start_new_session=True)
        try:
            for line in process.stdout:
                output.write(line)
                output.flush()
                print(line.rstrip(), flush=True)
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("kind") == "event":
                    save(root / "status.json", {"time": time.time(), "phase": phase,
                        "phase_elapsed_seconds": time.monotonic() - started, "event": record["event"]})
                elif record.get("kind") == "result":
                    save(root / "native-result.json", record["result"], exclusive=True)
            code = process.wait()
            if code:
                raise subprocess.CalledProcessError(code, argv)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=45)
    return time.monotonic() - started


def main():
    parser = argparse.ArgumentParser()
    for name in ("root", "source", "frames", "frame-plan", "cli"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--cli-sha256", required=True)
    parser.add_argument("--gpu", type=int, choices=[1, 3, 4], default=4)
    parser.add_argument("--profile", choices=["upstream080", "nerfstudio080", "nerfstudio080-guided"], default="nerfstudio080")
    parser.add_argument("--source-sha256", default=SOURCE_SHA,
                        help="Explicit raw input identity; defaults to the task300 control")
    parser.add_argument("--selected-count", type=int, default=1200,
                        help="Exact expected selection size, including smaller short videos")
    args = parser.parse_args()
    root = args.root.resolve()
    if root.parent != SCOPE or root.exists():
        raise ValueError("Use a NEW direct data1 experiment directory; never replay a run")
    root.mkdir()
    try:
        identity = production_identity()
        pin = subprocess.check_output(["git", "-C", str(REPO / "third_party/ooosplat-080"), "rev-parse", "HEAD"], text=True).strip()
        if pin != UPSTREAM or digest(args.cli) != args.cli_sha256:
            raise RuntimeError("Unverified source or native CLI")
        if digest(args.source) != args.source_sha256:
            raise RuntimeError("Not the pinned full original video")
        plan = json.loads(args.frame_plan.read_text())
        files = sorted(args.frames.glob("*.jpg"))
        indices = validate_selection(plan, files, expected_sha=args.source_sha256, expected_count=args.selected_count)
        save(root / "intent.json", {"time": time.time(), "upstream": pin, "production": identity,
            "profile": args.profile, "gpu": args.gpu, "source_sha256": args.source_sha256,
            "source": str(args.source), "selected_frames": args.selected_count, "sfm_database_reused": False,
            "frame_selection_reused": True, "cli_sha256": args.cli_sha256,
            "training_control": {"iterations": 15000, "max_splats": 1000000, "max_resolution": 1920}}, exclusive=True)
        with lease(args.gpu) as waited:
            started = time.monotonic()
            env = environment(root, args.gpu, args.profile)
            inputs = root / "inputs/frames"
            inputs.mkdir(parents=True)
            inventory = []
            for index, source in zip(indices, files):
                target = inputs / source.name
                shutil.copy2(source, target)
                expected = digest(source)
                if digest(target) != expected:
                    raise RuntimeError("Copied source frame differs")
                inventory.append({"name": source.name, "source_frame_index": index,
                                  "bytes": target.stat().st_size, "sha256": expected})
            save(root / "inputs/frame-inventory.json", inventory, exclusive=True)
            shutil.copy2(args.frame_plan, root / "inputs/selection-plan.json")
            engines, runtime = prepare_engines(root)
            projects = root / "job/ooosplat"
            projects.mkdir()
            request = {"input": str(inputs), "projects_root": str(projects), "engine_dir": str(engines)}
            save(root / "request.json", request, exclusive=True)
            duration = execute(root, "pipeline", [str(args.cli), str(root / "request.json")], env)
            result = json.loads((root / "native-result.json").read_text())
            project = Path(result["projectPath"]).resolve(strict=True)
            if not project.is_relative_to(projects) or result["inputImages"] != args.selected_count:
                raise RuntimeError("Unexpected native project or injected frames")
            results = root / "job/results"
            results.mkdir()
            shutil.copy2(result["finalPly"], results / "model.ply")
            # Generate camera matrices from exactly the exported training model.
            from ooosplat_pipeline import PYCOLMAP, RENDER_PYTHON, pycolmap_environment
            # v0.8 can train native radial cameras directly. Undistort only the
            # preview references/cameras so the existing pinhole PLY renderer
            # compares the same projection. Never alter the trained model.
            preview = root / "job/preview-undistorted"
            preview.mkdir()
            native_dataset = project / "work/brush/dataset"
            colmap_env = env.copy()
            colmap_env["LD_LIBRARY_PATH"] = runtime["library_path"]
            execute(root, "preview-undistortion", [runtime["binary"], "image_undistorter",
                "--image_path", str(native_dataset / "images"), "--input_path", str(native_dataset / "sparse/0"),
                "--output_path", str(preview), "--output_type", "COLMAP", "--copy_policy", "copy",
                "--max_image_size", "952", "--num_threads", "8"], colmap_env)
            cameras = root / "job/cameras.json"
            execute(root, "cameras", [PYCOLMAP, str(Path(__file__).with_name("cameras.py")),
                str(project), str(preview), str(args.source), str(root / "inputs/frame-inventory.json"),
                str(cameras)], pycolmap_environment(env))
            execute(root, "render", [RENDER_PYTHON, str(REPO / "scripts/ooosplat_render.py"),
                str(results / "model.ply"), str(cameras), str(results / "model.mp4")], env)
            execute(root, "sog", ["/data/axzt/conda_envs/gsplat-service/bin/python",
                str(REPO / "scripts/ooosplat_sog.py"), "--gpu", "0", str(results / "model.ply"), str(results / "model.sog")], env)
            artifacts = {name: {"path": str(results / name), "bytes": (results / name).stat().st_size,
                "sha256": digest(results / name)} for name in ("model.ply", "model.sog", "model.mp4")}
            save(root / "complete.json", {"time": time.time(), "native": result,
                "elapsed_seconds_excluding_queue": time.monotonic() - started,
                "queue_wait_seconds": waited, "native_pipeline_seconds": duration,
                "selection_time_reused_not_included": True, "artifacts": artifacts,
                "production_before": identity, "production_after": production_identity(),
                "training_budget_controlled_not_upstream080_default": True,
                "engine_runtime": runtime}, exclusive=True)
            save(root / "status.json", {"time": time.time(), "phase": "completed",
                "event": {"stage": "completed", "progress": 100, "message": "PLY, complete MP4 and SOG finalized"}})
    except BaseException as error:
        save(root / "failure.json", {"time": time.time(), "type": type(error).__name__, "message": str(error)}, exclusive=True)
        raise


if __name__ == "__main__":
    main()
