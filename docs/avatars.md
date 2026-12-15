# Local avatar video

## Retell a short video in Chat

Use automatic Chat with a local text model. Attach one PNG or JPEG portrait and
a voice recording with **Add images** and **Voice from Library**, or upload the
voice sample. Paste the public video URL with web access enabled, or use
**Add source video** for a local MP4, MOV or WebM. You can also select an MP4
from Library. Leave the optional spoken words empty.

> Make a talking avatar using this portrait and sample voice. Retell the
> attached video in different words, keeping its main points and tone.

Ask for another language or just the first few seconds in the same message.
The default uses the original spoken language and the whole source. Whisper
transcribes speech locally. The Chat model rewrites it with phrase-level cues.
Fish S2 Pro uses the selected voice, then the chosen engine animates the portrait. The
result covers the spoken content. It does not reproduce the original footage,
on-screen text or soundtrack. Check the wording and pronunciation before use.

Source media is limited to 96 MiB and five minutes of decoded speech. Public
YouTube videos and Shorts, including Messenger share links, are supported when
a compatible stream is available. Vimeo and TikTok depend on public stream
availability. Direct media links also work. For a login, platform restriction
or incompatible stream, attach your own copy. No browser cookies are used.

Install local transcription, Fish S2 Pro and a compatible avatar engine first.
Each synthesized take must fit the 60-second limit. Longer scripts use consecutive
takes and require the timeline renderer for one final MP4 of up to five minutes.
GPU rendering may take hours. The Chat task has a 24-hour limit.

## Whole-recording profiles

For a new full recording, Avatars prefers **Quality · Wan 20** when installed.
For a quick square video, choose **Express · FlashHead Lite** under **Rendering profile**.
Choose **Q4_K · Wan 20** for smaller weights or **Fast · Sonic 12** for a preview. You can also name a profile in a Chat request. Choosing an unavailable profile stops the request
with setup guidance. Existing projects keep their selected engine and recipe.

| Profile | Output | Hardware and time |
| --- | --- | --- |
| Quality · Wan 20 | 16 fps with natural motion and exposure correction | One compatible 12 GiB GPU, at least 24 GiB RAM, up to eight hours per recording |
| Q4_K · Wan 20 | Same 16 fps timeline with quantized weights | One compatible 12 GiB GPU, at least 24 GiB RAM, up to eight hours per recording |
| Fast · Sonic 12 | 25 fps using GPU interpolation | The Sonic environment, up to four hours per recording |
| Express · FlashHead Lite | 512 × 512 at 25 fps, four steps per window | One BF16 CUDA GPU with at least 8 GiB VRAM, up to one hour per recording |

For Express, upload a clear portrait of one person and a WAV recording of up to
60 seconds. Rectangular portraits are cropped to a square around the face.
**Type what to say** adds a separate speech synthesis step. Express animates
the face continuously from the audio. Choose Wan for scene and camera direction.

Express reuses the [FlashHead Lite installation](avatar-conversations.md#optional-flashhead-lite-renderer)
configured on the Linux Host Runner. It also needs the Live YuNet detector,
PyAV with libx264, FFmpeg and a private memory scope. A recorded voice needs
no running conversation, language model or speech synthesizer. In a local test
on one RTX 3060 (12 GiB), a 60-second recording took 134 seconds including
model checks, loading and MP4 verification. Queueing and synthesis add time.

For Wan, prepare the SVI Pro video engine in Models. Under **Set up Quality ·
Wan 20** in Avatars, review and download the S2V and audio encoder weights.
The installer uses the [Comfy-Org Wan 2.2 distribution](https://huggingface.co/Comfy-Org/Wan-2.2)
and links to the [Wan model terms](https://huggingface.co/Wan-AI/Wan2.2-S2V-14B#license-agreement).
An older engine may require preparation again after a dependency update.

For the optional Q4_K profile, open **Set up Q4_K · Wan 20** and review the
[Noxalis Q4_K weights](https://huggingface.co/noxalis/Wan2.2-S2V-14B-GGUF/tree/98afe3476b45a74fcba729fe6a726146409b09fb).
The download reuses the audio encoder when present. The main weights occupy
8.77 GiB on disk. Working buffers and intermediate frames also need memory.
Check lip movement and fine detail before choosing a profile for a long take.

Two independent Q4_K requests can use different GPUs when both have room
and the scheduler can reserve 11 GiB of host RAM per request plus its safety
margin. Auto assigns one GPU per film. A single film keeps its own timeline.
For a comparison, use the same picture, WAV and seed in both profiles.

Use a sharp photo with visible hands and a stable background. Wan fits a
64-pixel grid, carries the decoder state across sampling windows and estimates
exposure changes from stationary surfaces. It skips uncertain corrections.
Check mouth motion, fingers and background changes before publishing.
Use the [podcast workflow](podcasts.md) for a long audio-only retelling.

## Original Sonic profile

The configured Sonic integration animates the whole recording in one Run and
keeps the original portrait proportions, up to a 768-pixel side and 512×768
pixel-area budget. Avatars offers portrait + recording or voice reference + new
spoken text, real generation progress, Stop, explicit Resume and a final Library
film. Reviewed avatar agents use the same pipeline; existing saved Echo settings
are preserved. See the [whole-recording plan](plans/whole-recording-avatars.md).

It is **disabled by default**. Configure `AI_STATION_SONIC_PYTHON`,
`AI_STATION_SONIC_DIR`, `AI_STATION_SONIC_MODELS` and explicitly enable
`AI_STATION_SONIC_WHOLE_ENABLED` on the native Runner. Readiness verifies existing
offline files; it never downloads weights or starts inference. An initial hash
check reports checking. GPU discovery and owned user memory scopes are required.
Manual full-detail jobs permit four hours; reviewed agents keep their own limit.
Detailed rendering can take hours. The real complete 40.08-second application
recording passed full decode, canonical audio, hash and Library/browser checks at
native 512×768/25 fps. A separate two-second agent journey also passed. The
[quality follow-up](qa/whole-avatar-follow-up.md) records the owner's confirmation
of substantially improved quality and retains the original Echo failure (QA-020). This is
not an HD or perfect-identity claim. The controlled workstation preview now uses
this profile for new requests; existing Echo histories retain their settings.

During animation, the workspace estimates remaining animation time from saved
progress events after at least three measured windows. Model preparation is
excluded; saving and final verification follow that estimate. Refreshing the
browser retains the measurement. Queued, stopped, finishing or stale progress
has no countdown. This is a read-only projection, never authority to complete,
retry or extend a Run. The estimate uses observed speed rather than a fixed GPU
benchmark.

## Existing Echo engine

The current workspace defaults to **Full recording (up to 60 seconds)** through
[durable long-media jobs](long-media.md). Generated speech uses the same complete
recording plan; bounded motion windows share one canonical audio timeline. The
[latest full-minute qualification](plans/platform-acceptance-audit.md) uses
1500 frames at 25 fps, 384-square/eight steps and `portrait_anchor_v1`: 24 native
windows plus composition, all 23 joins sampled and full desktop playback/mobile
ending checked. The complete input recording is retained with zero observed
audio lag and 0.9991 correlation. Contrast/color and facial-detail drift remain
visible; this is not perfect-identity or exact lip-sync qualification.

The minute fixture is an explicit 60-second recording excerpt of fresh
62.44-second local narration, with no loops, stretching or silent padding.
It does not claim the uncut TTS text's ending inside that excerpt. A separate
36.52-second workflow verifies the complete shorter speech-to-avatar chain.
Evidence: `data/acceptance/avatar-full-minute-20261026/qualification-complete.json`.
The [earlier 30-second timing/playback record](long-avatar-qualification.md#executed-2026-10-15)
remains historical; it is not the current whole-narration quality proof.

Operator visual acceptance on 2026-10-28 reports progressive eye/facial
deformation (QA-020). That historical quality failure remains open despite its
successful timing/playback checks. The subsequent
[controlled engine comparison](plans/avatar-model-quality-evaluation.md) led to
the optional whole-recording Sonic integration described above; its complete
512×768 output received positive overall quality feedback from the owner.

The direct short-Run adapter and earlier verification below remain compatible;
their per-window frame limits are not the current workspace's duration limit.

Avatars and Video expose the same concrete capability: EchoMimic V3 portrait animation driven by an existing speech recording. This is not a text-to-video model. The default assistant can also dispatch it when a portrait and WAV are attached, or when the avatar action is selected.

`avatar.animate` creates an ordinary Task/Run through `echomimic` and the shared HostMediaExecutor. It reserves one discovered GPU, can evict idle AI Station-owned LLMs, streams logs, cancels only its owned process group, and preserves uncertain work for inspection. Outputs are MP4 video Artifacts with the portrait and audio as parents; Library, Avatars results and the assistant inspect that shared lineage in both directions. Inputs reuse the validated image and PCM WAV upload endpoints. The initial controls bound area to 256/384/512 squared, 17–81 frames at 25 fps, 4–30 steps and an explicit seed. The source aspect ratio and shorter audio duration are preserved by the installed pipeline.

Configure the native Runner with `AI_STATION_ECHOMIMIC_PYTHON`, `AI_STATION_ECHOMIMIC_DIR` (containing infer_flash.py and config/config.yaml), and `AI_STATION_ECHOMIMIC_MODELS` (the existing flash directory containing Wan2.1-Fun-V1.1-1.3B-InP, transformer and chinese-wav2vec2-base). No models are downloaded. Models and the existing installation are left unchanged.

The Runner launches its small `echomimic_entry.py` adapter using the configured external Python environment. It imports the installed inference entry point and substitutes a pipeline subclass whose device-placement method enables sequential CPU offload once. This implements the memory mode declared but unused by the inspected infer_flash.py, avoiding loading every component into VRAM together. No installed source is rewritten. All outputs, temporary mux files and caches use a new application-owned run directory. The adapter decodes the result and verifies an audio track before publishing the UUID-based MP4.

Real installation probe (2026-09-28): existing offline weights and CPU offload generated a 17-frame portrait video at 256-square area with four diffusion steps, using a locally generated Chatterbox WAV. Application/browser acceptance is recorded separately after verification.

Real application/browser acceptance: Run `176feb52-0057-464e-9af5-5d52b17430cd` completed through upload → queued worker → native EchoMimic → video Artifact → browser playback. The 0.68-second result decoded at 256×240 with audio; GPU locks were released and no browser JavaScript errors occurred. The Video workspace route also passed. Cancellation, symlink rejection, permissions, output reuse rejection and assistant child dispatch passed fake-executor integration tests.

The media workspace keeps portrait/audio previews and video output together. Existing inputs can be searched and selected from Library. Images, Audio and Library can stage a portrait (`?image=`) or WAV (`?audio=`) into Avatars without queueing a Run; the composer remounts on those sources, not when a generation Run is recorded in the URL. Each inline picker is one keyboard sequence (arrows, Home, End, Enter attaches) with unique Choose names. Quality and clip length are primary controls; steps, seed and GPU are under Advanced settings. Those Quality and Clip length radios reuse the shared list keyboard with unique Quality and Clip names; Space or Enter selects a row and does not queue an avatar Run. There is no inspectable quality or clip-length Run. The GPU target radios reuse the shared list keyboard with unique Target GPU names; Space or Enter selects a row and does not queue an avatar Run. There is no inspectable GPU-target Run. Generation, cancellation and playback remain in the workspace, with Run/log and Library links for deeper inspection. Desktop and narrow-screen layouts were checked in a real browser, including restored playback from a completed Run URL.

Portraits can now use a voice reference and typed Polish speech through a sequential Chatterbox → EchoMimic workflow, retaining both outputs and following the active stage after refresh. See [speaking avatars](speaking-avatars.md).
