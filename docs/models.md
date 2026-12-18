# Model files, definitions and installation

## Manage models in the app

**Models** is the entry point for both existing models and new downloads.
The large **Add model** button and **Find & download models** card open the same
browse screen. Choose **Help me choose** for hardware-aware recommendations or
**I have a model in mind** to search/paste a public Hugging Face link. The visible
steps are choose → review fit → install. Search and recommendation actions inspect
metadata only; licenses and workload consent still precede an actual download.

**Set up your first model / Quick setup** offers supported installation profiles.
Choose Conversation, Images, Video, Voice, Music, Avatars, Memory or Sound effects.
Only the chosen category is displayed. Existing capability deep links (including
Fish voice) and browser Back/Forward continue to work. Category changes never
start a download or cancel an existing installation. Return to that category to
inspect its saved preparation progress.

The shared navigation keeps **Installed models**, **Browse & download** and
**Quick setup** accessible on model details and setup/review screens. Under
**On this station**, **Model files** shows observed local files; **Saved models**
shows saved configurations, whose presence alone does not prove runtime readiness.
**Scan local folders** scans configured roots without moving/downloading files.
Format/runtime details are expandable. Administrator permission still controls
shared discovery, scans and installation.

UX verification: on desktop and a narrow phone, enter via Add model or either
large card; search/paste a source and review without an unintended download;
switch setup categories and use browser Back; return to installed models and scan
only after explicitly choosing that action. Non-administrators retain their
existing restricted view. Normal tests use fixtures and never download weights.

## Install a hardware preset

On a Linux NVIDIA workstation, open **Models → Quick setup → Review hardware presets**
as an administrator. Choose a detected profile, expand the components to review
the licenses, accept the applicable terms and select **Install recommended set**.
A single submission queues the compatible components. Each has a separate Run
and stays in the queue when you close the browser. Check the last installation
here or open individual Runs to inspect or cancel work.

The recommended profile shows the capacity of each GPU and the system RAM.
You can choose smaller sets. Supported cards start at 8 GiB VRAM, and RAM
tiers range from 16 to 256 GiB. Examples include a single 12 GiB card, two
12 GiB cards, a 16 + 12 GiB pair and four 24 GiB cards. The picker offers
only combinations supported by the detected hardware.

The language model estimate includes weights, context cache and GPU headroom.
For example, 2 × 12 GiB with 32 GiB RAM can fit Qwen 27B Q4 across both GPUs.
The same set includes a smaller language model for Talk. Run these separately.
With mixed cards the equal layer split can be limited by the smaller card.
A task requiring one 24 GiB GPU still needs that much on a single device.
The preset controls which files to install. The loader checks placement and
available resources again when you start a model.

Available disk space, driver, runtime and model checks still apply.
The plan lists exclusions and keeps configured memory
services. [Live conversations](avatar-conversations.md) require additional
administrator-installed voice, transcription and rendering environments.
Model installation leaves existing chats and avatar choices unchanged.

## Discover public model sources

Release 0.2 adds **Models → Add model / Browse & download**
(`/models/discover`). Search public Hugging Face repositories or paste a
repository/file link. An administrator explicitly starts a private metadata-only
Task/Run; saved review URLs restore results without another source request.
The worker resolves a commit and available SHA256/size identities, records source
and license links, and compares exact objects with reviewed installation profiles.
Stop, account revocation, worker-claim replacement and deadlines fence publication.
No weight download, runtime preparation or inference is performed by inspection.

Choose a variant to inspect its file budget, supported profile and estimated
context/GPU group. A supported repository's publisher configuration is resolved
once and frozen for all its file variants. Hardware advice compares their fitted
32K context, required GPU count and an explicit balanced-quantization preference.
A useful known-precision GPU profile ranks before a low-bit alternative; unknown
requirements, missing telemetry or insufficient disk never earn a recommendation.
This comparison is within one model, not a speed or quality ranking across models.
**Context options** can request 128K for the installation plan; the model's trained
limit and actual fitted context remain visible. An old accepted plan retains its
original context target. GPU pairs are considered only through the existing
llama.cpp sharding admission, and short-cache fit is not called a full-context fit.
Matching platform profiles come first; Mac-only profiles are
not offered on Linux. Current GPU occupation is separate from capacity. Unknown
architectures and companion sets retain **unknown** memory requirements; a GGUF
extension or a file fitting on disk does not qualify it for Chat or Images.
Reviewed profile matches link to the existing guided setup. **Review installation**
also resolves a new single-file GGUF outside that catalog. Supported llama.cpp
planning families are Llama/Mistral, Qwen2, Qwen3 and Qwen3.5. The publisher must
declare a compatible causal-model configuration; embedding models, vision
projectors, ambiguous base models and incomplete shards are not installed as Chat.
The configuration's repository/commit/hash, weight SHA256/size, source and license
are frozen before the administrator accepts a download. GPU fit and storage are
checked again by the existing downloader. The native Runner must agree with the
actual GGUF's architecture, context and cache geometry before registry publication.
No downloaded Python, custom-code flag or arbitrary runtime is admitted.

New downloads use the existing model preparation history and Stop/Resume. Their
verified files/definitions appear in the shared Chat catalog; **Open Chat with
this model** creates a conversation without changing personal defaults. Other
accounts cannot inspect the source/plan/download history. Media recipe slots,
general discovery ranking and multimodal binding remain required steps of
[the complete next-release plan](plans/open-model-discovery.md).

Verification uses bounded fake public metadata, real private-account API/worker
tests and temporary storage. Live HF metadata/search and read-only workstation
telemetry were checked without weights or inference. Compiled desktop/mobile UI
checks use those public metadata results with fixture HTTP/hardware; they are not
a production model installation or inference qualification. The variant-advice
increment additionally checked all nine public Qwen2.5 0.5B GGUF files against
read-only actual GPU/RAM/disk observations. It selected Q6_K for a 32K target;
compiled desktop/mobile checks covered the recommendation, explicit 128K plan,
license consent and saved preparation restoration with fixture HTTP. No additional
weights or inference were needed to verify this assessment change.

A separate explicit real qualification built the Docker control plane and used
an independent native Runner/data root. It downloaded a fresh 491,400,032-byte
Qwen2.5 0.5B Q4_K_M from the publisher, resolved a new plan outside curated IDs,
verified/adopted it through the native GGUF contract, exposed it in Chat and
obtained `model import works.` from an actual GPU conversation. The route took
32 seconds on this workstation with the runtime image already installed; this
is not a general performance promise or a recommendation for complex agents.
Only its newly owned runtime was stopped; production data was untouched. Browser
installation/consent/progress/refresh checks replay the exact saved projections
without repeating the download or inference. Private evidence:
`data/acceptance/model-discovery-20261104/`.

## Discovered memory encoder bundles (candidate under qualification)

The E5 Small F32 ONNX slot uses the existing bounded CPU memory service. A source
plan freezes its publisher configuration, whole encoder object and the fixed
17-MB E5 tokenizer. CPU/RAM and complete disk estimates precede transfer; no GPU
or implicit endpoint substitution is involved. The source configuration and size
envelope are estimates, not proof of ONNX precision: after download an owned
offline child checks all 197 embedded tensor descriptors and 1,244 nodes against
the qualified export graph. External tensor data, custom domains/functions and
nested execution graphs are rejected before ONNX Runtime loads the model.

Admission rehashes the immutable bundle and checks a nonzero normalized
384-dimensional probe, using two CPU threads and a 2-GiB address-space limit.
The worker respects both physical memory reservations and its container cgroup.
The verified shared definition appears in Memory; preparation history remains
private. Installation preserves the current encoder/endpoint. **Use for memory**
is an explicit administrator action that queues ordinary health/index Runs.
Each account indexes its own memories; another account sees model readiness,
not the administrator's private activity. File/bundle/encoding and settings
revision checks prevent old vectors being used for a changed model. FTS remains
available during setup/failure.

The model detail supports name changes and an owned CPU re-check without another
weight download. It exposes no LLM context/cache/GPU load controls. Selected CPU
jobs retain absolute deadlines, parent-death handling, owned process-group Stop
and worker-claim fences; a replaced worker cannot publish another owner's result.
The graph contract allows new tensor values, not arbitrary export architectures
or tokenizers. Other E5 sizes, quantizations and graph versions need their own
profile rather than a guessed compatible label.

Normal fake/tiny-graph tests cover the workflow, account privacy, changed hardware,
graph/custom/external-data rejection, settings revisions, Stop and owned selected
process cancellation. An explicitly opted-in isolated Docker/native check used
the reference F32 export downloaded for this feature (470,268,533 bytes), its
fixed tokenizer and ordinary source/plan/install/selection APIs. It completed
actual CPU health, indexed three neutral facts and returned the intended fact for
a Polish paraphrase query. All three vectors were normalized; no GPU was used.
This used existing reference weights in a newly supported import/precision path,
not a newly trained model. Initial complete qualification took 15.73 seconds with
verified files cached; this is not a download-time or general speed benchmark.
Private evidence is under `data/acceptance/model-discovery-20261104/`.

The reviewed CPU image also passed an actual no-download graph re-check, health
probe and Polish search over the retained vectors. All owned children exited and
RAM reservations were released. Focused Python regression passed 154 cases;
46 UI tests, lint/type/build, and compiled desktop/mobile/keyboard checks passed.
Browser fixtures replay actual API projections and a controlled prior endpoint;
they are separate from the actual Docker CPU test. This development candidate is
not in published 0.1.2 packages.

The parser follows the [ONNX format](https://github.com/onnx/onnx/blob/main/onnx/onnx.proto)
and deliberately excludes [external tensor data](https://onnx.ai/onnx/repo-docs/ExternalData.html).

## Comparing search results against this station

**Compare top 3 for my hardware** starts one ordinary private inspection Run from
a completed search. It reads bounded public metadata/configurations for at most
three repositories, assesses their variants against one native hardware/storage
observation and ranks supported workload/context fit ahead of popularity. Existing
registered owned objects are reuse hints, checked again during installation.
Gated access, unavailable sources, unsupported runtimes, unknown resources,
insufficient storage and a shorter fitted context stay distinct; none earns the
estimated-fit badge. Busy GPU memory is separate from physical capacity.

Each source keeps its immutable revision, configuration and hashed observation.
Review variants opens that saved observation; the existing installation planner
can reuse its hash within the unchanged private comparison. Both the comparison
envelope and chosen source must pass integrity checks. No weights are transferred,
runtime started or personal defaults changed. Model quality and speed are not
inferred from popularity or memory fit.

Normal fake API/worker tests cover ranking, partial access failure, unknown
hardware/storage, Stop, account privacy and nested-source tampering. A real public
metadata check compared three Qwen2.5 0.5B GGUF repositories on the workstation,
selected fitted Q6_K variants at 32K and built a plan from the same frozen source;
it downloaded no weights and ran no inference. This used an isolated API test
client/worker plus a private native Runner, not a deployed consumer installation.
Compiled desktop/mobile/keyboard browser checks replay those actual projections,
including review/back navigation and refresh without duplicate mutations. Evidence
is private under `data/acceptance/model-discovery-20261104/`.

This bounded explicit comparison is an increment toward general cross-capability
discovery, not a universal catalog or an exhaustive evaluation of model quality.

## Native media checkpoint admission

The existing typed model verifier has an optional `checkpoint_profile` for a
fixed Qwen Image 2.1 diffusion slot. It admits only verified app-owned objects,
checks all tensor names/dimensions against a fingerprint of the exact qualified
reference, and validates allowed GGML storage layouts, alignment, extents and
non-overlap. Language-model context inspection shares the same bounded reader
and keeps its existing metadata-only contract.

A filename or `general.architecture` tag is insufficient: the existing Qwen2.1
reference has no architecture metadata, while the existing Lustify GGUF declares
`qwen_image` but has a different graph. The read-only real-file check confirmed
the Qwen reference's recipe SHA256/size and 297-tensor signature, and refused the
430-tensor Lustify graph for that slot. No weights were downloaded, altered or
loaded; normal tests use tiny synthetic GGUFs. The inspection result explicitly
does **not** qualify inference. New image installation uses this coordinate before
registry publication. Compatible
Qwen Image 2.1 GGUF sources resolve their publisher transformer configuration,
reviewed engine image and complete companion recipe. The existing resumable
model downloader installs the checkpoint; a required image-engine preparation
Run is a prerequisite in the same private Task. Stop covers both stages; Resume
refuses uncertain earlier engine cleanup. Existing verified objects are reused.
The initial engine recipe includes its starter checkpoint, fixed encoders, VAE
and upscaler; the review shows those files/licenses and the additional disk
reserve after verified cache reuse, including unpacked engine space. No personal
default is changed.

After native verification, the image definition is shared while source, planning,
installation and preparation history remain private. **Open Images with this
model** preselects it; ordinary assistant/agent image choices use the same registry.
Generate, Edit and Recompose freeze the owned checkpoint and fixed engine binding.
Their existing managed executor substitutes only the diffusion mount, with no
publisher code, alternate container or custom command. The native dispatcher
rechecks the graph, immutable source and each GPU component budget before start.
The reviewed profile uses two GPUs, a maximum 1024 pixels per side and the fixed
CUDA component placement. Larger checkpoint residency increases the primary-GPU
budget; it is never spread across cards by adding their VRAM. RAM is reserved and
the owned container's equal RAM/swap limits remain explicit. Existing configured
image pipelines and their definitions keep their previous behavior.

The normal API/worker tests use synthetic weights, the real native descriptor
parser and fake inference. They cover installation, engine dependencies, Stop,
Resume, uncertain cleanup, re-check, shared model/private history, Generate, Edit
and multi-reference Recompose. A separate explicit real qualification used an
isolated Docker control plane, native Runner and data root on this workstation.
It installed a new `qwen-image-2.1-Q4_0.gguf` object, exercised the normal engine
prerequisite and obtained actual 512×512 Generate, Edit and two-reference
Recompose results on the two NVIDIA GPUs. The native journals confirmed the
selected checkpoint, fixed CUDA component placement and equal RAM/swap limits,
without a CPU-offload flag. All test jobs finished and the test Runner stopped.
The engine image and three temporary verified companion copies were available
before preparation; the exact VAE, upscaler and new checkpoint used ordinary
verified downloads. This is not a fresh all-files download benchmark or Windows
GPU qualification. A final source/plan-only check reused that same installation
and confirmed zero additional engine/companion bytes, without another download
or inference. Browser desktop/mobile checks replay saved source/plan/state
projections, with no additional inference. Private evidence remains under
`data/acceptance/model-discovery-20261104/`.

The first qualification attempt completed installation but its harness supplied
a seed field rejected by the existing Qwen API. No generation had been queued.
After confirmed native cleanup, the request was corrected to match the workspace
and reused the same verified objects; all three GPU operations then succeeded.


### Native video checkpoint inspection (next release)

The fixed Wan 2.2 5B diffusion slot now has a bounded SafeTensors descriptor
inspection using the existing typed model-verification operation. It checks the
complete 825-tensor name/shape signature, F16 storage, exact byte extents, full
payload coverage and the fixed engine/companion recipe identity. Duplicate JSON
keys, unsupported storage, overlapping/holey/truncated buffers and unindexed
trailing bytes are refused. No tensor payload, Torch, publisher code or GPU is
loaded. The parser follows the [SafeTensors format](https://github.com/safetensors/safetensors#format).
Only immutable app-owned store objects may use this API coordinate; legacy LLM
inspection and activation remain GGUF-only.

Read-only inspection of the existing Wan reference confirmed its recipe SHA256,
825-tensor signature and 83,424-byte header. This is structural evidence, **not**
a new video installation path or inference qualification. New source plans,
companion preparation, explicit workload/offload consent and video/film/agent
selection still need to be connected before a discovered checkpoint is usable.

### Discovered video models (development branch)

A specific SafeTensors file can now be planned from its actual immutable header,
including publishers with no model card/base-model declaration. Two exact HTTP
ranges retrieve only the length and bounded JSON header; ignored/changed ranges
are rejected. Native slot matching checks the complete Wan 2.2 5B graph and F16
storage before a weight transfer. The accepted plan freezes the header digest,
full file identity and complete native engine/companion recipe. Native inspection
rechecks the same header digest and graph after the verified download.

The normal model Task may own a fixed video-engine prerequisite. Source and
component licenses plus the workload require explicit acceptance. The current
profile deliberately uses CPU offload, one 12-GiB GPU, at least 24-GiB physical
RAM, a zero-swap 11-GiB process scope, 1280×704 output and at least 20 steps.
Its existing bounded engine controls loading precision. This is not full GPU
residency or multi-GPU sharding. Missing sensors and two smaller cards cannot
satisfy that single-device requirement. The disk review includes missing runtime
inputs and working reserve; the engine's starter weights remain a prerequisite.

A registered video choice binds its owned checkpoint to the original opaque
engine identity. Video, longer films and reviewed agent/conversation media
settings share one selector. Every segment and Resume retain that source;
renaming the definition does not change execution identity. Explicit selection
can use its prepared engine while preserving existing configured/default video
behavior. Native parent/child dispatch checks the source, graph, engine, resources,
permissions and deadline; only the diffusion path changes. Owned process
inspection/cancellation/recovery stay on the existing ProcessManager protocol.
Re-check verifies the existing object and engine without another download.

Unit/native process tests use tiny weights and a fake inference executable.
A live public-HF range check verified an 83,424-byte header without model tensor
payload. An isolated Docker/native qualification inspected a public mirror of
the existing reference weights, prepared its fixed engine, registered the selected
checkpoint and completed actual Linux RTX 3060 Generate: 17 frames at 1280×704,
24 fps, 20 steps. All frames decoded and the output hash matched its artifact.
The reference model/encoder/VAE were temporary verified cache copies, not a new
trained model or fresh all-files download. The successful Run also retained its
normal internal motion context. The first attempt found an offline-child HTTP
import dependency, now corrected and regression-tested; no generation was claimed
for that failed attempt. Owned jobs and the private Runner are stopped.

Local checks include 461 broader Python regressions and a subsequent 154-test
native/source recheck (overlapping sets), global Ruff/format, 89 frontend tests,
frontend lint/typecheck/build/format, a final Docker build and desktop/mobile
browser checks. The browser check caught and fixed a model-link bootstrap bug:
opening an installed choice now starts a fresh workspace and preserves that model.
Film/Resume, agent publication and native owned Stop use fake executors/process
fixtures; they are not additional real GPU qualifications. No Windows GPU run
was performed. 0.1.2 packages and production preview are unchanged. FP8/GGUF/sharded video files,
other Wan architectures and other media families require their own supported
slots and complete plans, not this F16 admission path.

### Continuous SVI Pro video (Linux-qualified development profile)

The separate fixed `wan22-svi-pro-q4-linux-x86-64-python312-v1` preparation
profile assembles the high/low Wan 2.2 GGUF experts, their paired SVI Pro adapters,
text encoder and VAE. This six-component binding is distinct from the single
5B SafeTensors slot above: a matching filename or generic GGUF inspection cannot
activate it. Preparation uses the existing private administrator-owned Task,
verified content store, license consent and explicit CPU-offload acceptance.
The shared definition retains opaque engine/component identities; it exposes no
administrator setup history or host paths.

Use **Video → Set up video → Continuous video** to prepare the complete profile.
Choose **SVI Pro** from **Video model**, select the original PNG/JPEG image and
describe its motion. The model-aware controls offer only native-advertised
formats: 832×480 landscape, or separately qualified 480×832 portrait. Sampling is
fixed at 20 steps, CFG 5 and 15 fps. Longer requests reuse the original anchor
and verified motion context instead of repeatedly using a decoded last frame as
a new source. The same binding is available to reviewed video agents and Studio.
This profile requires Linux x86-64, a compatible NVIDIA driver, one 12-GiB GPU
and at least 24 GiB physical RAM; inference reserves 18 GiB RAM without swap.

The Chat tool panel also offers **Generate video → Video model**, format
and length. The controller can choose a captured registered model for an ordinary
video request; explicit reviewed selections take precedence. It reuses the same
frozen film Runs and native admission, rather than a separate chat video engine.

Actual isolated managed setup, owned Stop/recovery, a complete 20-second landscape
film, two 10-second portrait seeds and a 10-second nonhuman scene passed their
recorded checks. Full-film sampled views and native joins retain recognizable
subjects/objects; portrait framing and one final requested action remain imperfect.
Actual 10-second MMAudio generation and its 150-frame preview passed timing,
decode and audio checks. CPU editing also completed. Subjective sound listening
is not claimed. The final executable source passed 10,233 Python tests, with
25 cases skipped, plus all 1,276 frontend tests and the build checks. Six ordinary
Node-dependent cases were then run with the existing project-local Node 22 and
passed separately; the other skips require opted-in or native-platform execution.

The two native admission flags are enabled for this fixed Linux profile. An
exact installed engine, component/source observations, memory and GPU admission
remain required; a flag alone cannot execute it. This development change is not
in the v0.6.2 installers. No Windows-native or dual-GPU inference result is claimed.
See the [quality investigation](plans/long-video-temporal-quality.md) for actual
measurements and the separate preserving station rollout.

### Speech checkpoint admission (structural only)

The native preparation catalog declares `chatterbox-v3-t3-v1`, a single
multilingual v3 T3 SafeTensors slot. It checks the complete 292-tensor F32 graph,
names/shapes and indexed payload layout using bounded header reads. The slot
binds the complete existing speech runtime manifest, both SDK sources and five
fixed model companions; it cannot replace a tokenizer, voice encoder, decoder or
conditionals. A typed owned-object check requires `filesystem_read` and
`manage_models`, an unchanged observation and immutable storage. GGUF-only LLM
admission is unchanged; a matching header reports `runtime_qualified=false`.

The authoritative publisher header was read with two immutable HTTP ranges
(32,936 bytes, no tensor payload). The native parser accepted a descriptor fixture
made from that header with a sparse synthetic payload. This verifies metadata
agreement only: no full speech weights were downloaded, hashed or loaded for this
increment and no new speech generation succeeded by implication. Tiny fixtures
cover wrong graph/precision/layout, ownership, permissions and fixed-recipe drift;
inspection also runs with Torch/Chatterbox/FastAPI imports blocked. That primitive
alone did not admit new speech sources; the installation and selection path below
connects its separate source, preparation and first-result gates.
Other speech versions, precisions and Fish bundles need their own compatible
profiles. Existing configured/managed speech behavior is unchanged.

### Discovered speech models

A reviewed single-file Chatterbox multilingual v3 T3 plan now reuses the ordinary
model downloader and, when needed, an owned `speech_setup` prerequisite. Native
speech/video detection shares one bounded header read; publisher names/tags cannot
select a different runtime. The immutable source/header and complete fixed
engine/companion manifest remain separate from actual GPU qualification. The
speech estimate needs one 6-GiB GPU and 16-GiB physical RAM; execution reserves an
11-GiB zero-swap process scope. GPUs are not pooled and CPU offload is not enabled.
The disk review includes missing runtime inputs, starter weights and staging
reserve. Source and component licenses are reviewed before transfer.

Successful verification registers a shared audio-category definition, keeping
preparation history private. The choice appears in Audio's existing speech-model
control, reviewed agents and explicit Speech settings in a conversation. Installing
never changes a default; switching to Fish clears the Chatterbox choice, and the
API rejects a mixed request. Every speech Run freezes the owned checkpoint and
original opaque engine. The native child rehashes the T3 source and creates a
Run-owned model view replacing only T3; original tokenizer, voice encoder, decoder,
conditionals and SDK stay fixed. Voice recording, Polish language, text/chunk limits,
offline behavior and owned cancellation/recovery remain mandatory. An inspection
resume uses the already owned process, without requiring a mutable current model
catalog. Direct selected-model speech defaults to a 30-minute absolute deadline;
agent execution retains its reviewed parent budget. Re-check does not redownload.

Fake integration and native-process tests cover source admission, account privacy,
publication/Stop fences, owned cancellation/recovery, default compatibility and
agent/conversation selection. Unknown/insufficient GPU, RAM or disk blocks install
before transfer; changed GPU/RAM also blocks a queued engine prerequisite before
it downloads companions. Busy devices are reported separately from capacity.
Compiled desktop/mobile browser checks cover license review, complete component
list, keyboard installation, reload without duplicate submission and opening the
same selected model in Audio, without repeating inference.

An explicitly opted-in isolated Docker/native qualification resolved the actual
pinned official source, reviewed this workstation's hardware/disk plan, downloaded
all 136 fixed inputs (6,489,550,701 bytes), prepared/adopted the engine and generated
one neutral Polish greeting with the explicitly installed checkpoint. The model
was the existing official reference T3 weights, not a newly trained model. Setup
took 584 seconds; the speech Run took about 55 seconds and produced a complete
14.88-second mono 24-kHz PCM WAV. Full decoding, size and SHA256 checks passed.
The engine reported 3,840,970,752 bytes peak allocated GPU memory on an RTX 3060
12 GiB; this is one observation, not a hardware-wide performance guarantee or a
subjective listening assessment. Owned setup/inference processes, container and
private Runner are stopped; production storage/defaults were untouched. Private
evidence is retained under `data/acceptance/model-discovery-20261104/`.

These additions are not in the published 0.1.2 packages. No Windows GPU test was
performed for this import. Avatar voice stages and automatic model selection
outside the explicit conversation Speech scope still need their own routing
integration.

### Registered choices in agent drafts

Local agent-definition preparation receives a bounded shared-registry catalog
(up to 16 image, 16 video and 16 speech definitions) with names, IDs and applicable
backend/workload settings. It contains no host paths, source download URLs or
installation authority. Names are reference data, not instructions. A proposal
can retain a matching installed model or leave it unset for current defaults.
Unlisted identifiers, incompatible backends, changed availability and an
unaccepted video workload are rejected within the existing single correction
attempt. These are disabled suggestions; operator review, native hardware/
runtime checks and the existing execution snapshots still precede inference.
Preparing the definition does not download, switch or launch a media model.

## Installed files

The Models workspace lists external files from the Host Runner's configured `AI_STATION_MODEL_ROOTS`. Observed files and curated definitions are each one keyboard sequence (arrows, Home, End, Enter inspects) with unique Inspect names; decorative type icons stay out of the tab order. `POST /api/models/discover` only enqueues a Task/Run. The worker dispatches the typed `/v1/runs/model-scan` endpoint with `filesystem_read` and `manage_models` permissions; callers cannot supply paths, commands or output locations. The runner owns a separate process group and applies the same durable identity, byte-offset logs, cancellation and conservative recovery rules as other native work.

Discovery uses descriptor-relative metadata inspection, does not open model contents, skips symlink files/directories and non-regular files, and rejects traversal into a different filesystem. Mount roots can be configured explicitly. It is bounded to 100,000 traversed entries, 5,000 models and a 60-second traversal budget. Filesystem calls blocked in the kernel can exceed the traversal budget; owned-process cancellation remains available. Models are never loaded, moved, renamed, deleted, copied or downloaded. UUID report paths remain under app-owned artifact storage and reject symlink redirection. The previous synchronous scan endpoint is no longer operational.

A known successful process exit and validated report are required before the worker updates the registry. The JSON inventory becomes a normal artifact. Partial scans, errors and cancellation do not overwrite the previous registry. Each file retains a stable ID, first-discovered timestamp, last-seen timestamp, latest observation Run and status:

- `present`: found in the completed scan; this is an observation, not a live loaded state.
- `missing`: not found under a root that completed its scan.
- `unknown`: the root was unavailable or is no longer configured.

Removed external files remain visible for inspection; no destructive endpoint is exposed. Search is literal filename matching, and category filters/pagination run in SQL. Categories, family, quantization and capability hints are inferred from configured root/filename conventions and are labelled as hints, not verified runtime compatibility.

## Definitions, presets and compatibility

Model File, Model Definition, Runtime and Runtime Instance remain separate records. Discovery creates Model File observations only. It does not invent curated model definitions or claim existing runtimes are managed.

A definition is created by an explicit UI/API action from a file observed as `present`. It stores a display name, inherited family/category/capability hints, and a load preset (`gpus`, `context_size`, `cache_type`). Each definition links to its primary file. Complete GGUF definitions also freeze all parts; several logical definitions may share the primary object without copying it. The default retains existing file references, while additional complete sets use their own selection UUIDs. Removing a complete definition hides the choice and preserves its identity/files for explicit verified restoration. A running or uncertain matching runtime must be stopped first. Removing a definition never deletes its weight files.

`GET /api/models/compatibility` returns declared format/category pairings with a runtime family. Those rows are labels, not a successful load, health probe or proof that weights run on this workstation. GGUF language models (except `mmproj` companions) declare the managed llama.cpp adapter. Other formats stay catalogued until a real adapter exists.

## Explicit installation

`POST /api/models/definitions/{id}/install` enqueues a Task/Run (`models.install`) with `filesystem_read` and `manage_models`. The worker calls the typed Host Runner `/v1/models/verify` endpoint. Callers cannot supply roots, commands, pull flags or output paths. The runner checks the snapshotted path inside configured roots or the owned object store and rejects symlinks and non-regular files. When the reviewed recipe requires it, the runner reads bounded model metadata and verifies complete component bindings; it never executes publisher code.

For GGUF language models it also inspects the administrator-configured llama.cpp image ID. Missing images fail closed. The runner never runs `docker pull`, never copies GGUFs and never starts a runtime. A JSON report becomes a normal artifact. Cancellation, errors and a changed size/mtime leave the definition unregistered (`unverified` or `failed`) and do not rewrite discovery observations. Retry is a new Run.

`POST /api/models/definitions/{id}/load` reuses the existing owned llama.cpp load Run with the saved preset. It requires a successful install and a present loadable GGUF.

Owned llama.cpp health and restart are separate inspectable Runs. Health records process liveness and observed context without signalling external runtimes. Restart unloads an idle owned instance, then loads the saved GPU/context preset. Unknown ownership still requires inspection. System diagnostics remain available for the host.

Migration `0002` adds nullable observation timestamps/Run links and an `unknown` default for pre-existing rows. Migration `0018` adds definition status, verification Run links and timestamps. Upgrade/downgrade coverage verifies existing file metadata survives. Tests use disposable small fixtures, real managed subprocesses and an in-process typed runner transport. The browser smoke uses a native runner over UDS and a worker. Neither test loads model weights or pulls images.

## Native music checkpoint slot

The typed native model verifier now also recognizes the fixed ACE-Step 1.5 Turbo
BF16 diffusion graph: 677 tensor names/dimensions, complete SafeTensors layout and
its exact existing runtime/SDK manifest. The slot fixes all 15 other model inputs,
including the embedding model, VAE, configuration, silence latent and trusted
Python companions. A new publisher's Python is not admitted by a matching weight
header. This uses the same bounded metadata reader as video and speech, without
Torch, tensor payload reads or GPU allocation.

The preparation catalog exposes that finite descriptor alongside its existing
hardware requirements: one supported 12-GiB GPU, 24-GiB system RAM and explicit
CPU offload. Two smaller devices are not pooled. A descriptor match is structural
evidence only: the discovered bundle path below adds source planning, installation, selection
and measured inference qualification through the
[discovery plan](plans/open-model-discovery.md#next-ace-step-music-checkpoint-bundles).

Read-only inspection and a complete SHA-256 check matched the existing reference
`3f6e0797fad420a39bd33979eb6e840e30989e34a3794e843d23b60ec6e422d7`
(4,787,825,604 bytes). No weights were downloaded or changed and no music was
generated for this slot qualification. Normal synthetic tests cover graph/type/
layout drift, companion closure, private owned-path and permission enforcement,
legacy GGUF rejection, and per-device GPU/RAM gates. Evidence remains private
under `data/acceptance/model-discovery-20261104/`.

## Native avatar checkpoint slot

The native verifier recognizes one finite Sonic adapted-UNet graph: 1,492 F32
tensors plus its exact module-version metadata, in the publisher's uncompressed
tensor-data ZIP. It checks bounded metadata, complete storage extents and graph
signatures without unpickling, importing Torch, reading tensor payloads or using
a GPU. It replaces neither the base SVD model nor an arbitrary PyTorch object:
Sonic actually loads `Sonic/unet.pth`, while its SVD UNet input is configuration.
The slot binds the original runtime/SDK recipe and all thirteen other model inputs.

Preparation retains the real workload gate: one compatible 12-GiB GPU, at least
24-GiB physical RAM, a supported driver and space for the complete 92-input
runtime. CPU offload remains explicit and inference keeps its 18-GiB zero-swap
scope. Two smaller GPUs do not satisfy the single-device requirement. Descriptor
admission alone cannot start installation or inference.

Read-only metadata inspection matched the existing official reference
`2fb0b0b8fe07232f9c4e8af4ce64fc3b33593bf6dfd7c840b60585dc6017128b`
(6,303,636,358 bytes). A separate explicitly opted-in CPU test compared the closed
raw-tensor mapper with the legacy loader on an immutable private copy of that
exact full-hash-verified reference. All 1,492 tensors (6,302,964,648 raw bytes) and
1,734 module-version records matched; a private tensor mutation left the original
file unchanged. The owned child used an 11-GiB zero-swap memory scope, initialized
no GPU and exited normally. This qualifies data equivalence, not avatar generation,
installation or the visual quality of new trained weights. Source planning,
binding, workspace selection and selected-model inference remain delivery steps.
Private test artifacts stay under `data/acceptance/model-discovery-20261104/`.

The publisher metadata reader can assess that same closed graph before a full
download. An opted-in public HF check of the immutable official reference used
six exact ranges totaling 480,930 bytes; graph, precision, module-version and
metadata fingerprints matched the native reference. No tensor payload, model
code, runtime or GPU was loaded. Normal tests reject ignored ranges, executable
or malformed metadata, overlapping entries, nonimmutable URLs and cancellation.
Remote evidence deliberately leaves native layout and inference unqualified;
the complete avatar installation and selected-weight path is qualified below.

## Discovered music bundles (under qualification)

The development candidate connects the ACE-Step slot to ordinary source inspection,
installation plans, verified downloads and the existing music-engine preparation.
The plan includes all required components and requires separate acceptance of the
fixed music workload and CPU offload. It checks one 12-GiB GPU, 24-GiB physical RAM
and complete application storage before transferring engine inputs or weights.
Unknown capacity and two smaller cards cannot satisfy that single-device profile.

A shared music definition freezes the owned BF16 checkpoint and an opaque prepared
engine identity. Music, reviewed agents and conversation music settings can choose
it explicitly, including when the configured default is unavailable. Every Run
keeps that checkpoint, GPU eligibility, memory budget and an absolute deadline.
Only the diffusion link changes in its private model view; the complete original
engine, SDK, tokenizer/embedding model, VAE and trusted Python companions are
verified and retained. Older bindings survive a later engine adoption. Normal
owned-process inspection/recovery never starts again against a changed default.

Model details offer name changes and native graph/readiness re-checks, without
LLM context or cache controls. Installation alone does not replace an explicitly
configured music integration. The model is ready to try after structural and
engine admission; that does not prove the quality of arbitrary new trained weights.

Focused fake API/native tests exercise the complete selected-model route,
permissions/privacy, hardware changes, consent, Stop before publication, exact
prerequisite ownership and direct/agent/conversation execution. Frontend checks
cover separate workload consent, explicit selection and a fresh saved workspace.
An explicitly opted-in isolated Docker/native check completed a real pinned HF
source → plan → complete 92-input engine preparation → cached selected weights →
GPU music Run. The resulting 10-second 48-kHz PCM WAV passed full decode, audible
sample/RMS, size and SHA-256 checks. All owned preparation/generation processes
and the private Runner/container stopped. The test staged 47 verified reference/
cache inputs, downloaded the remaining dependencies and used existing official
reference weights, not a newly trained checkpoint. It took 397.54 seconds through
installation and 445.28 seconds overall on this workstation; those figures include
setup and are not a generation benchmark. The helper selected GPU 0 after it was
observed idle; it did not stop or evict another runtime.

Local regression passed 318 cases across 19 backend/native suites. A later wording
correction passed all 18 import cases and global Ruff/format; actual numeric RAM
admission remains 24 GiB. Sixty-four frontend tests, lint/type/build/format and
compiled desktop/mobile/keyboard installation/consent/fresh-workspace checks
passed. Browser checks replay saved real API projections, separately from the GPU
qualification. These checks cover this fixed import path; other export graphs
need their own profiles. This development candidate is not
in published 0.1.2 packages.


## Discovered avatar bundles (Linux qualified)

Models → Find new models accepts the fixed Sonic adapted-UNet tensor-data graph,
checks bounded publisher metadata before transfer, and composes the existing
model downloader with its complete managed engine. Explicit consent covers all
component licenses, CPU offload, one or two GPUs with at least 12 GiB each,
24 GiB physical RAM and full storage requirements. This does not pool unrelated
GPU memory or admit arbitrary executable weight archives.

An installed avatar definition works in Avatars, explicit conversation tools and
reviewed agents. The selected checkpoint/engine stays with its Task through speech
preparation and resume. Model rechecking is read-only and does not redownload or
replace defaults. Initial background hashing reports checking and defers the same
installation; unavailable engines still refuse registration and execution.

On 2026-11-05 the pinned official LeonJoe13/Sonic reference passed actual source
inspection, complete cached-input preparation, registration and ordinary selected
GPU execution. The two-second PCM recording produced all 50 frames at 512×768,
25 fps, with complete audio and matching checkpoint identity. Native processes
and private test services were confirmed stopped. On one RTX 3060 12 GiB with
32 GiB host RAM, the Run took 11m49s including native verification/generation;
fit is not a promise of fast rendering. Existing two-device guidance is preserved
and unit-tested; this selected-source smoke used one device. Desktop/mobile
compiled UI checks separately replayed saved real projections for source review,
license/offload consent, model choice, refresh and keyboard submission.

Qualification covers this fixed import path. The reference weights were reused;
it does not establish a new training's quality, full-minute timing, Windows GPU
support or arbitrary PyTorch checkpoint compatibility. No private test media were
published, and 0.1.2 packages remain unchanged.


### Complete new split GGUFs — Linux source qualification (2026-11-05)

Find new models accepts a complete supported publisher set even from its second
file's link. All parts are pinned, streamed/hashed and natively inspected before
one model is registered; raw physical file sizes remain distinct from total model
size. Chat, agents, runtime reuse, handoff and Stop retain the complete binding.

The public Qwen2.5 7B Q4_0 pair at revision
`bb5d59e06d9551d752d08b292a50eb208b07ab1f` transferred 4,431,390,848 bytes from
Hugging Face. Its first native check identified a 32K publisher/128K file context
difference. After the policy correction, same-Task cached resume, native admission,
a 32K/Q8 GPU Chat reply (`4`), a manual agent and confirmed owned Stop/resource
release passed on one RTX 3060 12 GB. Actual public transfer is separate from the
small controlled-source interrupted-range test and earlier native two-GPU/
zero-tensor-first/Runner-restart checks. Native attention geometry stays exact;
the file must cover the reviewed context and cannot silently raise its default.
These are Linux integration results, not general model-quality/context accuracy
benchmarks or physical Windows GPU qualification. Private data/media were not
published and the running production data was not modified.

### Guided discovery and hardware assessment — 2026-11-05

`Models → Find new models` now opens one private metadata comparison. Choose
Conversation, Images, Video, Voice, Music, Avatars or Memory, then browse popular
or recently updated public sources. A labelled pinned runtime starting point and
at most two other publisher matches pass the ordinary source/graph inspection.
A recommendation accounts for actual per-device GPU allocation, context cache,
physical RAM and application storage; it does not infer fit from a model's name,
file size, popularity or pooled VRAM. In-use GPUs remain visibly distinguished
from available resources. Review files and licenses before installing.

An isolated current Runner/API/worker check performed real public recent searches
for all seven capabilities on the reference Linux workstation. All seven pinned
starting points acquired supported observations and an estimated fit; unrelated
or gated matches remained unsupported/access-required. No model weights were
transferred, runtime installed or inference launched in this check. Existing
family-specific inference results above remain separate evidence. Compiled
Chrome checks exercised the actual metadata projections at desktop/phone widths,
refresh without duplicate submission, recent Voice selection and keyboard access
to variant review. Those browser HTTP responses were projections, not a second
live backend test; screenshots remain private. QA MODEL-013 adds operator coverage.
