Creative workspaces group existing generation Tasks into private version history.
Atomic receipts prevent duplicate dispatch; full-film/avatar state and Stop follow
the complete Task graph rather than only its initial Run. No new executor or
native authority is introduced. [Contracts](creative-workspaces.md).

The [Echo appearance recipe](plans/echo-continuation-quality.md) snapshots
its fixed recipe in new full-avatar Tasks and agent workflows. Speech planning,
segments, composition and retries preserve that snapshot. Resume refuses changed
observations and reuses only compatible completed clips/checkpoints; old plans
without a recipe retain their original native arguments and tensor identity.
No new execution state or separate queue is introduced.

Private remote access uses an owned native userspace Tailscale instance,
with keys outside the control-plane mount and fixed loopback-only Serve targets.
Installation, lifecycle and operator-only setup are locally qualified. Account
enrollment, HTTPS consent and actual outside-LAN device acceptance remain separate
operator steps; the observed deployment is not yet serving a tailnet address.
See [the delivery and acceptance plan](plans/private-tailnet-access.md).

Agent result email uses a same-Task email.send child after verified completion,
with an operation identity derived from the root workflow. Review waits for an
ordinary payload-bound approval; automatic delivery rechecks its frozen grant
and original runtime budget. Task Stop covers waiting/queued delivery. An
uncertain sending receipt requires inspection and never blind retry. Delivery
failure cannot change the successful source result or the agent result status.
See [result email](plans/agent-report-email.md).

[Optional bounded avatar loading](plans/echo-memory-loading.md) reuses the
existing native ProcessManager, fixed private 11-GiB/zero-swap scope and ordinary
media Task graph. Complete existing weights retain full precision; no upstream
files or public command/memory controls are added. Default native arguments are unchanged; new Standard jobs reserve the observed
loader requirement before launch.

[One bounded local-agent correction](plans/agent-validation-repair.md) reuses
the existing validation-repair engine when saved automatic project checks are
enabled. The original deadline, commands, source scope and failed history remain.

[Reviewed research before local agent code](plans/agent-research-coding.md)
reuses the existing source-bound context handoff, public tools and isolated
workspace. One reviewed definition and deadline bind every child.

# Execution model

The qualified Linux SVI Pro profile uses the same queued media lifecycle and
owned native process manager. A continuous scene freezes its original image,
81-frame/15-fps recipe and orientation-bound motion continuation. Explicit scene
cuts reset that context. Video, Chat, agents and Studio resolve the same selected
model; stale/unavailable choices refuse instead of changing engines. Setup is a
normal administrator-owned Task, and qualification alone does not prepare an
engine. Native Stop, deadlines, claims and resource recovery remain mandatory.
[Actual qualification and rollout](plans/long-video-temporal-quality.md).

Decision runtime/provider preparation retries transient database contention under
its original claim, Stop and deadline. Its unstarted completion stream leaves
the DB transaction before network I/O; inference and tool execution are never
replayed by this retry. See [decision preparation repair](plans/runtime-sqlite-contention.md#decision-preparation-contention--2026-11-11).

[Owned media lease recovery](plans/media-lease-recovery.md) retries only rolled-back
SQLite persistence and resumes matching native process inspection/collection after
a lost worker. It never replays generation. Claims, resource locks, original
deadlines and Stop remain authoritative. Scheduler telemetry performs native I/O
after releasing its database transaction.

Chat history, conversation details and personal memory settings use SELECT-only
WAL snapshots. Reading them can continue while the worker writes. Account
checks also read a snapshot on ordinary requests. When a device actually needs
an activity or legacy-cookie update, authentication runs again inside the
writer transaction before changing the device record. A timed-out SQLite write
returns HTTP 503 with a retry hint, and the scheduler rolls back a busy tick
before checking durable state again.

The staged account profile shares model runtimes without sharing private Run
graphs. A consumer of another account's pending llama.cpp startup depends on an
owner-local readiness Run bound to immutable startup/source observations. It
yields the worker between checks, expires within its original bound and cannot
dispatch, inspect or cancel a host process. Recovery repeats observation only;
producer failure or source replacement fails the private prerequisite. Physical
GPU/RAM reservations are released by exact managed-model coordination only after
confirmed shutdown. See [account enablement contracts](accounts.md).

Permanent Library deletion parks an immutable selection in an existing Approval
before a worker removes any bytes. Per-item committed intent makes recovery
idempotent; Stop preserves completed work and leaves later items untouched.
Partial retries require a new review of the remaining IDs, never a fresh
selection of all Trash. See [Library deletion](plans/library-permanent-deletion.md).

Instruction-based creation follows the existing workspace → generation → Python
→ verified result graph. Ordinary read-only inspection prepares the created
workbook/CSV for a new analysis, without extending the original budget.
See [local file creation](plans/local-file-creation.md).

Direct rendered-data conversations reuse Browser → source handoff → offline
Python → verified result. Original expiry and Task Stop bind all stages; an
offline captured-data follow-up does not regain Browser permission.
See [direct rendered data](plans/conversation-rendered-data.md).

Rendered-source work composes Browser → verified context → existing local
code/Python Runs under one original deadline and Task-wide Stop.
See [rendered research](plans/agent-rendered-research.md).

[GPU handoff](plans/dependent-consumer-eviction.md) composes owned stop → media →
pure model preparation → ordinary model load → queued consumer. Failed
prerequisites propagate normally; safe preparation recovery cannot replay native
operations. Reload publication and endpoint rebinding commit atomically.

The existing Python contract may freeze optional output names separately from
required files. Collection after confirmed script exit accepts a required prefix
followed by the present ordered subset of optional names, under the same count,
size, identity, cleanup and deadline constraints. Absent optional files are normal;
invalid files fail. Normal data result/repair and history retain captured extras.
Feature negotiation and empty-default serialization preserve old images/records.

Optional chart/workbook/report names are frozen on the local data generation Run
before the existing Python dispatch. All declared files are mandatory in the
typed request and owned completion report. The result worker validates table/CSV
and every optional export before publishing usable files; failures use the same
bounded repair and original deadline. Legacy two-file requests remain valid.
The installed Python image advertises export support without starting a workload.

The [agent Python executor](agent-python-execution.md) uses ordinary container-target
Runs dispatched by the native Runner. Source/input snapshots, bounded script logs,
required output validation, exact container cleanup, task cancellation and
conservative lease inspection are part of that same Run lifecycle.

The implemented [long-media contract](plans/long-media-execution.md) reuses durable Run
dependencies for bounded segments and CPU composition, with idempotent stage
publication and task-wide Stop/resume, and distinguishes plan-prepared from final
artifact success. RAM-aware admission and exclusive GPU ownership are enforced.
Actual recorded profiles qualify a complete sixty-second Wan film and a
sixty-second uploaded-recording avatar. The separate complete-speech-to-avatar
profile covers 36.52 seconds. Two-GPU concurrent-shot fit and broader
quality/duration combinations need their own evidence; two detected devices do
not prove simultaneous execution. See [current acceptance](plans/platform-acceptance-audit.md).

> Current execution uses the shared lifecycle across conversations, local agent
> code/data, media, models, memory and operational actions. Capability contracts
> below describe behavior; the [release audit](plans/platform-acceptance-audit.md)
> distinguishes normal regressions, recorded real profiles and pending acceptance.


## Path

### Segmented media execution

The [long-media execution](long-media.md) composes normal Runs through existing
RunDependency: prepare canonical inputs,
generate bounded segments, compose on CPU, fully decode/verify, adopt a final
artifact. The planner releases its worker slot after publishing the durable graph.
Task success waits for the selected attempts' final verified output, not planner
success. Atomic graph cancellation and resumable stage identities preserve
completed work without replaying uncertain processes. RAM/GPU reservations release
only after owned exit. Reuse requires authoritative completion and matching
input/profile hashes, including the frozen continuation recipe/observation.
The original [design](plans/long-media-execution.md) retains broader targets;
the [release audit](plans/platform-acceptance-audit.md) records actual qualification.

### Current execution path

1. The UI or scheduler creates a task and a `queued` run.
2. The worker heartbeats, recovers stale leases, then claims one queued run in an immediate SQLite transaction.
3. The worker reserves resources (GPU lock for image runs).
4. The executor validates and prepares, then runs on a target.
5. Events and artifacts are persisted.
6. Resources are released. The run ends `succeeded`, `failed`, `canceled`, or `interrupted`.

HTTP handlers do not generate images, run coding agents, or execute agent loops.

The worker service supervises three independent execution slots by default.
`AI_STATION_WORKER_SLOTS` accepts 1–8; set it to 1 for serial execution.
Each slot runs in a spawned process with its own database sessions, executor
instances, worker identity and lease renewals. A long media Run therefore leaves
other slots available for unrelated Chat, inspection or project setup Runs.
The shared queue, prerequisites and GPU/worktree reservations still apply:
increasing slots does not allow two heavy jobs to reserve the same GPU or two
mutations to enter the same worktree. SQLite transactions serialize claims and
resource grants; slots release transactions while waiting on host work.

The supervisor stops only its children on SIGTERM or Ctrl+C. If any slot exits
unexpectedly, it stops the others and exits with an error so the existing Compose
restart policy replaces the group. Native processes retain their ownership
journals; expired leases use the recovery policy below rather than replaying
dispatched work. All slots can still be occupied by independent long Runs, and
the configured model server determines its own inference capacity.

## Claim and lease

A claim is an `UPDATE ... WHERE status = 'queued'` under SQLite `IMMEDIATE` transactions. Exactly one worker can win. The claim sets `worker_id`, `claimed_at`, and `lease_expires_at`.

When a dependency requires success and the prerequisite ends unsuccessfully, the worker closes the dependent Run's pending approval. The dependent Run records a prerequisite failure, or is canceled when all its unsuccessful prerequisites were canceled. The browser rejects approval grants for a blocked Run. Observation-only dependencies can proceed after a prerequisite fails.

The worker refreshes the lease on runs it is actively handling. The interval is `AI_STATION_HEARTBEAT_SECONDS`. The lease length is `AI_STATION_LEASE_SECONDS`. `GET /api/system/status` lists held leases and expired-lease counts for inspection. System shows registered workers as one keyboard sequence (arrows, Home, End) with unique Worker names; there is no inspectable heartbeat Run. Held leases are a separate sequence (arrows, Home, End, Enter inspects the Run) with unique Inspect names. That endpoint never recovers, requeues or restores; the next worker tick still runs `recover_stale`.

## Recovery policy

On each loop the worker loads runs whose lease has expired and whose status is still active.

| Observation | Action |
| --- | --- |
| `claimed`, safe retry, host runner confirms no process | Interrupt and requeue. |
| `preparing` or `running`, process no longer alive | Interrupt for inspection; dispatch may have had side effects. |
| Owned process still alive | Keep its reservation, refresh inspection lease, do not launch another. Forward pending cancellation. |
| Host runner unavailable | Keep state and reservations; retry inspection. Even a missing pid may mean a dispatch response was lost. |
| Pending cancellation and host confirms no live process | Mark canceled and release reservations. |

`retry_class`:

- `safe` — no external side effect yet (a second image, a chat completion that never committed work).
- `inspect` — a person should look before repeating (coding agents, git writes).
- `external` — the run may have called a system outside AI Station. Never auto-retry.

Planned explicit retry creates a new run with `parent_run_id`; it is not exposed in the foundation API. Failed runs are not rewritten in place. Interrupted Runs can be marked inspected from System; that acknowledgement does not requeue work or restore a SQLite backup. See [operations](operations.md).

## Cancellation

1. Persist `cancel_requested` and `cancellation_requested_at`.
2. Ask the runner to signal the owned process group.
3. Runner sends `SIGTERM`, waits a short grace period, then `SIGKILL` if needed.
4. The run becomes `canceled`.

The runner will not signal a pid that is absent from its ownership table. It never uses `pkill` or `killall`.

Managed native launch reads its kernel boot identity before creating the child.
Unavailable identity/platform preflight leaves no launched process or new Run
logs. Existing Linux ownership records and deadline/recovery semantics remain
unchanged. The separate [Darwin identity probe](plans/macos-consumer-installation.md)
is read-only: it neither adopts processes nor authorizes signals. Mac execution
still requires qualified group, descendant, deadline, recovery and resource policy.

The internal DarwinProcessManager candidate shares this same lifecycle through
platform identity/launch hooks. It starts a fixed, isolated native exec barrier,
captures a versioned boot/UID/microsecond/session/group identity, then releases
the already-admitted workload only after the existing atomic journal write.
The PID, session and process group survive exec. Cancellation and recovery use
that native format and a bounded native group query, including descendants after
leader exit; Linux start ticks are never reinterpreted. The normal Runner still
constructs the Linux manager. `AI_STATION_REAL_MAC_PROCESS_TESTS=1` opts into the
same candidate contract tests on an actual Mac (no models required); normal Linux
controls exercise the barrier and shared lifecycle with explicitly simulated
Darwin facts and cannot qualify native Mac execution.

## Scheduler

The scheduler does not execute workloads. When an enabled agent's `next_run_at` is due, it inserts an ordinary task and run (`triggered_by=scheduler`) and advances the schedule. Pause is `enabled=false`. A restart does not lose schedules; they live in SQLite.

The scheduler also stores telemetry samples. That sampling is not a user workload.

## Targets

`execution_target=host` means the Host Runner. `execution_target=container` is reserved for future isolated runtimes and is not required for photo_pipe, Git, or the coding CLIs already installed on the host. Executor code asks the runner client for host operations instead of branching on Docker internals.

## Photo pipeline

`PhotoPipeExecutor` validates parameters, then the runner starts:

```text
<photo python> <photo_pipe.py> <t2i|img2img|recompose|upscale> ...
```

Arguments match `reference/photo_pipe.py`. `--device` is only `cuda:<index>`. `--out` is an AI Station artifact path. The original script is not modified.

## Coding

Default flow: project → new worktree under app data → branch `ai/<id>-<slug>` → selected executor → configured validation argv → diff artifact → optional commit on the task branch. Push, pull request, and merge are separate approved actions. Protected branches and force-push are refused.

## Streaming

Server-Sent Events replay run events. WebSockets are not used. Clients can reconnect and continue from the last sequence number.

## Image execution contract

Image HTTP handlers validate requests and enqueue durable runs. GPU reservations are committed before dispatch. A transport/server failure after a dispatch attempt leaves state and reservations pending runner inspection; it never frees a potentially occupied GPU. Byte-offset stdout/stderr reads drain all available log chunks before completion. Missing exit status becomes interrupted, never successful. GPU-busy requests return to the queue behind already waiting work. Numeric GPU aliases share the same reservation key.

The Host Runner validates run-specific output paths and app-owned source images, rejects symlink redirection, and rechecks discovered GPU IDs. Photo subprocesses use offline Hugging Face settings. Graceful runner shutdown terminates only its verified managed process groups. Successful output registration includes hashes, thumbnails, actual dimensions, parameters, and parent artifact IDs.

## Scoped memory integration

The [Memory workspace](memory.md) exposes durable scoped entries with validated provenance and FTS retrieval. Chat snapshots only enabled pinned global and matching conversation entries into new Run parameters; changes never rewrite historical contexts.

## Model discovery

[Model discovery](models.md) runs as a managed native process through Task → Run → Events → Artifacts. Only host-configured roots are scanned, and only metadata is persisted. Known successful completion is required to update observations; unavailable roots and missing files remain distinguishable. No runtime ownership is inferred.

## Runtime observations

The [external runtime registry](runtimes.md) records bounded native process observations and the configured local endpoint’s model-discovery health through an explicit worker Run. It grants no runtime management capability and preserves earlier observations after errors.

## Native process completion

A native process group can disappear from the live-process scan before `waitpid` exposes its exit status. While the runner still owns the corresponding child object, inspection reports `completion_pending=true`; photo, worktree and model-scan executors keep polling and recovery preserves the lease/resource reservation. This never converts an unknown exit after runner restart into success. Reaping and inspection share a short lock; no blocking process wait holds that lock.


`chat_summary` is a container executor for explicit incremental conversation summaries. It snapshots local model context and source IDs, emits summary deltas, and atomically publishes coverage, scoped Memory and a Markdown artifact only on success. Cancellation or failed publication keeps the previous summary. Interrupted inference requires inspection, not automatic retry.


Saved project test/lint/build commands now run through the worker and a managed native sandbox in an owned worktree. Commands are snapshotted from versioned project settings, Git metadata stays read-only, networking is blocked, and results become events plus a JSON artifact. Declared Python dependencies use a separate native Run and the same worktree lock. See [project validation and dependency installation](coding-boundary.md). The [bounded Cursor adapter](coding-cursor.md) adds explicit external-AI consent, checked selected-file writes, review artifacts and a separate validation Run; other provider adapters remain disabled.

## Waiting for managed models

Run claims exclude unfinished prerequisites without blocking other queued work. Failed or canceled prerequisites produce PrerequisiteFailed before executor dispatch. A selected managed model reloads from its recorded GPU/context preset; consumers share a pending load. Idle managed llama.cpp instances can be stopped through ordinary Runs for an image or another model. Active and queued consumers prevent eviction. Canceling one waiting consumer leaves shared prerequisites intact.


Local coding uses the same worktree preparation, owned process lifecycle, checked proposal artifacts and validation chain as Cursor. `local_proposal` consumes only a configured private inference endpoint or owned llama.cpp runtime, waits for a normal model-load prerequisite when needed, and can be canceled through the shared native process manager. See [local coding](local-coding.md).

## Run inspector

The inspector separates structured Activity from grouped Output and raw All events. Activity/raw pages show at most 50 events; sequence boundaries keep older pages stable as new events arrive. Arrow keys, Home and End move through the current page; older and newer paging stays outside that list. Full persisted events remain available. SSE resumes after the loaded sequence and merges batches into the cache without re-fetching the entire history per token. Large output, payloads and expandable parameters scroll within bounded panels.


Chat and Work Stop address the active Task within that conversation, including
project setup before a coding workspace exists. The durable Task stop marker
blocks later child publication; a stale stop targets the original Task, never a
new turn. A pending owned llama.cpp load is retained if another active Task
already depends on it. The stopped conversation's consumers are canceled while
the other conversation keeps its model prerequisite. Newly submitted consumers
cannot attach to a startup already being canceled. Native cancellation and
process inspection continue through the existing worker/Runner contracts.

An explicit media retry after Task Stop creates an independent Task and root
media Run. It preserves the original stop marker and uses controller-owned
`fresh_media_retry` / `fresh_retry_source` provenance rather than a cross-Task
cancellation parent. The existing request identity deduplicates lost responses
and concurrent clicks. A chat-origin retry adds a visible action/result pair in
that same conversation; the earlier card links the new attempt and keeps its
prompt receipt inspectable. Retries within an unstopped Task retain their
existing same-Task chain. Reusing an effective translation across a fresh intent
rechecks the original verified receipt through a bounded provenance chain in
the worker; it neither fabricates a producer nor relaxes ordinary receipt
ownership. New translation and Use original retain their explicit choices.

Explicit Work task selection persists in `chat_work_contexts` (migration 0022).
Selection checks the latest proposal and owned workspace, and increments the
conversation settings version to reject stale sends. General Work stores an
explicit empty selection. A follow-up is still an ordinary coding Run on that
Task/worktree, with its initiating conversation recorded on the Run. Sending
checks the proposal version, project activity and applicable external consent.
Task Stop accepts a selected Task or a historical Run belonging to the
conversation, preserving stale-stop scoping after selection changes.

Local coding and source exploration require a complete JSON object, not a prose
answer. The private inference bridge will expose only a strict `json_output`
boolean that maps to OpenAI-compatible JSON-object output; it will not accept
arbitrary schemas or model options. Existing path/content/proposal validation and
confirmed stream completion remain mandatory before any worktree write. Failed
proposal decoding must clearly report that no files were applied. This fixes the
unconstrained-output gap observed by the 2026-10-15 real Work follow-up test.
Upstream support: [llama.cpp JSON response format](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md#post-v1chatcompletions-openai-compatible-chat-completions-api).

## Resource waiting and interactive work

A resource-blocked independent-shot batch defers its GPU-demanding Runs for two
worker heartbeats. The generic claim predicate applies the server-authored
`resource_wait_until` deadline in both candidate selection and conditional update;
CPU/control work and other Tasks remain eligible. An owned GPU release clears
its Task marker within the existing resource transaction, and explicit media
resume resets it. Task Stop is serialized with deferral. The requeue event retains
the chosen deadline for audit. See [queue fairness](media-resource-wait-fairness.md).


## Chat website text reads (qualification pending)

Explicit page-analysis requests with Web on use the existing queued Chat executor:
freeze user-selected targets → bounded public GET → source JSON Artifact → model
reply with recorded evidence. Assistant routing still publishes the normal Chat
child Run. Follow-up reuse binds to a same-conversation successful source and its
hash; it records `chat.page_read` without another HTTP request. Stop cancels an
in-flight GET before inference. Failed/empty reads produce an inspectable failure,
not a generic search-snippet substitute. See [page-reader scope and remaining
rendered acceptance](plans/chat-page-reading.md).


## Media resource-wait observations

Host media admission persists its reason and timestamp on the queued Run and in
its ordinary `run.interrupted` event. RAM observations use the same required,
observed available, other active reservations and 1024 MiB headroom inputs as
`reserve_memory`; no admission threshold or GPU policy changes. Missing RAM is
unknown, never zero. Single-Run and composed media-job views expose the latest
queued observation without contacting the Runner from HTTP handlers. Speech
preparation and video/avatar segments share this path. A shot job can show an
active shot alongside another shot's resource wait.

The observation is a timestamped sample, not live telemetry or a completion ETA.
Admission removes the stored marker before dispatch; non-queued Runs never expose
it as a current wait. Stop/failed/terminal media results hide it even if another
child is still queued during cancellation. Existing retry checks, ownership,
expiry and task-wide Stop are unchanged. Old Runs without a marker keep the
existing generic queue text. No schema migration or model download is needed.

Calendar cron enumerates local wall-clock minutes and resolves them with ZoneInfo.
Nonexistent minutes are skipped; repeated minutes execute at the first occurrence
only. The next instant must be strictly future, within five years and a bounded
search. Existing atomic claims, no-overlap, coalescing and recovery remain
authoritative. See [agent schedule semantics](plans/agent-schedule-timezones.md).

A natural analysed-file follow-up creates a fresh normal Task with the prior
reviewed local data/model/runtime policy and immutable original input descriptors.
Its prior question/answer are bounded quoted context; the current instruction
wins. The worker validates the completed source before creating a workspace and
uses the existing source/hash checks and graph-wide Stop. Reading old provenance
does not extend an old deadline or resume its execution.

## Research followed by offline data analysis

For reviewed public-research/data definitions, the normal agent workflow runs
selected search, search-page reading and explicit HTTP reads in source order.
The existing context handoff verifies their provenance and saves one immutable
JSON input before publishing the normal owned-worktree data preparation. Local
generation receives bounded previews and a UUID-named full read-only JSON file;
execution and result adoption bind that file alongside any selected CSV/XLSX
inputs. Confirmed Python failures may use the saved bounded repair budget without
repeating research. Task cancellation and conservative recovery retain the
existing contracts. Source warnings, outputs and transitive lineage remain
inspectable in the agent workspace and Library.

## Conversation source analysis and offline continuations

A typed conversation data scope can select reviewed search/page tools alongside
optional CSV/Excel/JSON files. It still creates only ordinary queued Runs and a
private app-owned workspace. The existing research handoff snapshots complete
bounded observations. An inspection child verifies that JSON input and gates
worktree preparation before local generation/Python. Every stage inherits the
original deadline and Task Stop.

Natural same-data follow-ups derive their actual input IDs from one verified
completed same-conversation result. Captured source JSON is reused as inspected
offline data: original source bytes/lineage and capture time remain; no search or
fetch is replayed. A new question owns a new Task/workspace/deadline. The explicit
refresh action carries the reviewed source selection into a fresh research Task
and preserves the old result and files.

## Reviewed whole-workflow time budget

Agent definitions and disabled proposals allow an explicit 5-second to 4-hour
budget. Existing/default values remain unchanged. Media planning and native
deadline admission share that ceiling; every preparation, generated speech,
segment and composition keeps the original absolute expiry. Resource waiting
consumes the same budget. Replay, native restart or an old media Resume cannot
renew it. Per-command/Python/browser/single-invocation limits, GPU/RAM admission
and process ownership remain independent. Selecting a longer budget grants no
additional tool or filesystem scope. See [budget qualification](plans/long-media-agent-budgets.md).

## Reading selected documents

read_documents is an ordinary agent.step on the existing workflow graph. It has
filesystem_read permission, shares the workflow deadline, verifies selected bytes,
extracts through the fixed bounded CPU helper, records reader started/reaped events
and publishes source-bound text/JSON Artifacts. Stop, deadline, parser failure,
audit failure and worker loss do not leave an unbounded reader running. Subsequent
report/code/data/media preparation checks capture provenance and current originals;
changed or trashed selections fail before model/Python adoption. Pausing a stale
agent always remains available. Historical capture inspection uses saved provenance.
No native Runner protocol, model download or second execution engine is introduced.

## Selected documents from Chat/Work

A data-analysis turn may select documents alongside inspected data files and
reviewed public sources. The controller freezes metadata only; workers check the
current message and original bytes, create the existing private project/worktree,
then execute source → context → local generation → offline Python → inspected
result. Every child remains on the conversation Task with no persistent Agent.
Source permissions and dependency order match the frozen scope. Stop/recovery and
capture reuse follow the existing data/document contracts. Historical follow-ups
consume immutable captured data, without re-fetching or renewing source access.

## Analysis-to-agent preparation

The controller resolves a current explicit reference to a successful analysis,
freezes its definition/source/result snapshot on the new Work request and enqueues
the existing local agent_draft Run. No source tool or Python job is executed during
preparation. The worker verifies the request and source before local inference,
after inference and under the publication Task lock. A restricted identity/schedule
proposal overlays the fixed source definition; only the disabled Agent, definition
Artifact and terminal state publish atomically. Stale source/Stop fails without
creating an Agent or blindly repeating inference. Enabling and executing later uses
the ordinary agent/data graph with a fresh private workspace and new deadline.

The result action submits an ordinary idempotent conversation Work turn with the
exact selected analysis root. Its schedule dialog never enables the agent or
changes the saved conversation mode/model, and preserves the main composer draft.

Selected-input agent creation reuses the existing Agent Factory child. API
normalization captures metadata only and clears one-off data execution. The worker
verifies actual current request and frozen source bytes, performs bounded local
JSON drafting and publishes a disabled definition/artifact atomically with terminal
Run state. Stop/replay and lease recovery stay unchanged. Source tools, Python and
owned workspace creation occur only during later explicit agent activation/run.

Selected document/public drafts choose an allowed data/report/local-code family
inside the existing bounded JSON preparation. The controller creates the normal
disabled AgentSettings; no preliminary source read or workload occurs. After
activation, reports use the ordinary source/report graph without Python/project
setup, while code uses selected source context, owned project/worktree, proposal,
validation and review through existing executors. Output family metadata is only
an inspectable preparation snapshot, not a new execution architecture.

## Wan continuation policy

New capable-Runner video plans freeze `last_frame_v1` and one overlap frame in
their segment timeline. The native worker verifies the owned prior clip, then
conditions on its last decoded RGB frame; a caller cannot choose arbitrary
prefix sizes or supply both a one-frame prefix and a raw checkpoint. Old plans
and their retries/resumes keep cached-latent/seventeen-frame behavior. The plan,
Run parameters and native report expose the actual choice. Unknown internal
strategies fail before native dispatch. See [qualification and scope](plans/wan-continuation-quality.md).

Selected avatar execution reuses whole-recording avatar plans and the existing
Host Runner process manager. Workspace, explicitly selected conversation tools
and reviewed agents resolve one installed definition; publication freezes its
checkpoint and complete engine, while resume/retry retain that original binding.
Native selected-capability queries inspect files and hardware without loading a
model. Initial background hashing reports `checking`; preparation defers the same
Run and retains its Task-wide Stop fence instead of treating that state as a
failed installation. Verified cache reuse preserves file identity, including ctime,
so that polling cannot invalidate the native readiness observation it awaits.


The [conversation controller](plans/react-assistant-controller.md) candidate adds
`waiting_for_tool` as an active durable Run state without a worker lease. A terminal
prerequisite can unblock observation even when it failed, only on edges explicitly
marked `require_success=false`; existing edges still propagate failure. The root
rechecks dynamically published descendants before each inference round. Decisions
are separate Runs so GPU eviction/reload and external-provider recovery retain
their existing ownership contracts. Migration 0045 preserves old-edge semantics.

Resource admission retries use a durable per-Run eligibility time, including
CPU-only RAM waits, rather than immediately cycling through claim/preparation.
Actual owned-stop dependencies keep their existing readiness gate. Transient
SQLite BUSY/LOCKED at the executor boundary retains the durable claim for
recovery; it does not imply a workload failure or permission to replay a provider.
New media admission receipts permit requeue only before any native dispatch,
with unchanged expired ownership proof; later/legacy work remains inspection-only.
See [the contention repair](plans/runtime-sqlite-contention.md) for evidence and
qualification status.

HTTP database dependencies use FastAPI's function scope: the session closes after
response preparation, before response-body delivery. A slow or disconnected
consumer must not retain SQLite's writer reservation. This applies to private,
account-coordination and administrator-inspection sessions. SSE still performs
its own short, authorized batch reads; native file responses retain their
explicit release before delivery. Worker/session lifetimes are unchanged.


### Observed VRAM and waiting budgets (develop follow-up, 2026-11-11)

Verified single-file Q8 GGUF loads compare available VRAM on each selected device
with their fitted weights, KV context, persistent state and CUDA workspace. The
normal desktop allocation is not itself proof of GPU contention: a blanket 90%
free-device requirement could defer an otherwise fitting 9B model forever.
Unknown geometry and complete bundles retain the existing conservative admission;
owned GPU reservations and native startup/OOM validation remain authoritative.
No external process is stopped to satisfy admission.

Worker ticks enforce execution deadlines for queued and waiting-for-tool Runs,
even when prerequisites/backoff prevent claiming and no heartbeat exists. The
bounded sweep rechecks under the Task lock and uses normal audited cancellation,
including shared-runtime protections. Expired instructions are never silently
replayed. Actual deadline cancellation and a newly requested retry remain distinct.
