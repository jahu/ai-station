"""One fixed CUDA graph per recurrent step, private to this model instance."""


def capture_steps(model):
    import torch

    def capture(method, *, recurrent=False):
        graph = None
        calls = 0

        def step(*args, **kwargs):
            nonlocal graph, calls
            tensors = [v for v in (*args, *kwargs.values()) if torch.is_tensor(v)]
            shape = tuple(
                (tuple(v.shape), v.dtype, v.device) if torch.is_tensor(v) else v
                for v in (*args, *kwargs.values())
            )
            if recurrent and args[0].shape[1] != 1:
                return method(*args, **kwargs)
            calls += 1
            if calls < 4:
                return method(*args, **kwargs)
            if graph is None:
                saved = [v.clone() for v in tensors]
                static = iter(saved)

                def freeze(value):
                    return next(static) if torch.is_tensor(value) else value

                inputs = [freeze(v) for v in args]
                options = {k: freeze(v) for k, v in kwargs.items()}
                stream = torch.cuda.current_stream()
                g = torch.cuda.CUDAGraph()
                with torch.cuda.graph(g, stream=stream):
                    result = method(*inputs, **options)
                graph = (g, shape, saved, result)
            g, expected, saved, result = graph
            if shape != expected:
                return method(*args, **kwargs)
            for dst, src in zip(saved, tensors, strict=True):
                dst.copy_(src)
            g.replay()
            return result.clone()

        return step

    model.base_lm.forward_step = capture(model.base_lm.forward_step)
    model.residual_lm.forward_step = capture(model.residual_lm.forward_step)
    model.feat_encoder.forward = capture(model.feat_encoder.forward, recurrent=True)
    model.feat_decoder.forward = capture(model.feat_decoder.forward)
