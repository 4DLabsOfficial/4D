#!/usr/bin/env python3
"""Run the official WorldMirror CLI with a long first-pass NCCL timeout.

The upstream interactive loop extends its process-group timeout only after the
first inference.  ``--no_interactive`` returns before that code runs, so a long
54-frame first pass can hit PyTorch's default ten-minute timeout while another
rank is still computing.  Initializing the same NCCL process group here leaves
the upstream model and inference path untouched while making that first pass
usable as a backend job.
"""

from __future__ import annotations

import os
from datetime import timedelta


def main() -> None:
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    if world_size > 1:
        import torch.distributed as dist

        timeout_minutes = int(os.environ.get("WORLDMIRROR_NCCL_TIMEOUT_MINUTES", "120"))
        if timeout_minutes < 10:
            raise SystemExit("WORLDMIRROR_NCCL_TIMEOUT_MINUTES must be at least 10")
        process_group_timeout = timedelta(minutes=timeout_minutes)
        if not dist.is_initialized():
            dist.init_process_group(
                backend="nccl",
                timeout=process_group_timeout,
            )

        # The official pipeline creates a sequence-parallel subgroup after the
        # default group. PyTorch otherwise gives that subgroup the original
        # ten-minute timeout, which is shorter than a 54-frame FSDP AllGather.
        original_new_group = dist.new_group

        def new_group_with_timeout(*args, **kwargs):
            kwargs.setdefault("timeout", process_group_timeout)
            return original_new_group(*args, **kwargs)

        dist.new_group = new_group_with_timeout

    from hyworld2.worldrecon.pipeline import main as upstream_main

    upstream_main()


if __name__ == "__main__":
    main()
