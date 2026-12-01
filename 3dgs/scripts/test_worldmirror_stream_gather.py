"""Run via torchrun --standalone --nproc_per_node=2; CPU-only Gloo test."""
import torch
import torch.distributed as dist
from run_worldmirror_stream_gather import frame_range, gather_cpu_rows


def main():
    torch.set_num_threads(1)
    dist.init_process_group('gloo')
    rank, size = dist.get_rank(), dist.get_world_size()
    try:
        for n in (size, size*3+1, size*4):
            start, count = frame_range(n, size, rank)
            counts = [frame_range(n, size, r)[1] for r in range(size)]
            assert sum(counts) == n
            for dtype in (torch.float32, torch.bfloat16):
                for tail in ((), (3,), (1, 3)):
                    full = torch.arange(n, dtype=dtype).reshape(1, n, *([1]*len(tail))).expand(1, n, *tail).contiguous()
                    result = gather_cpu_rows(full[:, start:start+count], counts, dist.group.WORLD, block_bytes=12)
                    if rank == 0:
                        assert torch.equal(result, full), (n, dtype, tail)
                    else:
                        assert result is None
        if rank == 0:
            print('PASS: CPU gather ordering, uneven shards, bf16/fp32, scalar/vector/SH fields, bounded messages')
    finally:
        dist.destroy_process_group()


if __name__ == '__main__':
    main()
