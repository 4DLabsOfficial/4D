#!/usr/bin/env python3
"""Run the existing SOG exporter on exactly the leased GPU, not host Vulkan."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path

from ooosplat_engine import IMAGE, LIBRARIES, engine_environment

NODE_ENV = Path("/data/3dgs/conda_envs/gsplat-service")
TOOL = Path("/data/3dgs/tools/splat-transform")


def artifact_mounts(args: list[str]) -> tuple[list[str], list[tuple[Path, bool]]]:
    """Resolve both paths; the API deliberately separates results/ and output/."""
    source, target = [Path(p).resolve() for p in args[-2:]]
    if not source.is_file() or not target.parent.is_dir() or source == target:
        raise ValueError("SOG requires an existing PLY and a distinct output directory/file")
    mounts = [(target.parent, False)]
    if source.parent != target.parent:
        mounts.insert(0, (source.parent, True))
    return [*args[:-2], str(source), str(target)], mounts


def main() -> None:
    gpu = int(os.environ.get("GPU", "4"))
    env = engine_environment(gpu)
    args = sys.argv[1:]
    if "--gpu" not in args or args[args.index("--gpu") + 1] != "0":
        raise ValueError("SOG export must select container-local GPU0")
    args, mounts = artifact_mounts(args)
    source = Path(args[-2])
    expected = subprocess.check_output(
        ["nvidia-smi", f"--id={gpu}", "--query-gpu=uuid", "--format=csv,noheader"],
        text=True,
    ).strip()
    name = "splatcapture-ooosplat-sog-" + uuid.uuid4().hex[:20]
    prefix = [
        "sudo", "-n", "docker", "run", "--rm", "--pull=never",
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
        "--gpus", f"device={expected}",
        "-e", "NVIDIA_DRIVER_CAPABILITIES=graphics,compute,utility",
        "-e", "VK_DRIVER_FILES=/etc/vulkan/icd.d/nvidia_icd.json",
        "-e", "XDG_CACHE_HOME=/tmp/.cache",
        "-e", "HOME=/tmp",
        "-e", f"LD_LIBRARY_PATH={NODE_ENV}/lib:/usr/local/nvidia/lib:/usr/local/nvidia/lib64",
        "--tmpfs", "/tmp:rw,size=512m,mode=1777",
        "--workdir", str(source.parent),
    ]
    for path in (NODE_ENV, TOOL.resolve()):
        prefix += ["--mount", f"type=bind,src={path},dst={path},readonly"]
    for path, readonly in mounts:
        prefix += ["--mount", f"type=bind,src={path},dst={path}" + (",readonly" if readonly else "")]
    bindings = [
        (Path("/usr/share/vulkan/icd.d/nvidia_icd.json"), "/etc/vulkan/icd.d/nvidia_icd.json"),
        (Path("/usr/share/glvnd/egl_vendor.d/10_nvidia.json"), "/usr/share/glvnd/egl_vendor.d/10_nvidia.json"),
    ]
    bindings += [
        ((Path("/usr/lib/x86_64-linux-gnu") / library).resolve(strict=True), f"/usr/lib/x86_64-linux-gnu/{library}")
        for library in LIBRARIES
    ]
    for host, container in bindings:
        prefix += ["--mount", f"type=bind,src={host},dst={container},readonly"]
    node = str(NODE_ENV / "bin/node")
    cli = str((TOOL / "node_modules/.bin/splat-transform").resolve(strict=True))
    command = prefix + ["--name", name, "--entrypoint", node, IMAGE, cli, *args]
    child = None

    def stop(signum, _frame):
        subprocess.run(
            ["sudo", "-n", "docker", "stop", "--time", "3", name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10, check=False,
        )
        if child is not None:
            child.wait(timeout=10)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"SOG export physical GPU={gpu}, only UUID={expected}, container GPU=0", flush=True)
    try:
        child = subprocess.Popen(command, env=env)
        raise SystemExit(child.wait())
    finally:
        subprocess.run(
            ["sudo", "-n", "docker", "stop", "--time", "3", name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10, check=False,
        )


if __name__ == "__main__":
    main()
