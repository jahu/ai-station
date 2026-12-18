"""Decode a single dense layer of the fixed GGML Q4_K layout on its assigned GPU."""

import triton
import triton.language as tl


@triton.jit
def _unpack(data, halves, target, GROUP: tl.constexpr):
    # Each 144-byte superblock holds two half multipliers, twelve bytes
    # of six-bit factors and eight groups of 32 unsigned nibbles.
    idx = tl.program_id(0) * GROUP + tl.arange(0, GROUP)
    block = idx // 256
    group = (idx // 32) % 8
    byte = block * 144
    low = byte + 4 + group % 4
    a = tl.load(data + low).to(tl.int32)
    b = tl.load(data + low + 4).to(tl.int32)
    c = tl.load(data + low + 8).to(tl.int32)
    scale = tl.where(group < 4, a & 63, (c & 15) | ((a >> 6) << 4))
    minimum = tl.where(group < 4, b & 63, (c >> 4) | ((b >> 6) << 4))
    d = tl.load(halves + block * 72).to(tl.float32)
    m = tl.load(halves + block * 72 + 1).to(tl.float32)
    q = tl.load(data + byte + 16 + (group // 2) * 32 + idx % 32).to(tl.int32)
    value = (q >> ((group % 2) * 4)) & 15
    tl.store(target + idx, d * scale * value - m * minimum)


def expand(data, dtype):
    import torch

    if data.dtype != torch.uint8 or not data.is_contiguous() or data.shape[1] % 144:
        raise ValueError("Invalid Wan Q4_K linear layer")
    target = torch.empty((data.shape[0], data.shape[1] // 144 * 256), device=data.device, dtype=dtype)
    _unpack[(target.numel() // 256,)](data, data.view(torch.float16), target, GROUP=256)
    return target
