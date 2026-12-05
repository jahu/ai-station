# Managed Inference Gateway and Hermes delivery

The authoritative specification is `/home/jahu/AI_STATION_MANAGED_INFERENCE_GOAL.md`,
SHA-256 `c83fd61c5cbaf97498283949b286374d77588c6d49ae528320174880a5480cfe`.
Read in full on 2026-12-05. Re-read before milestone reviews, after compaction and
before the completion audit. This document tracks evidence. It does not replace
the specification or turn unverified requirements into exclusions.

Base `c1cc7e5e` (`origin/develop`, MCP PR #795). Worktree
`.tools/managed-inference-gateway`, branch `feat/managed-inference-gateway`.
Master contains the MCP promotion `931958ec`. The original checkout has user
changes and stays separate. Do not publish a release or change the shared
installation, existing Hermes profiles/messaging or unrelated services for this goal.

## Initial investigation

- MCP has Streamable HTTP, private Host/Origin checks, hashed one-time account
  integration credentials, scoped capabilities, persistent operations, worker
  revalidation, artifact retrieval and cancellation. The existing external-turn
  policy is the place to tighten local-only inheritance and specialist admission.
  See `docs/mcp.md` and `backend/app/mcp_{http,credentials,operations,turn_policy}.py`.
- Ordinary Chat and assistant decisions select providers through the model registry
  and run through the worker. Conversation history/memory belongs to the account.
  Raw inference must preserve the caller's messages and native tool results
  without entering these conversation or memory pipelines.
- `backend/app/resources.py`, `llama.py`, `runtime_coordination.py` and
  `llama_handoff.py` already arbitrate SQLite live resource keys, model startup
  prerequisites, idle owned eviction and ready/stop/reload. The existing resource
  engine dispatches image, video, audio, music, transcription, avatar, research,
  coding, agents and Studio Runs. No second process may launch a competing model.
- The Runner exposes GPU UUIDs and current indices. Existing exclusive GPU
  reservations are indexed, and native launch maps these to UUIDs. Consequently
  a stable queued device policy needs a verified topology mapping, including at
  native dispatch. Some schemas currently cap GPU list length at 16.
- The CPU adapter has explicit fixed runtime context/cache and a RAM budget.
  Native macOS CPU SDK variants have separate qualified profiles. CUDA, CPU and
  vision have different admission rules. Unknown vendor/runtime support cannot
  be treated as compatible capacity. The current parallel adapter uses layer
  placement, not a generic pooled memory allocator.
- Linux Docker and Windows/WSL package the same control plane. Runner access is
  typed and private; auth, settings, AppShell and desktop packaging are existing
  integration surfaces. No new public listener is necessary.
- Physical preflight on 2026-12-05 found two RTX 3060 devices (12,288 MiB each,
  246/631 MiB used at sample time), 31 GiB system RAM and 19 GiB available.
  This is evidence for the workstation only. Verify availability before each
  physical workload. Hermes Agent v0.23.5 (revision `a428f5344f77`, OpenAI SDK 2.54.0) is installed at
  `~/.local/bin/hermes`. Installed behavior
  must be qualified on a new private profile.
- Official Hermes references: [models](https://hermes-agent.nousresearch.com/docs/user-guide/configuring-models),
  [configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration),
  [MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp),
  [profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles).

## Milestones

| Stage | Intended result | Progress |
|---|---|---|
| M1 Preflight | MCP baseline, dependency and host inventory, verified tools | Base and initial boundaries verified. MCP baseline recorded below. |
| M2 Shared ownership | Stable hardware mapping, common admission/leases, lifecycle, fairness and recovery | Stable CUDA identity, dynamic placement, reserved-device filtering and SQLite slot admission tested. Native completion receipts and one physical CUDA load/reuse/unload verified. Multi-workload and recovery qualification pending. |
| M3 Gateway | Managed definitions, scoped discovery and genuine OpenAI inference/stream/embeddings | Alias administration, scoped discovery and Chat Completions implemented. Real OpenAI SDK cold/warm, streaming and tool round trip passed. Embeddings and broader protocol qualification pending. |
| M4 Security | Transport/auth, privacy, quotas, local-only execution, race and negative tests | Pending. |
| M5 Product UI | Setup/diagnostics and safe Hermes profile export | Pending. |
| M6 Interoperability | SDK, Hermes main/auxiliary profiles, local UI, MCP artifacts and restart | Pending. |
| M7 Qualification | Physical GPU/CPU, contention, full local workflow and strict scoped no-egress | Pending. |
| M8 Review | Packaging, security review/remediation, documentation and complete evidence audit | Pending. |

## Requirements-to-evidence register

No scenario is yet qualified on this branch. Automated simulations, actual
HTTP/SDK transports and real hardware results will be recorded separately.

| Spec | Required evidence | Status |
|---|---|---|
| 0–3, 25–27 | Verified base, shared execution authority, explicit boundaries, milestone audit | Initial base audit above; rest pending |
| 4, 7–10, 20, 22 | Inventory permutations, arbitrary subsets, real occupancy, atomic ownership, fairness, lifecycle and recovery | Pending |
| 5–6, 8, 11 | Durable aliases/revisions, lazy load, strong admission, actual supported wire fields, streaming/tools and honest errors | Pending |
| 12–14, 18–19 | Typed transport, scoped credentials, privacy, strict local routing, bounded requests, diagnostics and no-egress results | Pending |
| 15–17 | Dynamic Settings, local model suitability, tested Hermes configuration, UI and artifact round trip | Pending |
| 23–24, 28 | Upgrade/restart/disabled behavior, documentation, package validation and final deliverables | Pending |

| Scenario | Verification needed |
|---|---|
| A01 | Verified on Linux CUDA: OpenAI SDK discovered unloaded test-local, a worker loaded it on demand, and it returned BINGO. |
| A02 | Installed Hermes on isolated local profile, actual managed model route |
| A03 | Partial: real native add tool round trip through OpenAI SDK, with function executed in the client. Repeat with actual Hermes. |
| A04 | Restricted single device inference → real image → same alias inference |
| A05 | Physical multi-device model and equivalent real tool/media sequence |
| A06 | Disjoint feasible allocations on large/asymmetric inventory; distinguish physical and simulated |
| A07 | Local Hermes UI → MCP chat → durable media → retrieved/renderable artifact → local continuation |
| A08 | Non-preemptible media exhausts capacity; bounded wait/failure without process termination |
| A09 | Reserved resources, priority and aging without starvation |
| A10 | Partial: separate SQLite connections cannot claim one ready runtime simultaneously. Four SDK requests reused one loaded Runtime. Simultaneous cold-start qualification still pending. |
| A11 | Partial: expired/unconfirmed requests retain occupancy. Native streaming emits a completion receipt after confirmed idle; verify real disconnect and recovery. |
| A12 | Queued/loading/partial-stream failures leave no unsafe capacity or false success |
| A13 | Partial: revision conflict and stable alias tested; in-flight frozen snapshot pending. |
| A14 | Unavailable local model fails or waits; no hidden fallback |
| A15 | Partial: independent inference/MCP switches and token types, exact endpoint grants, account isolation, revocation and HTTP Host/Origin checks tested. Resource limits, payload validation and MCP local-only audit pending. |
| A16 | Isolated restart persistence, reconciliation, subsequent on-demand inference |
| A17 | Partial: real OpenAI SDK discovery, non-streaming, streaming usage and native tool round trip. Streaming tool round trip and auxiliary features need physical verification. |
| A18 | Scoped network isolation proof with actual local inference and real MCP media |
| A19 | Qualified CPU/hybrid behavior and explicit unsupported-device errors |
| A20 | Partial simulation: 0/1/2/3/4/8/16/23 devices, uneven capacity, disjoint groups, permutation, stale binding rejected by worker and Runner. Reconciliation of active allocations and mixed workloads pending. |
| A21 | Load/Runner/eviction/worker failure and conservative recovery |
| A22 | Existing behavior and migrations/packaging, disabled gateway regression |
| A23 | Responsive hardware/alias/token/diagnostics Settings and validated configuration export |
| A24 | Hermes auxiliary/compression/vision routing and local admission |

## Validation history

- MCP baseline on the checked-out MCP revision (pytest with `backend`, `host-runner` and `scripts` on `PYTHONPATH`): `backend/tests/test_mcp_credentials.py backend/tests/test_mcp_transport.py backend/tests/test_mcp_loopback.py` → 57 passed, 360 skipped. The skips are excluded configurations in these suites, not real Hermes or hardware evidence.
- `backend/tests/test_resource_topology.py backend/tests/test_llama.py host-runner/tests/test_llama_runtime.py` → 96 passed. Targeted rerun including the two new worker/Runner remapping checks → 15 passed. Ruff and `git diff --check` passed for these files.
- Current CUDA placement sorts by free capacity and stable identity, then scans candidate counts with a monotonic capacity threshold. It picks the smallest group that can fit every equal shard plus per-device overhead, with no subset enumeration. This is a proposal, with existing atomic resource locking and native admission still required. An optional ordered UUID binding is backward compatible with existing load records and checked before new Docker dispatch. Active legacy indexed reservations under topology changes still need reconciliation before gateway activation.

- Migration `0053` stores logical aliases and links existing integration identities to immutable endpoint IDs. Endpoint updates use an expected revision, and archiving keeps the alias reserved. Separate inference tokens (`ais_inf_`) have no MCP tools. MCP tokens cannot access inference. The existing account/password authority, hashed secret handling, rotation and offline recovery are reused. The gateway is disabled by default.
- Registry verification: `backend/tests/test_inference_settings.py backend/tests/test_mcp_credentials.py backend/tests/test_offline_recovery.py` → 76 passed before public discovery; `backend/tests/test_inference_settings.py` → 12 passed including authenticated OpenAI-shaped discovery and private transport checks. These tests use temporary databases and installed-model fixtures, with no inference or downloaded weights.
- Next: use the common SQLite admission transaction for an active request lease, connect it to existing runtime stop/eviction and each first-party managed completion, and verify controlled draining at the typed Runner boundary. Plan actual native tool metadata and token checks using llama.cpp's [server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) plus pinned-runtime behavior. Discovery alone qualifies no model or hardware.

- Migration `0054` adds metadata-only request tickets in the existing SQLite authority. An active or draining ticket blocks first-party claims for the same runtime and idle eviction, and makes desktop updates wait. Tickets expire before admission, and claimed leases retain occupancy until cleanup is confirmed. Alias changes reject waiting requests with a revision conflict, while an active request retains its admitted revision. The separate-connection race test acquires a single runtime slot exactly once.
- `backend/tests/test_inference_admission.py backend/tests/test_llama.py backend/tests/test_inference_settings.py` → 61 passed. `host-runner/tests/test_inference_contract.py` → 21 passed, including tool call history, input limits, verified image decoding and arbitrary path/URL rejection. Ruff check and formatting passed for backend, Runner, scripts and packaging.
- The installed pinned Docker image identifies llama.cpp source `aa39d7a3e145a88202793a89462d65e94a5fc25f`. Its [native server routes](https://github.com/ggml-org/llama.cpp/blob/aa39d7a3e145a88202793a89462d65e94a5fc25f/tools/server/server.cpp) expose a chat input token counting route, and its [server documentation](https://github.com/ggml-org/llama.cpp/blob/aa39d7a3e145a88202793a89462d65e94a5fc25f/tools/server/README.md) defines slot state. Use pinned-runtime counting and confirmed generation completion where these features are supported. This source inspection is not inference qualification.

### First physical CUDA qualification

- Isolated Linux deployment: separate SQLite and data root under a task-owned temporary directory, loopback Uvicorn, independent worker and private Runner Unix socket. Existing installed Qwen3.5 9B Q6_K GGUF and pinned CUDA llama.cpp image, no new model weights. OpenAI Python SDK 2.54.0 in a disposable venv, retries disabled. This run used the actual local services over HTTP, the native runner and Docker.
- Authenticated discovery found the enabled alias before any Runtime existed. Cold completion: 25.876 s end to end, including 25.525 s queue/startup and 0.281 s recorded inference. Result `BINGO`, 21 input and 4 output tokens.
- Warm streaming: 0.205 s to first visible SDK token, 0.502 s end to end. Server measured 0.141 s to first output during inference, 12 output tokens and 0.439 s inference. One owned runtime served all four requests. The client received a native `add` function call, executed it, returned its tool result and received 42.
- Actual single-device VRAM sample during load: 6,893 MiB used versus 567 MiB before the run. The ordinary stop Run succeeded, removed the caller-owned Docker runtime and left zero active resource reservations in the smoke database. Post-test GPU baseline was 547 MiB. This checks one device of a physical two-device host. It does not qualify multi-device inference, Hermes, MCP media, or offline orchestration.
- First smoke attempt was rejected before load by the typed model-inspection permission contract. The verified registry lookup now uses the existing internal `filesystem_read` and `manage_models` operation; the bearer does not receive those permissions. Re-run succeeded.
- Focused validation: native stack and gateway tests → 178 passed. Resource-policy and media/handoff coverage → 65 passed. Stable binding projection and gateway/resource regressions → 68 passed. The repository-wide check is a separate running verification, not a pass.
- Next acceptance work: qualified auxiliary embeddings, endpoint Settings and Hermes profile export, real Hermes with MCP media and local-only enforcement, multi-device contention/disconnect evidence, remaining security and deployment audit.
