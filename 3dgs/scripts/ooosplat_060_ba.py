"""Two-level adapter for the SAME upstream 0.6 BA selector, not a new heuristic."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

from ooosplat_060_runtime import BACKEND, ROOT, configuration
from ooosplat_matching import option_value
from ooosplat_cpu_budget import native_command, native_environment as cpu_environment

DISABLED: dict[str, str] = {}
BA_COMMANDS = {"mapper", "image_registrator", "point_triangulator", "bundle_adjuster"}
LOCAL_PROFILE_VARIABLE = "OOOSPLAT_LOCAL_BA_PROFILE"
LOCAL_GPU_PROFILE = "caspar-local-v1"


def local_profile(environment: dict[str, str]) -> str | None:
    value = environment.get(LOCAL_PROFILE_VARIABLE)
    if value is None:
        return None
    if value != LOCAL_GPU_PROFILE:
        raise ValueError("Unknown experimental local BA profile")
    if not enabled(environment):
        raise ValueError("Local Caspar experiment requires the pinned 0.6 backend")
    return value


def enabled(environment: dict[str, str]) -> bool:
    return environment.get("OOOSPLAT_COLMAP_BACKEND") == BACKEND


def native_environment(environment: dict[str, str]) -> dict[str, str]:
    selected = cpu_environment(environment)
    if enabled(selected):
        runtime = configuration(selected)
        selected["LD_LIBRARY_PATH"] = runtime["library_path"]
        selected.pop("LD_PRELOAD", None)
    return selected


def arguments(command: list[str], selection: dict, *, local: str | None = None) -> list[str]:
    if local not in {None, LOCAL_GPU_PROFILE}:
        raise ValueError("Unknown experimental local BA profile")
    if len(command) < 2 or command[1] not in BA_COMMANDS:
        return command.copy()
    local_gpu = local and (selection["gpu_index"] is not None or selection.get("local_gpu_index") == 0)
    if local and command[1] != "bundle_adjuster" and not local_gpu:
        raise RuntimeError("Local Caspar experiment requires a passed GPU execution probe")
    remove = {
        "--Mapper.ba_use_gpu", "--Mapper.ba_gpu_index", "--Mapper.ba_local_backend",
        "--Mapper.ba_global_backend", "--BundleAdjustment.backend",
        "--BundleAdjustmentCeres.use_gpu", "--BundleAdjustmentCeres.gpu_index",
        "--BundleAdjustmentCaspar.gpu_index", "--log_level",
    }
    result, index = command[:2], 2
    while index < len(command):
        flag, equal, _ = command[index].partition("=")
        if flag in remove:
            if not equal and (index + 1 >= len(command) or command[index + 1].startswith("--")):
                raise ValueError(f"missing BA option value: {flag}")
            index += 1 if equal else 2
        else:
            result.append(command[index])
            index += 1
    caspar = selection["gpu_index"] is not None
    if command[1] == "bundle_adjuster":
        result += ["--BundleAdjustment.backend", "CASPAR" if caspar else "CERES"]
        if caspar:
            result += ["--BundleAdjustmentCaspar.gpu_index", "0"]
    else:
        result += ["--Mapper.ba_local_backend", "CASPAR" if local else "CERES",
                   "--Mapper.ba_global_backend", "CASPAR" if caspar else "CERES"]
        if caspar or local_gpu:
            result += ["--Mapper.ba_gpu_index", "0"]
    if caspar:
        result += ["--log_level", "2"]
    return result


def run(command: list[str], database: Path | None = None) -> dict | None:
    environment = os.environ.copy()
    from gpu_runtime import wait_for_gpu
    wait_for_gpu(environment)
    command = native_command(command, environment)
    local = local_profile(environment)
    if not enabled(environment):
        subprocess.run(command, check=True)
        return None
    environment = native_environment(environment)
    if len(command) < 2 or command[1] not in BA_COMMANDS:
        subprocess.run(command, check=True, env=environment)
        return None
    gpu = environment.get("GPU", "")
    if gpu not in {str(i) for i in range(8)} or environment.get("CUDA_VISIBLE_DEVICES") != gpu:
        raise ValueError("BA requires the same single GPU0-7 lease as its task")
    runtime = configuration(environment)
    environment["LD_LIBRARY_PATH"] = runtime["library_path"]
    environment.pop("LD_PRELOAD", None)
    if database is None:
        database = Path(environment["OOOSPLAT_BA_DATABASE"])
    database = database.resolve(strict=True)
    if (environment.get('SPLAT_PLAIN_SPEED_PROFILE')=='main-gpu-single-verification-v1'
            and database.name=='upstream-main-map.db'):
        # Main-map GPU backend selection only; all other geometry/training
        # settings remain byte-for-byte in the job's recorded recipe.
        source=Path(environment['OOOSPLAT_PIPELINE_CONFIG'])
        selected=json.loads(source.read_text())
        selected['caspar']['minimumKeypoints']=1
        selected['caspar']['minimumVerifiedMatches']=1
        config_path=database.parent/'plain-main-gpu-config.json'
        if config_path.exists():
            if json.loads(config_path.read_text())!=selected:raise ValueError('Main GPU recipe changed in this job')
        else:
            with config_path.open('x') as stream:json.dump(selected,stream,indent=2)
        environment['OOOSPLAT_PIPELINE_CONFIG']=str(config_path)
    key = runtime["binary"] + ":" + gpu
    selector = Path(environment.get("OOOSPLAT_BA_SELECTOR", str(ROOT / "ooosplat-ba-select")))
    if key in DISABLED:
        selection = {"gpu_index": None, "detail": DISABLED[key]}
    else:
        selected = subprocess.check_output(
            [str(selector), "--colmap", runtime["binary"], "--database", str(database)],
            env=environment, text=True,
        )
        selection = json.loads(selected)
    if local and command[1] != "bundle_adjuster" and selection["gpu_index"] is None:
        # The author's size gate applies to GLOBAL BA, not a requirement that
        # a local window contain millions of features. Probe local Caspar on
        # the same GPU without changing the ordinary global size decision.
        probe_config = json.loads(Path(environment["OOOSPLAT_PIPELINE_CONFIG"]).read_text())
        probe_config["caspar"].update(minimumKeypoints=1, minimumVerifiedMatches=1)
        path = database.parent / "local-gpu-probe-config.json"
        if path.exists() and json.loads(path.read_text()) != probe_config:
            raise ValueError("local GPU probe recipe changed within this job")
        if not path.exists():
            with path.open("x") as stream:
                json.dump(probe_config, stream, indent=2)
        probe_env = dict(environment, OOOSPLAT_PIPELINE_CONFIG=str(path))
        probe = json.loads(subprocess.check_output(
            [str(selector), "--colmap", runtime["binary"], "--database", str(database)],
            env=probe_env, text=True))
        if probe["gpu_index"] is None:
            raise RuntimeError("Local Caspar requires a passed GPU execution probe")
        selection = {**selection, "local_gpu_index": 0, "local_execution_probe": probe}
    effective = arguments(command, selection, local=local)
    raw_output = Path(option_value(effective[1:], "--output_path"))
    output = raw_output.resolve()
    if raw_output.is_symlink() or output == database.parent or not output.is_relative_to(database.parent):
        raise ValueError("BA output must remain inside this job's database workspace")
    retry_safe = output.is_dir() and not any(output.iterdir())
    if not retry_safe:
        raise ValueError("two-level BA requires a new empty output model")
    audit = {"command": command[1], "database": str(database), "physical_gpu": int(gpu),
             "selection": selection, "effective_arguments": effective, "retried_ceres": False}
    print("[SplatCapture BA 0.6] " + selection["detail"], flush=True)
    if local:
        audit["experimental_local_ba_profile"] = local
        audit["local_cpu_fallback_forbidden"] = True
        print("[SplatCapture local BA experiment] effective local backend CASPAR; "
              "CPU fallback forbidden for this treatment", flush=True)
    result = subprocess.run(effective, env=environment, check=False)
    if result.returncode != 0 and selection["gpu_index"] is not None and not local:
        DISABLED[key] = f"Caspar disabled after {command[1]} exited {result.returncode}"
        if not retry_safe or output.is_symlink():
            raise RuntimeError("Caspar failed; refusing to reset a pre-existing model for retry")
        # Preserve failed experiment data, never delete/overwrite input models.
        failed = output.with_name(output.name + ".caspar-failed-" + uuid.uuid4().hex[:8])
        output.rename(failed)
        output.mkdir()
        selection = {"gpu_index": None, "detail": DISABLED[key]}
        effective = arguments(command, selection)
        audit.update(retried_ceres=True, failed_output=str(failed), retry_arguments=effective)
        result = subprocess.run(effective, env=environment, check=False)
    audit["exit_code"] = result.returncode
    path = database.parent / "splatcapture-ba-060.json"
    previous = json.loads(path.read_text()) if path.exists() else []
    previous.append(audit)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(previous, indent=2) + "\n")
    temporary.replace(path)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, effective)
    return audit
