"""Read only the digest-pinned Wan S2V Q4_K object, without an external node pack."""

import hashlib
import io
import math
import struct

HEADER_SIZE = 107290
HEADER_SHA256 = "c1e48ca18a8bcd4af94e15197417dade05ddb84d16ae971880e51098764ae45d"
Q4_K, BF16 = 12, 30


def original_shape(key, shape):
    # The conversion flattens five-dimensional convolutions and drops
    # leading singleton axes. Recover the exact S2V training shapes.
    if key.endswith(".modulation") or key == "casual_audio_encoder.weights":
        return (1, *shape)
    if key == "casual_audio_encoder.encoder.padding_tokens":
        return (1, 1, 1, *shape)
    if len(shape) == 4 and shape[0] == 81920:
        return (5120, 16, *shape[1:])
    return shape


def directory(header, size):
    if len(header) != HEADER_SIZE or hashlib.sha256(header).hexdigest() != HEADER_SHA256:
        raise ValueError("Unexpected Wan Q4_K tensor directory")
    stream = io.BytesIO(header)

    def number(fmt="Q"):
        return struct.unpack("<" + fmt, stream.read(struct.calcsize("<" + fmt)))[0]

    if (stream.read(4), number("I"), number(), number()) != (b"GGUF", 3, 1260, 0):
        raise ValueError("Unsupported Wan Q4_K layout")
    start = (HEADER_SIZE + 31) & ~31
    previous = start
    for _ in range(1260):
        key = stream.read(number()).decode("ascii").removeprefix("model.diffusion_model.")
        shape = original_shape(key, tuple(number() for _ in range(number("I")))[::-1])
        kind, offset = number("I"), start + number()
        n = math.prod(shape)
        if kind not in {BF16, Q4_K} or (kind == Q4_K and n % 256):
            raise ValueError("Unrecognized Wan tensor encoding")
        length = n * 2 if kind == BF16 else n // 256 * 144
        if offset < previous or offset + length > size:
            raise ValueError("Incomplete Wan tensor data")
        yield key, shape, kind, offset, length
        previous = offset + length


def small_tensor(raw, shape):
    """Expand only small norms, modulation vectors and embeddings on CPU."""
    import torch

    if math.prod(shape) > 65536:
        raise ValueError("Oversized non-linear Wan tensor")
    data = raw.reshape(-1, 144)
    factors = data[:, :4].contiguous().view(torch.float16).float()
    a, b, c = data[:, 4:16].split(4, dim=1)
    scale = torch.cat((a & 63, (c & 15) | ((a >> 6) << 4)), dim=1)
    offset = torch.cat((b & 63, (c >> 4) | ((b >> 6) << 4)), dim=1)
    packed = data[:, 16:].reshape(-1, 4, 32)
    values = torch.stack((packed & 15, packed >> 4), dim=2).reshape(-1, 8, 32)
    d = factors[:, :1] * scale
    m = factors[:, 1:] * offset
    return (d.unsqueeze(2) * values - m.unsqueeze(2)).reshape(shape).bfloat16()


def state_dict(path):
    import torch

    with path.open("rb") as source:
        header = source.read(HEADER_SIZE)
    size = path.stat().st_size
    raw = torch.from_file(str(path), shared=False, size=size, dtype=torch.uint8)
    result = {}
    for key, shape, kind, offset, length in directory(header, size):
        data = raw[offset : offset + length]
        if kind == BF16:
            tensor = data.view(torch.bfloat16).reshape(shape)
        elif len(shape) == 2 and key.endswith(".weight") and key != "trainable_cond_mask.weight":
            tensor = data.reshape(shape[0], -1)
        else:
            tensor = small_tensor(data, shape)
        result[key] = tensor
    return result


def load_model(path):
    import comfy.ops
    import comfy.sd
    import torch

    from ai_station_runner.wan_q4_kernel import expand

    class Operations(comfy.ops.manual_cast):
        class Linear(comfy.ops.manual_cast.Linear):
            def _load_from_state_dict(self, state_dict, prefix, *args, **kwargs):
                w = state_dict[prefix + "weight"]
                if w.dtype == torch.uint8:
                    if self.in_features % 256 or w.shape != (
                        self.out_features,
                        self.in_features // 256 * 144,
                    ):
                        raise ValueError("Unexpected Wan linear dimensions")
                    # Adopt the private mapping. Do not copy all packed layers into RAM.
                    self.weight = torch.nn.Parameter(w, requires_grad=False)
                    if self.bias is not None:
                        self.bias = torch.nn.Parameter(state_dict[prefix + "bias"], requires_grad=False)
                    return
                super()._load_from_state_dict(state_dict, prefix, *args, **kwargs)

            def forward(self, input):
                if self.weight.dtype != torch.uint8:
                    return super().forward(input)
                packed = self.weight.to(device=input.device, non_blocking=True)
                bias = self.bias.to(input) if self.bias is not None else None
                return torch.nn.functional.linear(input, expand(packed, input.dtype), bias)

    weights = state_dict(path)
    expected = sum(w.dtype == torch.uint8 for w in weights.values())
    model = comfy.sd.load_diffusion_model_state_dict(
        weights,
        model_options={"custom_operations": Operations, "dtype": torch.bfloat16},
        disable_dynamic=True,
    )
    if (
        model is None
        or sum(
            isinstance(m, Operations.Linear) and m.weight.dtype == torch.uint8 for m in model.model.modules()
        )
        != expected
    ):
        raise ValueError("Wan Q4_K failed to bind all packed layers")
    return model
