"""Bind WebGPU/Vulkan to the leased PCI device, not an ambiguous adapter name."""

from __future__ import annotations

import os
import re
import subprocess

from .stage4_policy import EXCLUDED_GPU_KEYS


def verified_vulkan_environment(device: str, *, run=subprocess.run) -> dict[str, str]:
    if device in EXCLUDED_GPU_KEYS or not re.fullmatch(r"[0-7]", device):
        raise ValueError("SOG requires exactly one leased physical GPU0-7")
    query = run([
        "nvidia-smi", "--query-gpu=index,uuid,pci.bus_id", "--format=csv,noheader,nounits",
    ], check=True, text=True, capture_output=True, timeout=15)
    rows = [tuple(part.strip() for part in line.split(",")) for line in query.stdout.splitlines()]
    matches = [row for row in rows if len(row) == 3 and row[0] == device]
    if len(matches) != 1:
        raise ValueError("leased SOG GPU not found")
    _, uuid, bus = matches[0]
    match = re.fullmatch(r"([0-9a-fA-F]+):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])", bus)
    if not match or uuid in EXCLUDED_GPU_KEYS:
        raise ValueError("invalid leased SOG PCI identity")
    domain, bus, slot, function = match.groups()
    prime = f"pci-{int(domain, 16):04x}_{bus.lower()}_{slot.lower()}_{function}!"
    environment = {
        "DRI_PRIME": prime, "MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE": "1",
        "VK_LOADER_LAYERS_ENABLE": "VK_LAYER_MESA_device_select",
        "VK_LOADER_LAYERS_DISABLE": "",
    }
    if os.environ.get("NODEVICE_SELECT"):
        raise ValueError("Vulkan device selection layer is disabled by the environment")
    # CUDA_VISIBLE_DEVICES does not constrain Vulkan. Verify one UUID before
    # requesting a WebGPU device or dispatching compression compute.
    probe = run(["vulkaninfo", "--summary"], env=os.environ | environment,
                check=True, text=True, capture_output=True, timeout=30)
    found = re.findall(r"deviceUUID\s*=\s*([a-fA-F0-9-]+)", probe.stdout)
    if [item.lower() for item in found] != [uuid.removeprefix("GPU-").lower()]:
        raise ValueError("Vulkan isolation failed: refusing unleased GPU compression")
    return environment
