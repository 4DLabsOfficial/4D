"""The server patches hardware detection, never the official training presets."""

from pathlib import Path


def test_linux_patch_keeps_vendor_checkout_and_quality_presets_separate():
    root = Path(__file__).resolve().parents[3]
    headless = root / "tools/ooosplat-headless"
    build = (headless / "build.rs").read_text()
    engine = (headless / "src/engines.rs").read_text()
    assert "engines/health.rs" in build
    assert "source.replacen(original, replacement, 1)" in build
    assert "linux-health.rs" in engine
    assert "--id={index}" in build and "index >= 6 || gpu != visible" in build
    assert " with cuda)" in build
    assert "presets/quality.rs" not in build
    assert "4_000_000" in build  # assertion, not a new training preset
    for kind in ("brush", "ffmpeg", "ffprobe"):
        assert f"src/engines/{kind}.rs" in engine
    assert "multicamera-colmap.rs" in engine
    assert 'root.join("engines/colmap.rs")' in build


def test_new_jobs_use_versioned_health_fixed_cli():
    root = Path(__file__).resolve().parents[3]
    source = (root / "scripts/ooosplat_pipeline.py").read_text()
    assert 'CLI = RUNTIME_060_ROOT / "splatstudio"' in source
    assert '"engine_health_profile": "linux-cuda-leased-gpu-v1"' in source
    # Do not turn this bug fix into arbitrary max-splats/max-resolution overrides.
    assert '"--max-splats"' not in source
    assert '"--max-resolution"' not in source
