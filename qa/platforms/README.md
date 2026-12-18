# Single NVIDIA GPU check

This opt-in experiment tests the CUDA runtime used by Localune. It does not open a station account or exercise Chat. Run it while the station is idle, on the same machine and Windows account used to finish Localune setup. Keep the computer powered on until completion.

On Windows, extract the complete ZIP into a writable folder and run **qa → platforms → Check-GPU.cmd** as a normal user. The launcher checks the saved WSL2 registration and uses only the existing Localune guest as user station. No additional Windows Python, Docker Desktop, administrator privileges or driver changes are needed. Running the PowerShell file without the RunInference switch only checks the launcher environment.

On Ubuntu, run `python3 -IBS qa/platforms/cuda.py --run-linux-cuda` with local Docker access. To run only the offline unit tests, use `python3 -IBS qa/platforms/test_cuda.py`.

The test requires 2 GiB free on one NVIDIA GPU. It downloads the pinned [Qwen3 0.6B Q8 model](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF) (639 MB) and the Localune CUDA runtime image if missing. The latter remains available for reuse. After checksum verification a disposable container receives one selected GPU, the read-only model and a private socket directory. It has no network access. The test removes the container and temporary files on normal completion and handled failure.

On Windows the report is saved beside the script as Localune-GPU-*.json. It contains the stage and result without usernames, tokens, prompts or GPU identifiers. A pass requires one CUDA device in the model process, all 29 layers offloaded, GPU model buffers, a complete reply containing 42 and cleanup. This does not certify physical PCI isolation or a second model.

| Failure stage | Check |
| --- | --- |
| installation, registration, guest | Complete Windows setup and wait for any active installer to finish. Use the same Windows account. |
| platform, gpu | Check WSL2 and NVIDIA GPU visibility, supported Windows driver and free VRAM. |
| runtime, model | Check Docker inside the station, free disk space and network access to GHCR and Hugging Face. |
| create, start, health | Check the NVIDIA container runtime and selected-device support. Keep the single GPU restriction. |
| inference, proof, cleanup | Keep the local report for diagnosis. Avoid rerunning after cleanup failure until the owned container has been checked. |

## Apple Silicon hardware

Use a fresh disposable Mac with a real Metal GPU, an unprivileged account, Xcode Command Line Tools, native Python 3.12 and no active station. From a reviewed checkout run `bash qa/platforms/check-metal.sh --run-native-inference`. A virtual GPU may fail the capability check before any downloads. The script creates an isolated directory and fetches hash-pinned dependencies, the SDK and the Qwen3 fixture. It never uses your normal model store.

A pass requires two replies across owner exit, confirmed stop and socket cleanup, a full layer count and substantial Metal model allocations. Check the command exit status and the **last** line of report.jsonl. A nested native CPU-compatible proof alone cannot establish GPU offload. This experiment forces allocations for measurement and does not qualify the public installer or benchmark its normal memory mapping.

Keep only the bounded report.jsonl. Never upload the private workspace. Check the saved stop and socket facts before cleanup. On failure inspect local processes before removing any files. On a rented machine, export the report and terminate the disposable host as soon as the lease allows. A disconnected terminal does not terminate a lease.
