import importlib.util
from pathlib import Path

PATH = Path(__file__).parents[1] / "experiments/ooosplat080/cameras.py"
spec = importlib.util.spec_from_file_location("cameras080", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_timestamp_scan_uses_bounded_parallel_decode_without_resampling():
    source = Path("/private/original video.mp4")
    command = module.timestamp_probe_command(source)
    assert command[command.index("-threads") + 1] == "8"
    assert "-show_frames" in command
    assert command[-1] == str(source)
    assert not {"-r", "-vf", "-ss", "-t", "fps"} & set(command)
