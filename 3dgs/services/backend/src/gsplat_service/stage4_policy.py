"""Owner-directed resource authorization, independent of measured GPU idleness."""

# The owner authorized all eight physical cards on 2026-11-16. Availability
# still requires admission checks; authorization never permits stopping others.
EXCLUDED_GPU_KEYS: frozenset[str] = frozenset()
SIX_GPU_POOLS = {
    "gsplat": ("0", "1", "2", "3"),
    "worldmirror": ("4", "5"),
    "sfm": ("4", "5"),
    "render": ("4", "5", "0", "1", "2", "3"),
}

# Stage5 leases ONE card, not a fixed physical card. Keep the shared upstream
# pair available so an older SfM mapping lease on GPU4 cannot idle GPU5.
STAGE5_GPU_POOLS = SIX_GPU_POOLS.copy()
