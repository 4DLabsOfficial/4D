"""One recapture recipe: extend the original SP map, jointly BA, retrain Brush.

Run in the pinned HLOC environment, inside the caller's existing GPU lease.
Never write the source project or use its final Gaussian PLY as an initializer.
SIFT is used only to propose cross-session retrieval candidates, never as SP
keypoint rows or geometric correspondences. Legacy sources are migrated once
in this new job, using their saved poses and the same SP/LightGlue algorithm.
"""
from __future__ import annotations

import copy
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import tempfile
import re
import hashlib

PROFILE = "joint-superpoint-lightglue-brush-v1"
SCRIPTS = Path(__file__).resolve().parent


def load(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    pending.replace(path)


def checked_file(root, relative):
    """Do not let source image names escape the retained immutable project."""
    path = Path(root) / relative
    if path.is_symlink() or not path.resolve(strict=True).is_relative_to(Path(root).resolve(strict=True)):
        raise ValueError("source image escapes its retained directory")
    if not path.is_file():
        raise ValueError("source image is not a regular file")
    return path


def propose_pairs(old_names, new_names, retrieved, covisible, *, sequential):
    """Only new-old and new-new pairs; never invent a temporal session join."""
    old, new = set(old_names), set(new_names)
    if old & new or len(new) != len(new_names):
        raise ValueError("old and new image identities collide")
    pairs = set()
    per_query = {}
    for ref, query in retrieved:
        if ref not in old or query not in new:
            raise ValueError("retrieval candidate belongs to a different source")
        pairs.add((ref, query))
        per_query.setdefault(query, []).append(ref)
    for query, refs in per_query.items():
        # Neighbours must be real shared-track images, not nearby filenames.
        additions = []
        for ref in refs[:10]:
            additions.extend(covisible.get(ref, [])[:3])
        for ref in dict.fromkeys(additions):
            if ref in old:
                pairs.add((ref, query))
    for i, first in enumerate(new_names):
        for second in new_names[i + 1:i + 17] if sequential else new_names[i + 1:]:
            pairs.add((first, second))
    if not any(a in old and b in new for a, b in pairs):
        raise ValueError("no cross-session candidates; new images need overlap with the original scan")
    return sorted(pairs)


def brush_arguments(config, dataset, export, *, initial_points=0):
    """Read the same author's balanced preset; there is no warm/cold switch."""
    profile = config["brushProfiles"]["balanced"]
    # Keep the deployed standard budget, not an inherited High/override mode.
    if profile["totalSteps"] != 15000 or profile["maxSplats"] != 1000000:
        raise ValueError("recapture requires the standard 15K/1M training budget")
    growth = profile["densification"]
    return ["--total-train-iters", "15000", "--max-resolution", str(profile["maxResolution"]),
            "--refine-every", str(config["shared"]["brushRefineEvery"]),
            "--max-splats", str(max(1000000, initial_points)), "--growth-grad-threshold", str(growth["growthGradThreshold"]),
            "--growth-select-fraction", str(growth["growthSelectFraction"]),
            "--growth-stop-iter", str(growth["growthStopIter"]),
            "--export-every", "15000", "--export-path", str(export),
            "--export-name", "model.ply", str(dataset)]


def snapshot_database(source, target):
    # Even a read-only SQLite open may write source WAL/SHM sidecars. Open a
    # private copy, including committed WAL, rather than touching the original.
    source, target = Path(source), Path(target)
    staging = Path(tempfile.mkdtemp(prefix="sqlite-source-", dir=target.parent))
    local = staging / "source.db"
    for suffix in ["", "-wal", "-shm"]:
        path = Path(str(source) + suffix)
        if path.exists():
            shutil.copy2(path, Path(str(local) + suffix))
    with closing(sqlite3.connect(local)) as src, closing(sqlite3.connect(target)) as dst, dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")


def training_progress(line):
    match = re.search(r"Training progress: iteration=(\d+) total=(\d+)", line)
    if not match:
        return None
    step, total = map(int, match.groups())
    if total != 15000 or not 0 <= step <= total:
        raise ValueError("Brush reported a different recapture training budget")
    return step, 100 * step / total


def retained_reference(project):
    """Select by explicit receipts, never directory age or a similarly named PLY."""
    colmap = project / "work/colmap"
    joint = colmap / "joint-sfm/receipt.json"
    if joint.is_file():
        value = load(joint)
        if value.get("status") != "complete" or value.get("profile") != PROFILE:
            raise ValueError("incomplete joint SfM source")
        return {"model": colmap / "sparse/0", "database": colmap / "database.db",
                "features": colmap / "joint-sfm/features.h5", "aliases": False, "migrate": False}
    plain = colmap / "splatcapture-plain-sfm"
    if (plain / "receipt.json").is_file():
        value = load(plain / "receipt.json")
        if value.get("status") != "complete" or value.get("training_feature_family") != "superpoint":
            raise ValueError("incomplete original SuperPoint map")
        model = Path(value.get("training_sparse_retained", plain / "final-ba"))
        if (model / "0/cameras.bin").is_file():
            model /= "0"
        return {"model": model, "database": plain / "learned.db",
                "features": plain / "features.h5", "aliases": True, "migrate": False}
    # Old projects have exact original cameras and SIFT tracks but no SP rows.
    # They are not fed into the SP mapper: build a same-pose SP reference first.
    return {"model": colmap / "sparse/0", "database": colmap / "database.db",
            "features": None, "aliases": False, "migrate": True}


def main():
    request = load(sys.argv[1])
    project, source = Path(request["project"]), Path(request["source_project"])
    gpu = os.environ["GPU"]
    if gpu not in {str(i) for i in range(8)} or os.environ.get("CUDA_VISIBLE_DEVICES") != gpu:
        raise ValueError("joint recapture requires its existing single GPU0-7 lease")
    sys.path.insert(0, str(SCRIPTS / "experiments/ooosplat080"))
    from learned_observation_audit import configure_offline_hloc
    from ooosplat_plain_sfm import verify_runtime, digest
    verify_runtime()
    configure_offline_hloc()
    import h5py
    import numpy as np
    import pycolmap
    from hloc import extract_features, match_features, reconstruction, triangulation
    from calibrated_verification import verification_options
    from seeded_mapper_benchmark import command_options, final_commands, model_directories, model_stats, seed_feature_identity
    from learned_seed_mapper import known_pose_arguments
    from ooosplat_plain_sfm_worker import pose_reference, registered
    from post_ba_cleanup import official_filter, camera_state, assert_camera_state
    from runtime_resources import environment_slot
    from ooosplat_060_ba import run as run_ba
    from ooosplat_060_runtime import configuration
    from ooosplat_multicamera import prepare_brush_arguments, VIDEO_PROFILE_VARIABLE, VIDEO_PROFILE
    from ooosplat_pipeline import emit
    from PIL import Image

    root = project / "work/colmap/joint-sfm"
    root.mkdir(parents=True, exist_ok=False)
    frames, feature_images = project / "work/frames", project / "work/colmap_frames"
    frames.mkdir(parents=True)
    feature_images.mkdir()
    config = configuration(os.environ)
    binary = config["binary"]
    environment = os.environ.copy()
    environment["LD_LIBRARY_PATH"] = config["library_path"]
    environment.pop("LD_PRELOAD", None)
    timings = {}
    report = {"profile": PROFILE, "status": "running", "source_project": str(source),
              "old_poses_fixed": False, "gaussian_warm_start": False,
              "feature_family": "superpoint", "matcher": "lightglue", "phase_seconds": timings}
    source_before = {}

    def bind(path):
        path = Path(path).resolve(strict=True)
        if not path.is_relative_to(source):
            raise ValueError("reference cache leaves the retained source project")
        source_before[str(path)] = digest(path)
        return path

    def phase(name, percent, label):
        from gpu_runtime import wait_for_gpu
        wait_for_gpu(os.environ)
        report["stage"] = name
        write(root / "receipt.json", report)
        emit("colmap", percent, label)
        timing = {"reference": "sfm_cache", "retrieval": "feature_matching",
                  "features": "feature_extraction", "matching": "feature_matching",
                  "verification": "geometry_verification", "complete": "validation"}.get(name, "mapping_ba")
        print(f"@@GSPLAT_TIMING\t{timing}", flush=True)

    def command(label, argv, *, ba=False):
        from gpu_runtime import wait_for_gpu
        wait_for_gpu(environment)
        from ooosplat_cpu_budget import native_command
        argv = native_command(argv, environment)
        write(root / (label + "-command.json"), {"argv": argv})
        with environment_slot(os.environ, "sfm"):
            tick = time.monotonic()
            with (root / (label + ".log")).open("x") as log:
                if ba:
                    # Preserve full raw solver output and the real backend audit.
                    stdout, stderr = os.dup(1), os.dup(2)
                    try:
                        os.dup2(log.fileno(), 1); os.dup2(log.fileno(), 2)
                        run_ba(argv, database)
                    finally:
                        os.dup2(stdout, 1); os.dup2(stderr, 2)
                        os.close(stdout); os.close(stderr)
                else:
                    subprocess.run(argv, env=environment, stdout=log, stderr=subprocess.STDOUT, check=True)
            timings[label] = time.monotonic() - tick

    reference = retained_reference(source)
    for name in ["cameras.bin", "images.bin", "points3D.bin"]:
        bind(reference["model"] / name)
    bind(reference["database"])
    old_model = pycolmap.Reconstruction(reference["model"])
    database = project / "work/colmap/database.db"
    snapshot_database(reference["database"], database)
    with closing(sqlite3.connect(database)) as db:
        old_ids = dict(db.execute("SELECT name,image_id FROM images"))
        old_verified_pairs = list(db.execute("SELECT pair_id FROM two_view_geometries WHERE rows>0"))
    old_names = sorted(old_ids)
    old_registered = {im.name for im in old_model.images.values() if im.has_pose}
    if not old_registered <= set(old_names):
        raise ValueError("original map and feature database image IDs differ")
    for name in old_names:
        for directory, target in [("work/frames", frames), ("work/colmap_frames", feature_images)]:
            origin = checked_file(source / directory, name)
            dest = target / name; dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, dest)
    new_names = []
    for index, path in enumerate(request["images"]):
        origin = Path(path).resolve(strict=True)
        name = f"recapture_{index:06d}{origin.suffix.lower()}"
        if name in old_ids:
            raise ValueError("supplemental image collides with original source")
        shutil.copy2(origin, frames / name)
        # Keep Alpha for training. Feature images use the native binary mask rule.
        with Image.open(origin) as image:
            if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
                rgba = np.asarray(image.convert("RGBA"))
                rgb = rgba[:, :, :3].copy(); rgb[rgba[:, :, 3] < 128] = 0
                Image.fromarray(rgb).save(feature_images / name)
            else:
                shutil.copy2(origin, feature_images / name)
        new_names.append(name)
    report.update(original_images=len(old_names), supplemental_images=len(new_names),
                  reference_migrated=reference["migrate"], new_names=new_names)
    phase("reference", 2, "Reusing the original SuperPoint map and features to prepare the recapture")
    features = root / "features.h5"
    with pycolmap.Database.open(database) as db:
        for camera in old_model.cameras.values():
            db.update_camera(camera)
    if not reference["migrate"]:
        bind(reference["features"])
        with h5py.File(reference["features"], "r") as src, h5py.File(features, "x") as dst:
            for name in old_names:
                key = "sp_" + name if reference["aliases"] else name
                src.copy(src[key], dst, name=name)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            seed_feature_identity(registered(old_model), db)
    else:
        # Reset all SIFT feature axes before importing SP, including geometry.
        with closing(sqlite3.connect(database)) as db, db:
            for table in ["keypoints", "descriptors", "matches", "two_view_geometries"]:
                db.execute("DELETE FROM " + table)
        old_pairs = set()
        by_id = {v: k for k, v in old_ids.items()}
        for pair, in old_verified_pairs:
            old_pairs.add((by_id[pair // 2147483647], by_id[pair % 2147483647]))
        migration_pairs = root / "reference-pairs.txt"
        migration_pairs.write_text("".join(f"{a} {b}\n" for a, b in sorted(old_pairs)))
        extract_features.main(copy.deepcopy(extract_features.confs["superpoint_inloc"]), feature_images,
                              image_list=old_names, feature_path=features, as_half=False)
        old_matches = root / "reference-matches.h5"
        match_features.main(copy.deepcopy(match_features.confs["superpoint+lightglue"]), migration_pairs,
                            features, matches=old_matches)
        with pycolmap.Database.open(database) as db:
            for camera in old_model.cameras.values():
                db.update_camera(camera)
            triangulation.import_features(old_ids, db, features)
            triangulation.import_matches(old_ids, db, migration_pairs, old_matches)
        with environment_slot(os.environ, "sfm"):
            pycolmap.verify_matches(database, migration_pairs, options=verification_options(random_seed=42))
        pose_only = root / "source-poses"; pose_only.mkdir()
        pose_reference(old_model, old_ids, pycolmap).write(pose_only)
        migrated = root / "source-sp-map"; migrated.mkdir()
        command("reference-triangulation", known_pose_arguments(binary, database, feature_images, pose_only, migrated), ba=True)
        old_model = pycolmap.Reconstruction(migrated)
        if not old_model.points3D:
            raise ValueError("original saved poses cannot form a SuperPoint reference; reprocess the original scan first")

    # Candidate retrieval is independent of the geometric feature database.
    phase("retrieval", 8, "Finding overlapping original and recapture views without rematching original pairs")
    retrieval_db = root / "retrieval.db"
    canonical_sift = source / "work/colmap/database.db"
    if reference["migrate"] or reference["aliases"]:
        bind(canonical_sift)
        snapshot_database(canonical_sift, retrieval_db)
    else:
        # Joint results are not public roots, but support a coherent standalone cache.
        canonical_sift = source / "work/colmap/joint-sfm/retrieval.db"
        bind(canonical_sift)
        snapshot_database(canonical_sift, retrieval_db)
    query = root / "query-images.txt"; query.write_text("\n".join(new_names) + "\n")
    old_list = root / "reference-images.txt"; old_list.write_text("\n".join(sorted(old_registered)) + "\n")
    engine = SCRIPTS / "recapture_colmap_engine.py"
    env_clean = os.environ.copy(); env_clean.pop("LD_LIBRARY_PATH", None); env_clean.pop("LD_PRELOAD", None)
    env_clean.update(
        SPLATCAPTURE_RECAPTURE_SOURCE_IDENTITY=digest(canonical_sift),
        SPLATCAPTURE_RECAPTURE_EXECUTION_IDENTITY=hashlib.sha256(json.dumps({
            "native_binary": config["sha256"], "adapter": digest(SCRIPTS / "recapture_retrieval_cache.py"),
            "profile": PROFILE}, sort_keys=True).encode()).hexdigest(),
        SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE=request["retrieval_cache"],
    )
    extract = [sys.executable, str(engine), "feature_extractor", "--database_path", str(retrieval_db),
               "--image_path", str(feature_images), "--image_list_path", str(query),
               "--ImageReader.single_camera", "0", "--ImageReader.camera_model", "SIMPLE_RADIAL",
               "--FeatureExtraction.use_gpu", "1", "--FeatureExtraction.gpu_index", "0",
               "--SiftExtraction.max_num_features", "8192", "--FeatureExtraction.max_image_size", "1920"]
    tick = time.monotonic()
    with (root / "retrieval-features.log").open("x") as log:
        subprocess.run(extract, env=env_clean, stdout=log, stderr=subprocess.STDOUT, check=True)
    vocab = Path(request["vocabulary_path"]).resolve(strict=True)
    retrieve = [sys.executable, str(engine), "vocab_tree_retriever", "--database_path", str(retrieval_db),
                "--vocab_tree_path", str(vocab), "--database_image_list_path", str(old_list),
                "--query_image_list_path", str(query), "--num_images", "30"]
    active_query = None; retrieved = []
    with (root / "retrieval.log").open("x") as log:
        process = subprocess.Popen(retrieve, env=env_clean, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            log.write(line)
            if "Querying for image " in line:
                active_query = line.split("Querying for image ", 1)[1].rsplit(" [", 1)[0].strip()
            elif "image_name=" in line and active_query in new_names:
                ref = line.split("image_name=", 1)[1].rsplit(", score=", 1)[0]
                if ref in old_registered:
                    retrieved.append((ref, active_query))
        if process.wait():
            raise RuntimeError("cross-session retrieval failed; see retrieval.log")
    timings["retrieval_including_sift_candidates_only"] = time.monotonic() - tick
    from collections import Counter
    covisible = {}
    for image in old_model.images.values():
        if not image.has_pose:
            continue
        counts = Counter()
        for p in image.points2D:
            if p.has_point3D():
                for observation in old_model.points3D[p.point3D_id].track.elements:
                    other = old_model.images[observation.image_id]
                    if other.name != image.name:
                        counts[other.name] += 1
        covisible[image.name] = [name for name, _ in counts.most_common(3)]
    pairs = propose_pairs(sorted(old_registered), new_names, retrieved, covisible, sequential=request["video"])
    pairs_file = root / "pairs.txt"; pairs_file.write_text("".join(f"{a} {b}\n" for a, b in pairs))
    report["candidate_pairs"] = len(pairs)
    phase("features", 18, "Extracting SuperPoint features from recapture images only")
    tick = time.monotonic()
    extract_features.main(copy.deepcopy(extract_features.confs["superpoint_inloc"]), feature_images,
                          image_list=new_names, feature_path=features, as_half=False)
    timings["new_superpoint_features"] = time.monotonic() - tick
    phase("matching", 25, "Matching recapture images to the original map and to each other with LightGlue")
    tick = time.monotonic()
    matches = root / "matches.h5"
    match_features.main(copy.deepcopy(match_features.confs["superpoint+lightglue"]), pairs_file, features, matches=matches)
    timings["new_lightglue_matching"] = time.monotonic() - tick
    # Separate capture-session cameras: equal dimensions do not prove equal zoom.
    groups = {}
    for name in new_names:
        with Image.open(feature_images / name) as image:
            groups.setdefault(image.size, []).append(name)
    for (width, height), group in groups.items():
        camera = pycolmap.Camera(model="SIMPLE_RADIAL", width=width, height=height,
                                 params=[1.2 * max(width, height), width / 2, height / 2, 0.])
        with pycolmap.Database.open(database) as db:
            camera_id = db.write_camera(camera)
        reconstruction.import_images(feature_images, database, pycolmap.CameraMode.SINGLE,
                                     image_list=group, options={"existing_camera_id": camera_id})
    image_ids = reconstruction.get_image_ids(database)
    with pycolmap.Database.open(database) as db:
        triangulation.import_features({n: image_ids[n] for n in new_names}, db, features)
        triangulation.import_matches(image_ids, db, pairs_file, matches)
    phase("verification", 43, "Verifying the geometry of original-to-recapture matches")
    with environment_slot(os.environ, "sfm"):
        tick = time.monotonic()
        pycolmap.verify_matches(database, pairs_file, options=verification_options(random_seed=42))
        timings["new_geometric_verification"] = time.monotonic() - tick
    seed = root / "seed"; seed.mkdir(); old_model.write(seed)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        seed_feature_identity(registered(old_model), db)
    phase("mapper", 55, "Extending the original map and jointly optimizing cameras and 3D points")
    output = root / "models"; output.mkdir()
    argv = command_options(binary, database, feature_images, seed, output)
    argv[argv.index("--Mapper.ba_global_function_tolerance") + 1] = "0.000001"
    command("mapper", argv, ba=True)
    usable = [(model_stats(pycolmap.Reconstruction(p)), p) for p in model_directories(output)]
    usable = [(s, p) for s, p in usable if s["finite_usable"]]
    if not usable:
        raise ValueError("joint continuation produced no finite reconstruction")
    _, selected = max(usable, key=lambda row: row[0]["registered_images"])
    tri, final = root / "triangulated", root / "final-ba"; tri.mkdir(); final.mkdir()
    commands = final_commands(binary, database, feature_images, selected, tri, final)
    phase("triangulation", 85, "Triangulating original and recapture views together")
    command("triangulation", commands[0], ba=True)
    phase("global-ba", 94, "Running joint global bundle adjustment and filtering outlier observations")
    command("global-ba", commands[1], ba=True)
    model = pycolmap.Reconstruction(final); before = camera_state(model)
    cleanup = official_filter(model, pycolmap); assert_camera_state(before, camera_state(model))
    model.write(final)
    registered_names = {im.name for im in model.images.values() if im.has_pose}
    added = len(set(new_names) & registered_names)
    if not added:
        raise ValueError("No recapture images could be registered. Capture a static area that overlaps the original scene.")
    if not old_registered & registered_names:
        raise ValueError("joint continuation has no original registered cameras")
    sparse = project / "work/colmap/sparse/0"; sparse.mkdir(parents=True); model.write(sparse)
    for camera in model.cameras.values():
        with pycolmap.Database.open(database) as db:
            db.update_camera(camera)
    report.update(status="complete", stage="complete", registered_images=len(registered_names),
                  registered_new_images=added, points3d=len(model.points3D), cleanup=cleanup,
                  original_registered_retained=len(old_registered & registered_names),
                  original_registered_lost=sorted(old_registered - registered_names))
    write(root / "receipt.json", report)
    phase("complete", 100, "Recapture views are in the original SfM map. Starting standard Brush training.")
    # A paired warp must use the NEW cameras, never the old undistorted images.
    dataset = project / "work/brush/dataset"; (dataset / "sparse/0").mkdir(parents=True)
    model.write(dataset / "sparse/0")
    (dataset / "images").mkdir()
    for name in registered_names:
        shutil.copy2(frames / name, dataset / "images" / name)
    os.environ[VIDEO_PROFILE_VARIABLE] = VIDEO_PROFILE
    training = project / "work/brush/export"; training.mkdir()
    args = brush_arguments(load(os.environ["OOOSPLAT_PIPELINE_CONFIG"]), dataset, training,
                           initial_points=len(model.points3D))
    prepared = prepare_brush_arguments(args, dict(os.environ))
    paired = Path(prepared[-1])
    if any(p.suffix == ".ply" for p in paired.iterdir()):
        raise ValueError("joint SfM training must initialize from sparse points, not an old Gaussian PLY")
    emit("training", 0, "Training jointly on original and recapture images for 15,000 steps")
    train_env = os.environ.copy(); train_env.pop(VIDEO_PROFILE_VARIABLE, None)
    tick = time.monotonic()
    with (root / "brush-training.log").open("x") as log:
        trainer = subprocess.Popen([sys.executable, str(SCRIPTS / "recapture_joint_brush.py"), *prepared],
                                  env=train_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, bufsize=1)
        last_progress = -1.
        for line in trainer.stdout:
            log.write(line)
            actual = training_progress(line)
            if actual is not None and actual[1] >= last_progress + .5:
                emit("training", actual[1], f"Joint training: {actual[0]}/15000")
                last_progress = actual[1]
        if trainer.wait():
            raise RuntimeError("joint Brush training failed; see brush-training.log")
    timings["brush_training"] = time.monotonic() - tick
    shutil.copy2(training / "model.ply", project / "final.ply")
    from plyfile import PlyData
    splats = len(PlyData.read(project / "final.ply")["vertex"].data)
    # The caller supplies true old+new frame timing, independent of BA gauge.
    calibrated = pycolmap.Reconstruction(paired / "sparse/0")
    views = []
    for image in calibrated.images.values():
        camera = calibrated.cameras[image.camera_id]
        matrix = np.eye(4); matrix[:3] = image.cam_from_world().matrix()
        views.append({"name": image.name, "path": str(paired / "images" / image.name),
                      "width": camera.width, "height": camera.height,
                      "K": camera.calibration_matrix().tolist(), "w2c": matrix.tolist(),
                      "timestamp": request["timestamps"][image.name]})
    views.sort(key=lambda row: row["timestamp"])
    write(Path(request["job_dir"]) / "camera-views.json", {
        "views": views, "duration": request["duration"], "input_kind": request["input_kind"],
        "frame_timestamps": request["timestamps"], "timing": "original timeline followed by separate recapture timeline"})
    if any(digest(Path(path)) != sha for path, sha in source_before.items()):
        raise ValueError("original SfM source changed during recapture")
    report.update(gaussians=splats, source_cache_sha256=source_before, source_unchanged=True)
    write(root / "receipt.json", report)
    write(project / "state.json", {"stage": "completed", "engine": PROFILE,
          "brushTraining": {"iteration": 15000, "splats": splats},
          "recapture": {"sourceProjectPath": str(source), "newNames": new_names}})
    write(Path(request["job_dir"]) / "ooosplat-result.json", {
        "projectPath": str(project), "engine": PROFILE, "registeredImages": len(views),
        "inputImages": len(old_names) + len(new_names), "points3d": len(model.points3D),
        "splats": splats, "iterations": 15000})


if __name__ == "__main__":
    main()
