# Managed Inference Gateway and Hermes delivery

The authoritative specification is `AI_STATION_MANAGED_INFERENCE_GOAL.md`,
SHA-256 `c83fd61c5cbaf97498283949b286374d77588c6d49ae528320174880a5480cfe`.
Read in full on 2026-12-05 and rechecked on 2026-12-06. Re-read before milestone reviews, after compaction and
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
| M2 Shared ownership | Stable hardware mapping, common admission/leases, lifecycle, fairness and recovery | Stable CUDA identity, dynamic placement, reserved-device filtering and SQLite slot admission tested. Physical CUDA load, eviction, restoration, concurrent scheduler use and streaming recovery confirmed on one and two devices. |
| M3 Gateway | Managed definitions, scoped discovery and genuine OpenAI inference/stream/embeddings | Alias administration, scoped discovery and Chat Completions implemented. Real OpenAI SDK cold/warm, streaming and tool round trip passed. Real registered E5 embeddings passed through the metadata-only Run and its private socket. Actual text, vision and CPU runtime requests qualified. |
| M4 Security | Transport/auth, privacy, quotas, local-only execution, race and negative tests | Independent token scopes, private routing and strict local MCP policy implemented. No-egress Hermes/MCP confirmed. Private ingress and account/resource metadata boundaries reviewed. |
| M5 Product UI | Setup/diagnostics and safe Hermes profile export | Existing Integrations settings now include endpoint setup, dynamic UUID selection, token rotation, SDK probes and separate Hermes profile export. Settings tests passed, including live MCP initialization, discovery and scoped invocation using the actual Settings connection check. |
| M6 Interoperability | SDK, Hermes main/auxiliary profiles, local UI, MCP artifacts and restart | Actual CLI, MCP artifact delivery, local auxiliary vision/compression and isolated control-plane restart passed. |
| M7 Qualification | Physical GPU/CPU, contention, full local workflow and strict scoped no-egress | Offline Hermes workflow passed with actual media and local continuation on CUDA. CPU-only request and restart passed. |
| M8 Review | Packaging, security review/remediation, documentation and complete evidence audit | PR #797 targets `develop`. Reviewed private ingress, quotas, native ownership, account isolation, recovery, storage and packaging. Review fixes cover restored gateway tickets and fair rechecks of unavailable runtimes. |

## Requirements-to-evidence register

Automated simulations, actual HTTP/SDK transports and real hardware results
are recorded separately. Partial or failed checks leave acceptance open.

| Spec | Required evidence | Status |
|---|---|---|
| 0–3, 25–27 | Verified base, shared execution authority, explicit boundaries, milestone audit | MCP base and architecture reviewed in M1–M8. A04–A05 and A07 exercise one shared lifecycle through the gateway and the existing MCP flow. |
| 4, 7–10, 20, 22 | Inventory permutations, arbitrary subsets, real occupancy, atomic ownership, fairness, lifecycle and recovery | A04–A12 and A19–A21. Topology, admission, handoff and Runner suites cover concurrency, changing inventories and failures. CPU and one/two-device physical results below. |
| 5–6, 8, 11 | Durable aliases/revisions, lazy load, strong admission, actual supported wire fields, streaming/tools and honest errors | A01, A03, A10–A14 and A16–A17. Actual SDK and protocol regressions cover the published [compatibility contract](../managed-inference.md). |
| 12–14, 18–19 | Typed transport, scoped credentials, privacy, strict local routing, bounded requests, diagnostics and no-egress results | A15, A18 and A21. Verified disposable private HTTPS from a separate network namespace. Offline Hermes used independent egress restrictions. |
| 15–17 | Dynamic Settings, local model suitability, tested Hermes configuration, UI and artifact round trip | A02, A07 and A23–A24. Tested the installed Hermes CLI, Settings export and probe, native tools, local auxiliary routing and actual media delivery. |
| 23–24, 28 | Upgrade/restart/disabled behavior, documentation, package validation and final deliverables | A16 and A22. Live Linux restart, checked upgrades, disabled gateway behavior, Docker build, [guide](../managed-inference.md) and this evidence register. |

| Scenario | Verification evidence |
|---|---|
| A01 | Verified on Linux CUDA: OpenAI SDK discovered unloaded test-local, a worker loaded it on demand, and it returned BINGO. |
| A02 | Verified with the installed Hermes 0.23.5 in a fresh CLI profile. `custom` used only the scoped managed alias and returned HERMIT with the real local model. |
| A03 | Native add round trip through OpenAI SDK. Actual Hermes invoked MCP chat and status and continued with the local alias. Full artifact-loop verification is tracked under A07. |
| A04 | Verified with one visible RTX 3060: actual managed completions → owned runtime stop → real Juggernaut XL PNG → same alias reload and local continuation. |
| A05 | Verified: a 65,536-token Qwen 27B IQ2_XS served across two RTX 3060s, was evicted for photo generation and restored on the same alias. |
| A06 | Simulation covers nonpooled asymmetry, disjoint feasible groups and runtime split limits in `test_resource_topology`. Physical one/two-device results recorded below. |
| A07 | Verified using the installed Hermes local CLI. Existing MCP chat invoked the controller, produced the real image, retrieved it with `get_artifact` and continued inference. Authenticated binary download verified dimensions and digest. |
| A08 | Controlled occupied-device HTTP test confirms a bounded 503 queue timeout, running media and its reservations untouched. Real single-device media contention also queued gateway work and resumed. |
| A09 | Verified a managed inference on a reserved physical GPU while a real photo operation finished on another GPU. Tests cover overlap and priority/aging. Warm residency remains reclaimable. |
| A10 | Both the controlled integration and the actual OpenAI SDK cold load produced a single owned runtime startup. A separate-connection test also enforces one ready slot. |
| A11 | Actual SDK disconnected after its first streamed text. The ticket first stayed draining and held its native slot, scheduler proof moved it to canceled, then the same dual-CUDA runtime served another client request. |
| A12 | Actual caller disconnected while queued during cold startup and its peer obtained the same load. A simulated partial stream requires an error frame, no replay, no successful terminator and a draining slot until proof. |
| A13 | Automated: stable alias, conflict for a queued old revision and active lease preservation. The gateway also rechecks the inspected model source on both sides of Runner polling. |
| A14 | Queued requests surface bounded wait or source/placement error. Failed startup and model mutations are tested through the same load prerequisites. Local strict profiles have no fallback route. |
| A15 | Independent token families, allowlisted alias authorization, account scope, revocation, strict MCP overrides, Host/Origin, bounded input and redaction tested. Offline routing exercised in a disconnected compartment. |
| A16 | Verified isolated API process restart: the original token and alias still discovered and loaded the CPU model. Automated recovery also holds a draining slot across a SQLite reopen until the Runner proves it finished. |
| A17 | Real standard SDK discovery, streaming and non-streaming text, native streamed tool arguments and continuation, structured output, reasoning and CPU embedding usage all passed. |
| A18 | Verified in the scoped offline dual-device run. External TCP was unreachable, Hermes exit 0, real MCP media and local continuation. |
| A19 | Physical Linux CPU-only visibility test passed with the prepared profile, 9,676 MiB RAM reservation and no CUDA device. Hybrid is not an implemented profile. |
| A20 | Simulation covers 0/1/2/3/4/8/16/23 devices, uneven capacity, disjoint group selection, permutations, loss, re-enumeration and the projection of active ownership onto remapped indices. |
| A21 | Runner unavailability, false-idle denial, worker crash, duplicate preparation and startup failures covered by `test_inference_admission`, `test_llama_runtime` and `test_llama_handoff`. |
| A22 | Existing MCP and desktop legacy-upgrade rechecks, frontend suites, Compose and Docker builds passed. Linux exercised live. Windows/WSL package and storage tests ran without a physical Windows machine. |
| A23 | Dynamic device selection and profile export tested in `InferenceSettings.test`. The real MCP initialize/list/invoke sequence passed through the Settings probe. |
| A24 | Verified installed Hermes auxiliary client used independently granted `local-compression` and `local-vision` aliases in the egress-isolated deployment. |

## Validation history

- MCP baseline on the checked-out MCP revision (pytest with `backend`, `host-runner` and `scripts` on `PYTHONPATH`): `backend/tests/test_mcp_credentials.py backend/tests/test_mcp_transport.py backend/tests/test_mcp_loopback.py` → 57 passed, 360 skipped with the reused Python environment missing optional MCP transport dependencies. Re-test using the pinned `mcp==2.3.0` or the normal Docker image.
- `backend/tests/test_resource_topology.py backend/tests/test_llama.py host-runner/tests/test_llama_runtime.py` → 96 passed. Targeted rerun including the two new worker/Runner remapping checks → 15 passed. Ruff and `git diff --check` passed for these files.
- Current CUDA placement sorts by free capacity and stable identity, then scans candidate counts with a monotonic capacity threshold. It picks the smallest group that can fit every equal shard plus per-device overhead, with no subset enumeration. This is a proposal, with existing atomic resource locking and native admission still required. An optional ordered UUID binding is backward compatible with existing load records and checked before new Docker dispatch. Workers project a verified active UUID binding onto both its original resource key and the current index before competing allocation. Old records with no UUID cannot establish new physical identity by themselves.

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


### Hermes and deployment follow-up

- Installed Hermes 0.23.5 ran a separate scratch profile, with streaming,
  fallback providers disabled, main and text auxiliary routes configured for the
  managed URL. Its client rejected 8,192 tokens because it enforces a 64,000-token
  minimum. A real 65,536-token Q8 KV profile returned `HERMIT` through this route.
  The physical cold SDK request on that larger context took 35.826 s, with a
  0.224 s warm first token and 0.516 s total. The ordinary owned stop succeeded.
- Actual Hermes CLI with the locked MCP dependencies invoked existing `chat`,
  `get_status` and `wait_for_result` with the strict token. The first attempt
  terminated at the existing planner: it chose `image.describe` without an image,
  then produced a truncated decision on repair. No image was created; a textual
  success claim is excluded from evidence. The planner no longer advertises
  image inspection without an eligible image. Repeat the real run through
  rendering, retrieval and local continuation before qualifying A04/A07.
- The Docker multi-stage build and production Compose configuration passed with
  an isolated QA image. Installed Hermes and its SDK also start inside a
  `--network none` QA container using read-only dependency mounts and a fresh
  scratch profile. This checks portable execution. Offline inference and media
  qualification are still separate from this startup check.


### Media, isolation and failure remediation

- Restricted host inventory, real CUDA: the previous owned Qwen 9B runtime
  stopped in 6.804 s, Juggernaut XL rendered a 512×512 8-step image in 48.977 s,
  and the same alias loaded again in 49.746 s. Hermes received artifact
  `ed4e908d-0f37-4d88-b7de-0a88435ffb88` with PNG size 326,370 bytes and SHA-256
  `ba82ad827f67814b51a7b65e45cac99d1bdd63af6a7cdf42b5c0eacfc91ea79b`. The API log
  records a successful local Chat Completion after `get_artifact`. The controller
  kept proposing extra inspections after its image completed, so the first
  harness used a verified test-only cleanup after its ordinary stop returned
  busy. The planner now omits inspection when all outcomes were met.
- Scoped offline attempt used a control plane, worker and isolated Hermes CLI
  in `docker run --network none`, with only loopback for their HTTP clients.
  The native Runner and its photo child inherited a seccomp filter denying
  network socket families. The llama.cpp runtime independently used Docker
  network none. A scope-local outbound TCP probe returned `ENETUNREACH` and the
  Runner could not open `AF_INET`. Hermes identified a real 512×512, 293,942-byte
  PNG through MCP `get_artifact` and made a subsequent successful local
  completion. The local MCP operation reached `succeeded` in 100.340 s. The
  unrelated model-catalog lookup could not resolve external DNS. The Hermes
  CLI hit its ten-turn budget at exit, so the probe's final success assertion
  and independent HTTP download did not run. The ordinary runtime stop passed.
- Physical dual device: Qwen3.8 27B RVN IQ2_XS was selected because its verified
  65,536-token Q8 context fits the two real devices, whereas the larger Q4
  candidate exceeds the conservative per-device budget at that context. The
  endpoint automatically selected both UUIDs. Observed used VRAM while serving
  was about 6,600 and 6,344 MiB, versus 246 and 550 MiB before the run. Cold SDK
  latency in two runs was 27.538 and 14.189 s. Warm first output was 0.378 and
  0.358 s. Both returned native tool calls and resumed after the client sent
  the result. A physically disconnected stream went from `draining` to
  `canceled`; the same runtime then answered another request. A first Hermes
  media attempt with this model hit a deliberately low 256-output alias limit
  after Hermes tried to repair truncated tool JSON. Retrying with a 4,096 cap
  exercises the actual media path and keeps the gateway's limits explicit.
- Installing the ad hoc MCP overlay pulled newer Starlette/AnyIO than Docker's
  lock. On that overlay both the baseline `c1cc7e5e` and the feature exposed a
  duplicate file-response disconnect consumer. One receive owner resolves it.
  All six focused interruption/resume permutations passed. Upgrade fixtures
  now compare normal startup against the actual migration head while still
  explicitly downgrading to 0050 for the in-flight legacy case.
- Fresh targeted migration, admission, embedding, HTTP, topology and Runner
  contract check: 47 passed. Frontend lint (six existing warnings), TypeScript,
  production build and two focused Settings tests passed. Production and dev
  Compose config validated. The earlier broad suite was started before the
  strict-local ORM migration and stopped after moving 19% through the suite;
  2,296 passed and the one migration mismatch came from importing the old ORM
  before a schema file was added. The exact modern migration check passed
  on re-run. The subsequent complete relevant MCP, frontend and packaging suites passed.


### Confirmed offline, auxiliary and CPU acceptance

- Dual-GPU offline end-to-end, Hermes v0.23.5, OpenAI SDK 2.54.0. The CLI
  exited 0 after `get_artifact` and a later successful completion on the same
  alias. The original managed runtime stopped in 1.045 s, Juggernaut XL rendered
  in 25.826 s, and the same alias loaded again across both GPU UUIDs in 20.205 s.
  The MCP Run reached `succeeded` in 128.466 s. A scoped bearer GET downloaded the
  307,784-byte 512×512 PNG. Header, dimensions and digest matched artifact
  `f67b8510-1ae4-4d36-8382-0a20a817b40b`, SHA-256
  `1c0629035aedd4520ae5ac9c8778f399afaa1b04924c0b09cd59b1d49fcad042`.
  The container had only loopback, and the native Runner and its child still
  used the seccomp egress restriction. Ordinary owned runtime stop succeeded.
- In a separate no-egress deployment, the installed Hermes auxiliary client
  read the scratch profile and called `compression` and `vision` without any
  supplied provider override. `local-compression` summarized a known short
  input in 22.364 s end to end including a 20.539 s queue/load; `local-vision`
  identified a generated red PNG in 18.930 s end to end including an 18.425 s
  queue/load. The actual gateway recorded 30 input and 15 output tokens on the
  compression alias, and 38 input and 2 output tokens on the vision alias.
  Both requests used the actual Qwen 9B and the existing compatible projector
  where selected. This directly exercises Hermes's auxiliary provider calls,
  rather than filling an entire conversation to trigger implicit compression.
- Actual CPU-only visibility with the pinned Linux CPU image, Qwen3.5 9B Q6_K
  prepared as an isolated immutable app-owned file, 4,096 context and Q8 KV.
  The real SDK returned `BINGO` in 17.535 s including cold admission and loading
  (21 input, 4 output tokens). Runtime recorded no GPUs and a 9,676 MiB memory
  reservation. The original GPU usage stayed at its desktop baseline. After
  an ordinary stop and an isolated API restart, the original token and alias
  still discovered and reloaded the model, returning 42. The teardown checked
  the owned runtime ID and mount before removing it. The original GGUF remained
  read-only to the test and the disposable QA copy is eligible for cleanup.
- With the MCP disconnect consumer fixed and upgrade test bound to the Alembic
  head, the nine interruption/resume and old-schema in-flight migration cases
  passed. The focused disconnect, incomplete stream and database-reopen checks
  passed (11 tests before the concurrent-cold fixture was added).


### Regression and cleanup record

- The actual OpenAI 2.54 SDK received two identical normalized 384-dimensional
  base64 vectors plus real tokenizer usage (28 input tokens) from the pinned
  registered E5 F32 encoder over `/v1/embeddings` in 5.512 s. The offline Docker
  worker used the existing owned CPU encoder and RAM accounting. Its Task had
  an empty prompt, the ticket contained only metadata, and the request socket
  was removed. The reference checkpoint and tokenizer were SHA-verified.
- The Settings MCP probe ran its real browser request sequence against the
  isolated Docker API. It initialized the session, discovered `chat`, and
  invoked `get_capabilities` with the test's strict local bearer. No generation
  or public network listener was required by the probe.
- The final Docker image served the private HTTPS origin on a disposable
  internal Docker network with a DNS-matching temporary certificate. A second
  container used a separate network namespace and certificate verification:
  scoped inference discovery and MCP initialization returned 200, missing
  inference credentials returned 401, and plaintext with a spoofed HTTPS
  forwarding header returned 403. No ports were published, and the test
  certificate, copied database, network and credentials were disposable.
  This qualifies private HTTPS transport between network peers on Linux.
  Actual access from a physical LAN device and live Tailscale were outside
  this isolated test.
- The targeted current-head Python regression set covering the gateway,
  native runner, topology, CPU, media wait/handoff, account coordination,
  restore and assistant action contracts passed 248 cases. The desktop upgrade
  suite initially expected identical table sets to pre-0053 backups. Its strict
  comparisons now also require the four specifically expected empty tables,
  and the five affected migration/publication cases passed. The frontend
  regression passed 1,305 tests after a transient invalid inference-settings
  response was contained to its own panel. The subsequent six focused
  Settings/protocol tests and production build passed.
- Removed the 7.36 GB isolated CPU checkpoint copy after verifying a valid
  restart, detached containers and no live file references. Reviewed artifacts,
  model digests and timings are recorded here. Workstation storage housekeeping
  also reclaimed 39.96 GB of three standalone Windows QA disks and 5.95 GB
  of obsolete npm trees. The existing base Windows fixture, release build
  diagnostics, user data and configured local model roots were kept.


### Final physical protocol checks

- A managed caller canceled during cold startup. Its ticket reached `canceled`
  and the concurrent OpenAI SDK client reused the one owned native startup.
  The same SDK assembled eight actual streaming tool-argument fragments,
  executed add locally, supplied the real function result with the original
  call ID, and got 42. A separate JSON-schema response parsed to `{"answer": 6}`.
  This ran under the same scoped network isolation and ordinary stop succeeded.
- Under a reservation for one dynamically discovered GPU, the real CUDA
  Qwen 9B responded while the real Juggernaut XL workflow used the other GPU.
  The inference runtime loaded once with no eviction. Photo generation
  completed in 31.734 s from queue observation, producing a 302,820-byte PNG.
  `minimal` also produced a native separate reasoning delta and the known
  answer. The physical run observed 237 characters of reasoning deltas without
  saving their text in inference diagnostics.


### Final local checks and review fixes

The separate [acceptance re-audit](managed-inference-acceptance-audit.md)
records follow-up findings, corrections and repeat qualification.

| Check | Result |
|---|---|
| `pytest -n 4 backend/tests/test_mcp_credentials.py backend/tests/test_mcp_transport.py backend/tests/test_mcp_loopback.py backend/tests/test_mcp_operations.py backend/tests/test_mcp_local_inference.py` | 449 passed, 18 opt-in skips |
| Gateway, topology, shared runtime, CPU, media admission, ownership and recovery suites | 248 passed. Follow-up protocol and security suites passed 50 and 47 cases. |
| Desktop upgrade, update authority, Windows package/offer and storage | 116 passed |
| Frontend formatting, lint, typecheck, complete tests and production build | 203 test files, 1,306 passing tests. Existing fast refresh and bundle-size warnings. |
| Ruff checks, formatting and default/dev Compose validation | Passed |
| Normal Docker image build with locked dependencies | Passed |

- The review found two restoration edge cases. A restored database now marks
  unfinished inference tickets as failed and retains terminal history. This
  prevents a resurrected lease from permanently blocking updates on a restored
  station. The recovery scheduler rotates uninspectable receipts within its
  bounded inspection budget, so a newer verifiable slot can still settle.
- Physical coverage is Ubuntu Linux on this workstation. The evidence includes
  native CPU-only visibility, restricted single-CUDA visibility, physical dual
  CUDA, and isolated network paths. Windows/WSL package and migration contracts
  ran as repository tests. Larger, asymmetric and reordered device inventories
  were simulated. See the [API and setup guide](../managed-inference.md).
