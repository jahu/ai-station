# Managed inference acceptance re-audit

The audit compares the complete Managed Inference Gateway specification
(SHA-256 `c83fd61c5cbaf97498283949b286374d77588c6d49ae528320174880a5480cfe`)
with MCP base `c1cc7e5e` and gateway merge `1e789f43`. The latter is a
squash merge on `develop`. Source at `master` `931958ec` already declares
0.9.0 and includes MCP. The running workstation preview reported 0.8.1 and
used an MCP preview image when inspected. GitHub's published release list
showed 0.8.1 as latest and no v0.9.0 tag. These three observations describe
separate states. Release creation and workstation changes are outside this audit.

## Findings and remediation

- A06 and A09 failed a newly added regression against the merged gateway.
  Its model registry rejected a second profile for the same GGUF even when
  the two profiles had distinct hardware assignments. Both aliases now stay
  resident on separate selected devices. Requests for a compatible resident
  profile still coalesce. Overlapping allocations still go through the
  ordinary stop, admission and ownership checks. An internal media handoff
  can restore one profile while an independent profile stays resident.
- Section 17's exported configuration set auxiliary deadlines, but had no
  explicit main deadline. The export now sets Hermes's supported per-model
  request and stale-stream values from the alias queue and inference budgets.
  The actual installed Hermes parsed the configuration and resolved a test
  alias's main and compression deadlines to 845 seconds.
- The first repeated A03/A07/A18 attempt discovered another real error.
  Hermes loaded the local model and discovered the MCP tools, then received
  HTTP 400 after its first tool results. The actual request dump shows Hermes
  replaying identical assistant reasoning as both `reasoning` and
  `reasoning_content`. The wire contract now accepts either spelling,
  normalizes them to one bounded field and rejects conflicting values. The
  previously rejected eight-message payload now validates, including five
  tool calls and their results. The complete workflow is being repeated.
- The CUDA adapter previously did not pass the pinned runtime's per-model
  split limit into placement. The adapter now enforces the upstream 16-device
  split limit while the inventory and future-runtime placement remain dynamic.
- The previous aging check did not arbitrate between native tickets and
  first-party Runs. Older eligible work now takes precedence across the same
  runtime after the aging threshold in either direction. A first-party Run
  that is still blocked by dependencies or resource readiness does not
  prevent a compatible gateway request from proceeding.
- Section 19's request history did not distinguish native startup from
  total wait. Settings now includes real load-Run timing for requests that
  observed a load, and places live requests first even when client traffic
  fills the history window.

## Qualification

The original acceptance record and evidence remain in the
[implementation and qualification record](managed-inference-gateway.md).
The repeat audit checks the following evidence sources independently.

| Requirements | Implementation and evidence checked in this audit |
| --- | --- |
| Sections 0–3, 25–27 | Git ancestry, protected integration and release refs, MCP prerequisite and separate raw-inference orchestration boundaries |
| Sections 4, 7–10, 20, A04–A12, A19–A21 | Stable GPU identity, atomic SQLite admission, native slots, stop ownership, same-model disjoint placement and exact handoff restore |
| Sections 5–6, 8, 11, A01, A03, A10–A14, A16–A17 | Alias/revision checks, wire types, context tokenization, genuine SSE and terminal receipts, SDK transport and no automatic substitute |
| Sections 12–14, 18–19, A15, A18 | Typed Unix interface, dedicated hashed credentials, read scope, native receipt checks, no-egress evidence and private ingress rules |
| Sections 15–17, A02, A07, A23–A24 | Installed Hermes configuration parser, main and auxiliary selections, Settings controls, existing MCP workflow, authenticated artifact delivery |
| Sections 22–24, 28, A22 | Test collection, legacy database migrations, desktop package tests, disabled-by-default discovery and user-facing documentation |

A new physical Linux run used two prepared aliases of the installed Qwen
3.5 9B Q6_K file, with 4,096 and 8,192 token contexts and separate stable
GPU reservations. Native containers had no network. The standard OpenAI
SDK received the expected answer from both aliases. Startup and first reply
together took 22.016 s and 11.939 s. Warm concurrent replies took 0.323 s
and 0.332 s. There were two resident runtimes and zero evictions before both
ordinary owned stop Runs succeeded. The test did not use physical Windows,
other GPU vendors or additional GPUs.

The original offline Hermes artifact was re-hashed against the receipt.
The digest and dimensions match A07/A18 in the implementation record.
This verifies the preserved media sample.
