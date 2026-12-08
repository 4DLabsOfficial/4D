#!/usr/bin/env python3
"""Experimental inference-only adapter for HY WorldMirror df9988ef.

Keep GS features frame-sharded; apply the original Gaussian conversion locally
in small frame batches; gather the six export fields to rank-0 CPU in bounded
messages. Small dense predictions retain official all-gather behavior. Never
patches the installed HY repository or production entry point.
"""
import os
import sys
from datetime import timedelta

import torch
import torch.distributed as dist


def frame_range(total, size, rank):
    base, remainder = divmod(total, size)
    count = base + (rank < remainder)
    return rank * base + min(rank, remainder), count


def gather_cpu_rows(local, row_counts, group, block_bytes=16 * 1024 * 1024):
    """Gather [1, local_rows, ...] CPU tensors in global rank/frame order.

    Only rank 0 allocates a full result; no gather-list + concatenation copy.
    All ranks must call with the same keys/order and trailing shape/dtype.
    """
    rank = dist.get_rank()
    assert local.device.type == 'cpu' and local.shape[0] == 1
    assert local.shape[1] == row_counts[rank]
    local = local.contiguous()
    trailing = local.shape[2:]
    result = torch.empty((1, sum(row_counts), *trailing), dtype=local.dtype) if rank == 0 else None
    block = max(1, block_bytes // local.element_size())
    offset = 0
    for source, count in enumerate(row_counts):
        if rank == 0:
            target = result[:, offset:offset+count].view(-1)
            if source == 0:
                target.copy_(local.view(-1))
            else:
                for start in range(0, target.numel(), block):
                    dist.recv(target[start:start+block], src=source, group=group)
        elif rank == source:
            flat = local.view(-1)
            for start in range(0, flat.numel(), block):
                dist.send(flat[start:start+block], dst=0, group=group)
        offset += count
    return result


def install(cpu_group, frames_per_chunk=2):
    from hyworld2.worldrecon.hyworldmirror.models.models.worldmirror import WorldMirror
    from hyworld2.worldrecon.hyworldmirror.models.models.rasterization import GaussianSplatRenderer

    original_gather = WorldMirror._frame_allgather_variable
    original_render = GaussianSplatRenderer.render
    state = {'feature_shard': None}

    def frame_gather(self, chunk, my_count, total_S, sp_size, sp_group, dim=1):
        # The only [B,S,C,H,W] frame gather with C=gs_dim/2 is gs_feat.
        if chunk.ndim == 5 and dim == 1 and chunk.shape[2] == self.gs_dim // 2:
            if state['feature_shard'] is not None:
                raise RuntimeError('Unconsumed GS shard; unsupported upstream control flow')
            state['feature_shard'] = (my_count, total_S, sp_size)
            print(f'[StreamGather] rank={dist.get_rank()} local GS features={tuple(chunk.shape)}; no feature all-gather', flush=True)
            return chunk
        return original_gather(self, chunk, my_count, total_S, sp_size, sp_group, dim)

    def render(self, gs_feats, images, predictions, views, context_predictions, is_inference=True):
        shard = state['feature_shard']
        if shard is None:
            return original_render(self, gs_feats, images, predictions, views, context_predictions, is_inference)
        state['feature_shard'] = None
        count, total, size = shard
        rank = dist.get_rank()
        start, expected = frame_range(total, size, rank)
        if self.training or not is_inference or context_predictions or images.shape[0] != 1:
            raise RuntimeError('Streaming adapter supports only B=1 direct inference with no context override')
        assert count == expected and gs_feats.shape[1] == count
        assert images.shape[1] == total and count > 0
        height, width = images.shape[-2:]
        fields = ('means', 'quats', 'scales', 'opacities', 'sh', 'weights')
        local = {}
        head_dtype = next(self.gs_head.parameters()).dtype
        for lo in range(0, count, frames_per_chunk):
            hi = min(count, lo + frames_per_chunk)
            a, b = start + lo, start + hi
            features = gs_feats[:, lo:hi].reshape(-1, *gs_feats.shape[2:]).to(head_dtype)
            raw = self.gs_head(features)
            pred = {key: predictions[key][:, a:b] for key in ('gs_depth', 'camera_poses', 'camera_intrs')}
            splats = self.prepare_splats(
                views, pred, images[:, a:b], raw, hi-lo,
                position_from='gsdepth+predcamera',
            )
            for key in fields:
                value = splats[key].detach().cpu()
                if key not in local:
                    local[key] = torch.empty((1, count*height*width, *value.shape[2:]), dtype=value.dtype)
                local[key][:, lo*height*width:hi*height*width].copy_(value)
            del splats, raw, features, pred, value
        rows = [frame_range(total, size, r)[1]*height*width for r in range(size)]
        gathered = {}
        for key in fields:
            value = gather_cpu_rows(local.pop(key), rows, cpu_group)
            if rank == 0:
                gathered[key] = value
        if rank == 0:
            predictions['splats'] = gathered
        print(f'[StreamGather] rank={rank} converted {count} frames; compact splats gathered on CPU rank0', flush=True)
        return predictions

    WorldMirror._frame_allgather_variable = frame_gather
    GaussianSplatRenderer.render = render


def main():
    if int(os.environ.get('WORLD_SIZE', '1')) < 2:
        raise SystemExit('Use torchrun with at least two GPUs')
    if '--save_rendered' in sys.argv:
        raise SystemExit('This export adapter uses CPU splats; GPU preview rendering is not supported')
    torch.cuda.set_device(int(os.environ['LOCAL_RANK']))
    dist.init_process_group('nccl', timeout=timedelta(minutes=5))
    cpu_group = dist.new_group(backend='gloo', timeout=timedelta(minutes=5))
    install(cpu_group)
    from hyworld2.worldrecon.pipeline import main as upstream_main
    try:
        upstream_main()
    finally:
        # The official CLI also destroys its process group in its own finally.
        if dist.is_initialized():
            dist.destroy_process_group()


if __name__ == '__main__':
    main()
