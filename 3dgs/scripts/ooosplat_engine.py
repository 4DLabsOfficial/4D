#!/usr/bin/env python3
"""Isolate upstream engines and apply explicitly selected official SfM options."""

from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import sys
import uuid
from pathlib import Path

from ooosplat_060_runtime import BACKEND as BACKEND_060
from ooosplat_060_runtime import configuration as runtime_060_configuration
from ooosplat_large import plan as large_dataset_plan
from ooosplat_main_first import plan as main_first_plan
from ooosplat_main_first import reader_environment
from ooosplat_matching import MATCHERS, matching_arguments, record_matching_policy
from ooosplat_routing import colmap_environment as routed_colmap_environment
from ooosplat_routing import record as record_processing_policy
from ooosplat_cpu_budget import arguments as runtime_cpu_arguments
from ooosplat_cpu_budget import native_environment as runtime_cpu_environment

COLMAP = Path("/data/3dgs/conda_envs/colmap4/bin/colmap")
NATIVE_COLMAP = Path("/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/bin/colmap")
BACKEND_VARIABLE = "OOOSPLAT_COLMAP_BACKEND"
SFM_PROFILE_VARIABLE = "OOOSPLAT_SFM_PROFILE"
SFM_PROFILE = "seed42-bounded-v1"
BA_PROFILE_VARIABLE = "OOOSPLAT_BA_PROFILE"
BA_PROFILE = "ceres-cuda-v1"
BA_PROFILE_060 = "upstream-060-v1"
NATIVE_LIBRARIES = ":".join(
    (
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/lib",
        "/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/thirdparty",
        "/data/3dgs/conda_envs/colmap4/lib",
        "/data/3dgs/conda_envs/gsplat-ppisp/lib",
        "/data/3dgs/conda_envs/gsplat-ppisp/targets/x86_64-linux/lib",
    )
)
BRUSH = Path(
    "/data1/3dgs/3dgs_experiments/photos90_ooosplat_original_20261004/dependencies/brush-v0.3.0/brush-app-x86_64-unknown-linux-gnu/brush_app"
)
BRUSH_SHA = "13d28ee06a388bc4e987774e890b594d60a75bba26064e82b4ee338a78f158a4"
IMAGE = "nvidia/cuda:13.2.0-base-ubuntu24.04"


def vulkan_icd():
    for path in (Path("/usr/share/vulkan/icd.d/nvidia_icd.json"),
                 Path("/etc/vulkan/icd.d/nvidia_icd.json")):
        if path.is_file():
            return path
    raise FileNotFoundError("Missing NVIDIA Vulkan driver description")


LIBRARIES = (
    "libvulkan.so.1",
    "libX11.so.6",
    "libXext.so.6",
    "libxcb.so.1",
    "libXau.so.6",
    "libXdmcp.so.6",
    "libbsd.so.0",
    "libmd.so.0",
    "libwayland-client.so.0",
    "libffi.so.8",
    "libstdc++.so.6",
    "libEGL.so.1",
    "libGLdispatch.so.0",
)


def colmap_configuration(environment: dict[str, str]) -> dict[str, str]:
    # Preserve the backend of already-running CLI jobs which inherited no
    # selector. New pipeline invocations explicitly pin the successful build.
    backend = environment.get(BACKEND_VARIABLE, "conda42")
    if backend == BACKEND_060:
        return runtime_060_configuration(environment)
    if backend == "native-success42":
        return {
            "backend": backend,
            "binary": str(NATIVE_COLMAP),
            "sha256": "31cf33bbc17d03369c3c1378cd9e9ae18a1e27fbaad700c35c1b676cabc56de6",
            "library_path": NATIVE_LIBRARIES,
            "successful_reference": "photos90_ooosplat_original_20261004/balanced_1600",
        }
    if backend == "conda42":
        return {
            "backend": backend,
            "binary": str(COLMAP),
            "sha256": "4968fb091f58418e9ab715fd507444c161207a540b47fd32ccb0accead6fe79d",
            "library_path": "/data/3dgs/conda_envs/colmap4/lib",
        }
    raise ValueError(f"unknown COLMAP backend: {backend}")


def verify_colmap(configuration: dict[str, str]) -> dict[str, str]:
    digest = hashlib.sha256()
    with Path(configuration["binary"]).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != configuration["sha256"]:
        raise RuntimeError("COLMAP binary differs from its pinned successful recipe")
    return configuration.copy()


def sfm_configuration(environment: dict[str, str]) -> dict | None:
    """An absent selector preserves in-flight jobs' original CLI options."""
    profile = environment.get(SFM_PROFILE_VARIABLE)
    if profile is None:
        return None
    if profile != SFM_PROFILE:
        raise ValueError(f"unknown SfM profile: {profile}")
    if environment.get(BACKEND_VARIABLE) not in {"native-success42", BACKEND_060}:
        raise ValueError("seed42-bounded-v1 requires the pinned native COLMAP 4.2")
    return {
        "profile": profile,
        "two_view_geometry_random_seed": 42,
        "matching_num_threads": 32,
        "mapper_num_threads": 8,
        "mapper_random_seed": "unchanged upstream default (-1)",
        "options_source": "official COLMAP flags, selected values; not upstream defaults",
        "reuse_previous_reconstruction": False,
    }


def colmap_sfm_arguments(args: list[str], environment: dict[str, str]) -> list[str]:
    """Bound parallelism and robust sampling without changing the SfM algorithm.

    Mapper's seed is deliberately NOT overridden: the repeated 103/104-second
    successful controls used its upstream default. Probes and other commands
    remain intact. Remove any duplicates, including --flag=value syntax.
    """
    configuration = sfm_configuration(environment)
    if (
        configuration is None
        or not args
        or any(arg in {"-h", "--help", "--version"} for arg in args)
    ):
        return args.copy()
    if args[0] in MATCHERS | {"matches_importer"}:
        overrides = {
            "--FeatureMatching.num_threads": str(configuration["matching_num_threads"]),
            "--TwoViewGeometry.random_seed": str(configuration["two_view_geometry_random_seed"]),
        }
    elif args[0] == "mapper":
        overrides = {"--Mapper.num_threads": str(configuration["mapper_num_threads"])}
    else:
        return args.copy()
    output = []
    index = 0
    while index < len(args):
        argument = args[index]
        flag, separator, _value = argument.partition("=")
        if flag in overrides:
            if not separator and (index + 1 >= len(args) or args[index + 1].startswith("--")):
                raise ValueError(f"missing COLMAP option value: {flag}")
            index += 1 if separator else 2
        else:
            output.append(argument)
            index += 1
    for flag, value in overrides.items():
        output.extend((flag, value))
    return output


def ba_configuration(environment: dict[str, str]) -> dict | None:
    """Explicit GPU solver request; absence preserves old parents' CPU BA.

    This is not a promise that every adjustment uses CUDA: COLMAP's official
    image-count thresholds and runtime GPU fallback remain in effect.
    """
    profile = environment.get(BA_PROFILE_VARIABLE)
    if profile is None:
        return None
    if profile == BA_PROFILE_060:
        if environment.get(BACKEND_VARIABLE) != BACKEND_060:
            raise ValueError("upstream-060-v1 requires pinned COLMAP 4.2.1")
        selected = {
            "profile": profile, "backend": "upstream automatic selection",
            "selection": "official threshold + real Caspar execution probe",
            "small_adjustments": "Ceres CPU (upstream default)",
            "runtime_fallback": "failed Caspar mapper retries Ceres once",
            "quality_options": "upstream 0.6 iterations/tolerances/frequency unchanged",
        }
        if environment.get("OOOSPLAT_LOCAL_BA_PROFILE") == "caspar-local-v1":
            selected.update(local_backend="CASPAR", local_device="GPU",
                            runtime_fallback="no silent CPU fallback for explicit local GPU BA")
        return selected
    if profile != BA_PROFILE:
        raise ValueError(f"unknown BA profile: {profile}")
    if colmap_configuration(environment)["backend"] != "native-success42":
        raise ValueError("ceres-cuda-v1 requires the pinned native COLMAP 4.2")
    return {
        "profile": profile,
        "gpu_requested": True,
        "cuda_local_index": 0,
        "backend": "CERES",
        "min_num_images_gpu_solver": 50,
        "solver_thresholds": "official defaults: dense CUDA <=200, sparse CUDA <=4000",
        "small_adjustments": "official CPU path below 50 images",
        "runtime_fallback": "unchanged COLMAP official GPU failure handling",
        "quality_options": "unchanged iterations, tolerances, refinement and BA frequency",
    }


def colmap_ba_arguments(args: list[str], environment: dict[str, str]) -> list[str]:
    configuration = ba_configuration(environment)
    if (
        configuration is None
        or configuration["profile"] == BA_PROFILE_060
        or not args
        or any(arg in {"-h", "--help", "--version"} for arg in args)
    ):
        return args.copy()
    if args[0] == "mapper":
        overrides = {"--Mapper.ba_use_gpu": "1", "--Mapper.ba_gpu_index": "0"}
    elif args[0] == "bundle_adjuster":
        overrides = {
            "--BundleAdjustmentCeres.use_gpu": "1",
            "--BundleAdjustmentCeres.gpu_index": "0",
        }
    else:
        return args.copy()
    output, index = [], 0
    while index < len(args):
        flag, equal, _ = args[index].partition("=")
        if flag in overrides:
            if not equal and (index + 1 >= len(args) or args[index + 1].startswith("--")):
                raise ValueError(f"missing COLMAP option value: {flag}")
            index += 1 if equal else 2
        else:
            output.append(args[index])
            index += 1
    for flag, value in overrides.items():
        output.extend((flag, value))
    return output


def engine_environment(gpu: int) -> dict[str, str]:
    if gpu not in range(8):
        raise ValueError("only physical GPUs 0-7 are authorized")
    env = os.environ.copy()
    for name in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
    ):
        env.pop(name, None)
    env.update(
        CUDA_DEVICE_ORDER="PCI_BUS_ID",
        CUDA_VISIBLE_DEVICES=str(gpu),
        OMP_NUM_THREADS="8",
        OPENBLAS_NUM_THREADS="1",
    )
    return env


def matching_gpu_arguments(args: list[str]) -> list[str]:
    """Use only the job's owned GPU, remapped to CUDA local index zero.

    Also replace legacy, duplicate and --flag=value forms so inherited old
    multi-GPU selectors cannot re-enable matching loans after a deployment.
    Candidate pairs, geometry sampling and verification threads are unchanged.
    """
    indices = {"--FeatureMatching.gpu_index", "--SiftMatching.gpu_index"}
    output, index = [], 0
    written = False
    while index < len(args):
        flag, equal, _ = args[index].partition("=")
        if flag in indices:
            if not equal and (index + 1 >= len(args) or args[index + 1].startswith("--")):
                raise ValueError("missing matching GPU index")
            if not written:
                output.extend((flag, "0"))
                written = True
            index += 1 if equal else 2
        else:
            output.append(args[index])
            index += 1
    if not written:
        output += ["--FeatureMatching.gpu_index", "0"]
    return output


def brush_dataset(args: list[str]) -> Path:
    """Find the one positional dataset without changing native CLI arguments.

    The pinned cores use value-taking options, but Reshoot v2 appends
    --alpha-mode *after* the positional dataset. It is not necessarily args[-1].
    Fail closed on malformed/ambiguous input instead of mounting an option value.
    """
    positional: list[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument == "--":
            positional.extend(args[index + 1 :])
            break
        if argument.startswith("--"):
            if "=" in argument:
                if not argument.partition("=")[2]:
                    raise ValueError("empty Brush option value")
                index += 1
            else:
                if index + 1 >= len(args) or args[index + 1].startswith("--"):
                    raise ValueError("missing Brush option value")
                index += 2
        elif argument.startswith("-"):
            raise ValueError("unsupported short Brush option")
        else:
            positional.append(argument)
            index += 1
    if len(positional) != 1:
        raise ValueError("exactly one Brush dataset is required")
    dataset = Path(positional[0]).resolve(strict=True)
    if not dataset.is_dir():
        raise ValueError("Brush dataset must be a directory")
    return dataset


def brush_command(args: list[str], gpu: int, name: str) -> tuple[list[str], list[str]]:
    brush, brush_sha = selected_brush(os.environ)
    expected = subprocess.check_output(
        ["nvidia-smi", f"--id={gpu}", "--query-gpu=uuid", "--format=csv,noheader"],
        text=True,
    ).strip()
    if not re.fullmatch(r"GPU-[0-9a-f-]+", expected):
        raise RuntimeError("invalid GPU UUID")
    if hashlib.sha256(brush.read_bytes()).hexdigest() != brush_sha:
        raise RuntimeError("Brush binary differs from the selected upstream manifest")
    dataset = brush_dataset(args)
    export = Path(args[args.index("--export-path") + 1]).resolve(strict=True)
    # Mount original absolute paths, so the actual algorithm's command/output
    # paths are not rewritten. Only the leased GPU is present in the container.
    prefix = [
        "sudo",
        "-n",
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--gpus",
        f"device={expected}",
        "-e",
        "NVIDIA_DRIVER_CAPABILITIES=graphics,compute,utility",
        "-e",
        "VK_DRIVER_FILES=/etc/vulkan/icd.d/nvidia_icd.json",
        "-e",
        "CUBECL_WGPU_DEFAULT_DEVICE=DiscreteGpu(0)",
        "-e",
        "CUBECL_DEFAULT_DEVICE=DiscreteGpu(0)",
        "-e",
        "XDG_CACHE_HOME=/work/.cache",
        "-e",
        "RUST_LOG=info,brush_dataset=warn",
        "-e",
        "OMP_NUM_THREADS=8",
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "--tmpfs",
        "/tmp:rw,size=256m,mode=1777",
        "--mount",
        f"type=bind,src={brush},dst=/opt/brush_app,readonly",
        "--mount",
        f"type=bind,src={dataset},dst={dataset},readonly",
        "--mount",
        f"type=bind,src={export},dst={export}",
        "--mount",
        f"type=bind,src={export},dst=/work",
        "--mount",
        "type=bind,src=/usr/bin/vulkaninfo,dst=/opt/vulkaninfo,readonly",
        "--mount",
        f"type=bind,src={vulkan_icd()},dst=/etc/vulkan/icd.d/nvidia_icd.json,readonly",
        "--mount",
        "type=bind,src=/usr/share/glvnd/egl_vendor.d/10_nvidia.json,dst=/usr/share/glvnd/egl_vendor.d/10_nvidia.json,readonly",
        "--workdir",
        "/work",
    ]
    for library in LIBRARIES:
        source = (Path("/usr/lib/x86_64-linux-gnu") / library).resolve(strict=True)
        prefix += [
            "--mount",
            f"type=bind,src={source},dst=/usr/lib/x86_64-linux-gnu/{library},readonly",
        ]
    preflight = prefix + [
        "--name",
        name + "-preflight",
        "--entrypoint",
        "/opt/vulkaninfo",
        IMAGE,
        "--summary",
    ]
    checked = subprocess.run(preflight, capture_output=True, text=True, check=True)
    (export / "vulkan-preflight.log").write_text(checked.stdout + checked.stderr)
    if re.findall(r"deviceUUID\s*=\s*([0-9a-f-]+)", checked.stdout) != [expected[4:]]:
        raise RuntimeError("Vulkan did not expose exactly the leased GPU")
    return prefix + ["--name", name, "--entrypoint", "/opt/brush_app", IMAGE] + args, [
        name,
        name + "-preflight",
    ]


def selected_brush(environment: dict[str, str]) -> tuple[Path, str]:
    from ooosplat_brush_export import configuration as export_configuration
    export = export_configuration(environment)
    if export is not None:
        return Path(export["binary"]), export["sha256"]
    if environment.get(BACKEND_VARIABLE) == BACKEND_060:
        configured = runtime_060_configuration(environment)
        return Path(configured["brush_binary"]), configured["brush_sha256"]
    return BRUSH, BRUSH_SHA


def run_engine() -> None:
    engine = Path(sys.argv[0]).name
    args = sys.argv[1:]
    gpu = int(os.environ.get("GPU", "4"))
    env = engine_environment(gpu)
    from gpu_runtime import enabled as guarded_gpu, wait_for_gpu
    probe = any(arg in {"-h", "--help", "--version"} for arg in args)
    if not probe:
        wait_for_gpu(env)
    if engine == "colmap":
        from ooosplat_plain_sfm import shared_matching_arguments
        env, processing_audit = routed_colmap_environment(args, env)
        original_command = args[0] if args else None
        args = shared_matching_arguments(args, env, processing_audit)
        if processing_audit is not None and args and original_command != args[0]:
            processing_audit["requested_command"] = original_command
            processing_audit["command"] = args[0]
        configuration = colmap_configuration(env)
        args, matching_audit = matching_arguments(args, env)
        args = colmap_sfm_arguments(args, env)
        args = runtime_cpu_arguments(args, env)
        args = colmap_ba_arguments(args, env)
        if configuration["backend"] in {"native-success42", BACKEND_060}:
            verify_colmap(configuration)
            env["MKL_NUM_THREADS"] = "1"
            env.pop("LD_PRELOAD", None)
        # Apply the libraries only to COLMAP, never to Brush or the renderer.
        env["LD_LIBRARY_PATH"] = configuration["library_path"]
        env = runtime_cpu_environment(env)
        # Upstream probes physical GPUs. CUDA_VISIBLE_DEVICES remaps the one
        # owned physical GPU to local CUDA index zero; change only this index.
        for i, value in enumerate(args[:-1]):
            if value in {
                "--SiftExtraction.use_gpu",
                "--SiftMatching.use_gpu",
                "--FeatureExtraction.use_gpu",
                "--FeatureMatching.use_gpu",
            }:
                # Explicit user request: use Stage5-equivalent COLMAP 4.2
                # CUDA SIFT/matching, despite upstream's Linux CPU detection.
                args[i + 1] = "1"
            if value in {
                "--SiftExtraction.gpu_index",
                "--SiftMatching.gpu_index",
                "--FeatureExtraction.gpu_index",
                "--FeatureMatching.gpu_index",
                "--Mapper.ba_gpu_index",
                "--BundleAdjustmentCaspar.gpu_index",
            }:
                args[i + 1] = "0"
        if configuration["backend"] in {"native-success42", BACKEND_060}:
            for flag in (
                "--SiftExtraction.use_gpu",
                "--SiftMatching.use_gpu",
                "--FeatureExtraction.use_gpu",
                "--FeatureMatching.use_gpu",
            ):
                index_flag = flag.replace("use_gpu", "gpu_index")
                if flag in args and index_flag not in args:
                    args += [index_flag, "0"]
            if (configuration["backend"] == "native-success42" and args
                and args[0] == "feature_extractor" and "--ImageReader.mask_path" in args):
                subprocess.run(
                    [
                        "/data/3dgs/conda_envs/gsplat-service/bin/python",
                        str(Path(__file__).resolve().with_name("ooosplat_mask.py")),
                        args[args.index("--image_path") + 1],
                        args[args.index("--ImageReader.mask_path") + 1],
                    ],
                    check=True,
                    # Do not contaminate Pillow/OpenSSL with native libraries.
                    env=engine_environment(gpu),
                )
        if (
            args
            and args[0]
            in {
                "feature_extractor",
                "sequential_matcher",
                "exhaustive_matcher",
                "vocab_tree_matcher",
                "matches_importer",
                "mapper",
                "bundle_adjuster",
            }
            and "-h" not in args
            and "--help" not in args
        ):
            print(
                f"[SplatCapture engine] COLMAP 4.2 CUDA, backend={configuration['backend']}, "
                f"SfM profile={env.get(SFM_PROFILE_VARIABLE, 'upstream-defaults')}, "
                f"BA profile={env.get(BA_PROFILE_VARIABLE, 'upstream-defaults')}, "
                f"physical GPU={gpu}, "
                f"CUDA local index=0; effective arguments={args!r}",
                file=sys.stderr,
                flush=True,
            )
        executable = configuration["binary"]
        if (
            args
            and args[0] in MATCHERS | {"matches_importer"}
            and not any(arg in {"-h", "--help", "--version"} for arg in args)
        ):
            args = matching_gpu_arguments(args)
            if matching_audit is not None:
                matching_audit["effective_arguments"] = args
                matching_audit["physical_gpu"] = gpu
                record_matching_policy(matching_audit)
                print(
                    f"[SplatCapture candidates] {matching_audit['selected_command']}, "
                    f"prepared images={matching_audit['prepared_images']}, "
                    f"reason={matching_audit['reason']}, "
                    f"loop detection={matching_audit['loop_detection']}",
                    file=sys.stderr,
                    flush=True,
                )
            print(
                f"[SplatCapture matching] single physical GPU={gpu}; "
                f"CUDA local index=0; effective arguments={args!r}",
                file=sys.stderr,
                flush=True,
            )
        if processing_audit is not None:
            processing_audit["effective_arguments"] = args.copy()
            processing_audit["physical_gpu"] = gpu
            record_processing_policy(processing_audit)
            print(
                f"[SplatCapture processing] {processing_audit['route']}; "
                f"prepared images={processing_audit['prepared_images']}; "
                "CUDA isolation and selected BA policy retained",
                file=sys.stderr,
                flush=True,
            )
        main_first_policy = main_first_plan(args, {**env, "GPU": str(gpu)}, matching_audit)
        if main_first_policy is not None:
            import json

            from ooosplat_large import PYCOLMAP
            os.execve(
                PYCOLMAP,
                [PYCOLMAP, str(Path(__file__).resolve().with_name("ooosplat_main_first.py")),
                 json.dumps(main_first_policy), executable],
                reader_environment({**env, "GPU": str(gpu)}),
            )
        from ooosplat_plain_sfm import plan as plain_plan,run as run_plain
        plain_policy=plain_plan(args,{**env,'GPU':str(gpu)})
        if plain_policy is not None:
            run_plain(plain_policy,executable,{**env,'GPU':str(gpu)})
            return
        large_policy = large_dataset_plan(args, env)
        if large_policy is not None:
            env["GPU"] = str(gpu)
            large_policy["physical_gpu"] = gpu
            print(
                "[SplatCapture register] Stage5 two-level SfM; "
                f"all {large_policy['prepared_images']} images retained, "
                f"main-map budget={large_policy['main_map_max_images']}",
                file=sys.stderr,
                flush=True,
            )
            import json

            os.execve(
                sys.executable,
                [
                    sys.executable,
                    str(Path(__file__).resolve().with_name("ooosplat_large.py")),
                    json.dumps(large_policy),
                    executable,
                ],
                env,
            )
        if (args[:1] == ["mapper"]
                and env.get("OOOSPLAT_LOCAL_BA_PROFILE") == "caspar-local-v1"
                and not any(arg in {"-h", "--help", "--version"} for arg in args)):
            # Small/image jobs do not enter the learned/two-level adapters.
            # Honour the same explicit local-GPU request on this mapper too.
            from ooosplat_060_ba import run as run_gpu_ba
            from ooosplat_matching import option_value
            os.environ.update(env)
            run_gpu_ba([executable, *args], Path(option_value(args, "--database_path")))
            return
        if args[:1] == ["feature_extractor"] and not probe and guarded_gpu(env):
            from ooosplat_extraction import extract
            extract([executable] + args, env)
            return
        from ooosplat_retrieval_runtime import select as select_retrieval
        selected_command, env, retrieval_audit = select_retrieval([executable] + args, env)
        if retrieval_audit is not None:
            print("[SplatCapture retrieval] verified thread-safe 4.2 runtime; "
                  "automatic outer CPU threads, candidate settings unchanged", file=sys.stderr, flush=True)
            os.execve(selected_command[0], selected_command, env)
            return
        os.execve(executable, [executable] + args, env)
    if engine != "brush_app":
        raise ValueError("unknown isolated engine")
    if "--help" in args or "--version" in args:
        brush, _ = selected_brush(env)
        os.execve(str(brush), [str(brush)] + args, env)
    name = "splatcapture-ooosplat-" + uuid.uuid4().hex[:20]
    names = [name, name + "-preflight"]
    child = None

    def stop(signum, _frame):
        for owned in names:
            subprocess.run(
                ["sudo", "-n", "docker", "stop", "--time", "3", owned],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        if child is not None and child.poll() is None:
            child.terminate()
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        from ooosplat_multicamera import prepare_brush_arguments
        args = prepare_brush_arguments(args, env)
        from ooosplat_brush_export import capture_process, configuration as export_configuration
        from ooosplat_brush_export import retry_final_export
        export = export_configuration(env)
        if export is None:
            command, names = brush_command(args, gpu, name)
            child = subprocess.Popen(command, env=env)
            raise SystemExit(child.wait())
        import json
        import time
        audit = []
        destination = Path(args[args.index("--export-path") + 1]).resolve(strict=True)

        def own(process):
            nonlocal child
            child = process

        for attempt in range(2):
            command, names = brush_command(args, gpu, name + f"-try{attempt + 1}")
            tick = time.monotonic()
            code, tail = capture_process(command, env, own)
            again = retry_final_export(code, tail, args, attempt)
            audit.append({"attempt": attempt + 1, "exit": code,
                          "seconds": time.monotonic() - tick,
                          "export_oom": retry_final_export(code, tail, args, 0),
                          "retry_scheduled": again,
                          "arguments_sha256": hashlib.sha256(json.dumps(args).encode()).hexdigest(),
                          "same_gpu": gpu, "quality_parameters_unchanged": True})
            (destination / "splatcapture-export-recovery.json").write_text(json.dumps(audit, indent=2))
            if not again:
                raise SystemExit(code)
            print("Final export allocation failed; retrying Brush once in a fresh GPU context "
                  "with identical parameters and retained SfM (no quality downgrade)",
                  file=sys.stderr, flush=True)
    finally:
        # Docker runs outside the worker cgroup; don't leave it alive on cancel.
        for owned in names:
            subprocess.run(
                ["sudo", "-n", "docker", "stop", "--time", "3", owned],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )


def main() -> None:
    # Keep an owning parent across os.execve in the existing adapter. Descendants
    # inherit the phase marker, not a second slot acquisition (no nested deadlock).
    heavy = {"feature_extractor", "sequential_matcher", "exhaustive_matcher",
             "vocab_tree_matcher", "matches_importer", "mapper", "point_triangulator",
             "image_registrator", "bundle_adjuster", "image_undistorter"}
    args = sys.argv[1:]
    if args[:1] == ["--runtime-resource-child"]:
        if os.environ.get("SPLAT_RUNTIME_RESOURCE_OWNED") != "sfm":
            raise ValueError("Resource child requires its owning admission parent")
        # Recapture's compatibility wrapper deliberately uses argv[0]='colmap',
        # not an executable path. Re-enter this real file, then restore dispatch.
        sys.argv = ["colmap", *args[1:]]
        run_engine()
        return
    if Path(sys.argv[0]).name == "colmap" and args and not any(
        a in {"-h", "--help", "--version"} for a in args
    ):
        from gpu_runtime import wait_for_gpu
        wait_for_gpu(os.environ)
    gated = (Path(sys.argv[0]).name == "colmap" and args and args[0] in heavy
             and not any(a in {"-h", "--help", "--version"} for a in args)
             and os.environ.get("SPLAT_RUNTIME_RESOURCE_ROOT")
             and os.environ.get("SPLAT_RUNTIME_RESOURCE_OWNED") != "sfm")
    # Validated extraction owns a separate slot per attempt, outside GPU waits.
    from gpu_runtime import enabled as guarded_gpu
    if args[:1] == ["feature_extractor"] and guarded_gpu(os.environ):
        gated = False
    # SP feature extraction/matching is GPU-dominant, not a whole-stage CPU
    # reservation. Its mapper/BA children acquire their own bounded CPU slot.
    from ooosplat_plain_sfm import continuation_image_count
    if gated and continuation_image_count(args, os.environ) is not None:
        gated = False
    if not gated:
        run_engine()
        return
    from runtime_resources import environment_slot
    with environment_slot(os.environ, "sfm", on_wait=lambda: print(
            "[SplatCapture resources] waiting for SfM CPU/IO admission", flush=True)):
        env = dict(os.environ, SPLAT_RUNTIME_RESOURCE_OWNED="sfm")
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                 "--runtime-resource-child", *args], env=env)
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    from ooosplat_lease import guarded_main
    guarded_main(main)
