from subprocess import CompletedProcess

import pytest

from gsplat_service.stage4_vulkan import verified_vulkan_environment


def test_pci_uuid_isolation_before_compute():
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        text = ("5, GPU-6a947791-ac08-eb8d-9ec2-7ec0762ad4c4, 00000000:21:00.0\n"
                if argv[0] == "nvidia-smi" else
                "deviceUUID = 6a947791-ac08-eb8d-9ec2-7ec0762ad4c4\n")
        return CompletedProcess(argv, 0, stdout=text)
    env = verified_vulkan_environment("5", run=run)
    assert env["DRI_PRIME"] == "pci-0000_21_00_0!"
    assert calls[1][1]["env"]["MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE"] == "1"


@pytest.mark.parametrize("device", ["8", "9", "0,1", "", "-1"])
def test_no_unleased_or_excluded_gpu(device):
    with pytest.raises(ValueError, match="leased"):
        verified_vulkan_environment(device, run=lambda *a, **k: pytest.fail("must not probe"))


@pytest.mark.parametrize("found", [
    "", "deviceUUID = aaaa\n", "deviceUUID = aaaa\ndeviceUUID = bbbb\n",
])
def test_wrong_or_multiple_vulkan_adapters_fail_closed(found):
    def run(argv, **kwargs):
        return CompletedProcess(argv, 0, stdout=(
            "4, GPU-bbbb, 00000000:1E:00.0\n" if argv[0] == "nvidia-smi" else found
        ))
    with pytest.raises(ValueError, match="isolation"):
        verified_vulkan_environment("4", run=run)
