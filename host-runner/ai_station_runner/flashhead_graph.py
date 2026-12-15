"""Capture one fixed Lite denoising step with precomputed rotary embeddings."""

import torch
from flash_head.src.modules.flash_head_model import rope_cos_sin
from flash_head.utils.utils import match_and_blend_colors_torch


class Flow:
    def __init__(self, p):
        self.p = p
        self.noise = torch.empty_like(p.ref_img_latent)
        self.time = torch.empty_like(p.timesteps[0])
        self.x = torch.zeros((1, 33, 5, 12, 768), device="cuda", dtype=torch.bfloat16)
        model = p.model
        freqs = model.freqs.to("cuda")
        dims = self.noise.shape[1:]
        angles = rope_cos_sin(freqs, dims)
        self.rope = angles + tuple(c.flatten(1).float() for c in angles)

        def constants(module, inputs):
            assert inputs[-2] == dims
            return (*inputs[:-1], self.rope)

        handles = [block.self_attn.register_forward_pre_hook(constants) for block in model.blocks]

        def predict():
            return model(
                x=self.noise.unsqueeze(0), timestep=self.time, context=self.x, y=p.ref_img_latent.unsqueeze(0)
            )[0]

        self.noise.zero_()
        self.time.copy_(p.timesteps[0])
        with torch.no_grad(), torch.cuda.stream(torch.cuda.Stream()):
            for _ in range(3):
                predict()
            torch.cuda.synchronize()
            self.graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(self.graph, stream=torch.cuda.current_stream()):
                self.out = predict()
            self.graph.replay()
            torch.cuda.synchronize()
        for handle in handles:
            handle.remove()

    @torch.no_grad()
    def __call__(self, p, emb, *, fast=False):
        self.x.copy_(emb)

        def noise():
            return torch.randn(self.noise.shape, dtype=self.noise.dtype, device="cuda", generator=p.generator)

        z = noise()
        motion = p.latent_motion_frames
        # The Lite SDK's two-step schedule is the even subsequence of
        # its four-step schedule, including the final zero. Both use the
        # same shift, CUDA graph, decoder, motion history and frame count.
        schedule = p.timesteps[::2] if fast else p.timesteps
        for t, u in zip(schedule, schedule[1:]):
            z[:, : motion.shape[1]] = motion
            self.noise.copy_(z)
            self.time.copy_(t)
            self.graph.replay()
            pred = z - self.out * (t / 1000).to(z.dtype)
            mix = (u / 1000).to(z.dtype)
            z = (1 - mix) * pred + mix * noise()
        z[:, : motion.shape[1]] = motion
        vid = p.vae.decode(z)
        vid = match_and_blend_colors_torch(vid, p.original_color_reference, 1.0)
        p.latent_motion_frames = p.vae.encode(vid[:, :, -9:])
        return ((vid[0].float() + 1) * 127.5).clamp(0, 255).permute(1, 2, 3, 0).contiguous()
