# Localune Search

Leave **Web search** on for a public question. The assistant chooses whether it needs sources. While searching, the chat shows the public query. Open **Task activity** to inspect the step, the number of sources and how many pages were read. Source cards distinguish search snippets from page excerpts. Available thumbnails represent the linked page and do not establish anyone’s identity.

In **Search options**, enter an exact query to control the terms or use `site:example.org annual report` to restrict the host. Clear **Read matching pages and include image previews** to use snippets only. Switch Web off before sending sensitive information.

## What goes online

The bundled SearXNG service sends short public queries to external engines. Its default general profile includes DuckDuckGo, Bing, Bing News, Yandex and Wikipedia. A separate account or paid API key is not required for this profile. Individual engines may throttle, challenge or decline requests. Operators can review and change the list in `config/search/settings.yml` and recreate the search service. With page reading on, matched publishers may also receive anonymous HTTPS requests. Only use Web for public information.

## Evidence and routing

With Web and memory enabled, Chat can include relevant saved details in searches by default. For example, a local model can use your saved city to look up tomorrow's forecast. The words in the query leave your computer. Turn on **Memory → Ask before using memories in web searches** to see a proposed query first. Select **Search once** to send that text. Ignore the proposal or enter a different request to avoid sending it. This setting applies to your account, including existing chats.

Turning memory off for a conversation stops personal recall there. Words you type in that chat can still be searched when Web is on. A short side conversation can leave a question open for up to six user turns. Turning Web off, adding an attachment or running another tool ends this carryover.

During page reading, the assistant can find a dated entry below an introduction. When the evidence selection specifies a requested day, a missing or conflicting reported date prevents that passage from supporting an answer.

- For a plain managed-model turn the compact decision can propose a single public lookup using words from recent user instructions and enabled, scoped recall. A non-verbatim query gets one extraction retry. If the retry is invalid the assistant asks for public search terms. Other ambiguous decisions use normal planning. ReAct can refine a query or read a selected source for complex work. The controller enforces the original outcome and tool permissions.
- The worker considers up to 60 returned candidates. It checks URL safety, the requested site, term coverage, publisher and upstream rank, removes duplicate hosts and excerpts and keeps at most five results. It never guesses a domain from the user's words. Localune does not maintain a web index.
- With page reads enabled the worker tries the first three matching pages. A denied or slow read can leave a source as a snippet. Preview images are re-encoded locally and excluded from model observations.
- For a compact lookup, the model selects a short supporting passage before streaming. The controller checks that the quote occurs in a returned excerpt and binds it to the original URL. The final model receives that passage, while the other hits remain visible for comparison. Matching a quotation checks its provenance. It cannot guarantee that the model interpreted it correctly.
- When an automatic compact search succeeds without matching sources, the local model can correct spelling or translate the public terms once. It sees only the query already sent. The second search has its own activity entry, keeps the same network scope and must provide its own supporting passage. An unchanged query, a provider outage or an invalid quotation cannot trigger another search. Explicit queries are never rewritten. For text-only web research the answer uses the original user request instead of a planner-supplied conclusion.
- If a text lookup has only search observations and no returned source aliases, the controller asks for context before a factual answer. A search-only ReAct turn stops after two empty searches. Ranking cannot guarantee factual accuracy. A model can still misjudge the need for research, miss a source or misread a result. Verify the supporting links for consequential claims.
- The interactive client sends `web_search.enabled` with `discovery` set to `engines` or `snippets`. Older Web-enabled clients without the field can use the compact lookup in snippet mode. Refresh clients still sending the retired `local` mode. That grant never sends a query to an external search engine.

## Configured provider and legacy Chat

Web search starts enabled in the unified assistant. The switch saves the current account’s preference across conversations and devices; turning it off keeps it off. This does not force a search for every instruction: known non-research actions retain their existing routing and permissions. Each request still records its own search selection and network permission; API requests that omit search remain offline. It runs in the existing worker before local inference and records its query, results, timestamps and failures as Run events plus a JSON artifact. A visible Sources panel links the actual retrieved results independently of model-generated citations. The Search the web toggle is a keyboard sequence with a unique Search name; Space or Enter selects it and does not send. There is no inspectable search-toggle Run. Arrow keys, Home and End move through those cards; Enter opens the selected public URL. This is search, not browser automation. Regeneration reuses the user's explicit search intent. Cancellation closes the search request; an unavailable search service fails the Run rather than pretending the answer is current.

An explicit Search query is used exactly as entered, without history. Otherwise, a follow-up is resolved by the selected permission-bound model using at most six recent ordinary text messages (1200 characters each), before contacting a search engine. Only the resulting short query leaves for search; the full conversation, system prompt, pinned memory, summaries and attachment bodies are excluded. Replies based on private attachments, memory, summaries or other executors are excluded from query context. The actual query and original follow-up are recorded separately in source details. A failed or canceled topic resolution never searches the ambiguous raw instruction. Long messages use a bounded 4000-character question draft rather than imposing the search query limit on Chat. Queries are bounded. Retrieved titles/snippets are untrusted reference data, cannot grant tools/permissions, and are passed to the local model with citation instructions. The tool searches; it does not fetch arbitrary result pages, execute scripts or perform browser automation.

A private SearXNG container provides the JSON search API without account credentials. It has no host ports, host resources or Docker socket. Chat and agent search run from the control plane. Local coding search runs from the Host Runner only when `AI_STATION_WEB_SEARCH_URL` is set to an operator-configured reachable endpoint; the default Compose service remains unpublished, so runner-side search is off unless that setting is provided. Its image is pinned, capabilities dropped and filesystem read-only, with temporary cache and an ephemeral signing secret. No Redis/Valkey is required with the limiter disabled. Only the worker contacts the fixed operator-configured search endpoint. Result links permit HTTP(S) public hosts only; no automatic page fetching occurs.

References: [SearXNG Search API](https://docs.searxng.org/dev/search_api.html), [server configuration](https://docs.searxng.org/admin/settings/settings_server.html), [container installation](https://docs.searxng.org/admin/installation-docker.html). Search engines can throttle requests; such failures remain visible. Normal tests use fake HTTP results and never access the internet.

The bundled profile uses the same pinned search service for legacy and agent queries. General engines are listed above. Image search retains its separate configured engines.

Results are checked against query terms, ranked before the five-source limit and
multi-topic queries reject matches to just one generic word. This is a lexical
relevance check, not verification of the truth or completeness of article text.
If a Chat search returns no usable sources, the selected, permission-bound model
may rewrite only the explicitly approved query once into concise search keywords.
This empty-result rewrite receives no history, memory, attachments or source instructions; it
has a 30-second/256-token/300-character bound and cannot call tools. The original
query and actual retry are recorded in events, the artifact and source details.
No final factual completion runs if relevant sources are still missing. Stop
closes both search and rewrite inference; there is no background retry loop.
Search-informed image briefs keep their separately reviewed short query.
The operator-configured `AI_STATION_WEB_SEARCH_URL` override remains supported.

## Verification

On 2026-09-29, a real Chromium submission in an isolated database dispatched an Assistant Run and Chat Run, searched public llama.cpp documentation through SearXNG and streamed a Polish response from the workstation's managed 27B Q4 llama.cpp model. Five actual source cards persisted after refresh; desktop and mobile layouts passed browser checks. Run `2088778e-6f73-4cec-98f9-9d3a63348602` belongs to that isolated smoke database, not production history. The model was loaded beforehand using its existing two-GPU preset through a normal AI Station Run; no models were downloaded or external runtimes reconfigured.

The exact Compose search service passed startup and health checks as an isolated project and was removed afterward. Automated tests use mock HTTP and model providers and cover opt-in behavior, regeneration, source artifacts, cancellation, missing permissions, malformed/oversized responses, redirects, unsafe links and complete engine failure. Search result snippets can be incomplete; source cards identify what was actually retrieved, independently of the model's prose.

Agents can also select this tool with a mandatory, separately reviewed public query. Manual and scheduled Runs share the search permission, cancellation, events and source artifact contracts. See [agent research](agents.md#scheduled-internet-research). Fetching full pages is a separate [reviewed HTTP GET tool](agents.md#reviewed-public-http-fetch); search still does not open result URLs.

## Search-informed image generation

In the Platform assistant, **Auto** and **Generate image** can use **Search the
web**. Enter a short **Search query** for the subject or company and describe the
visual result in Message. The switch no longer forces an explicit image request
into a text-only conversation. Polish “Stwórz obraz…” and English “Create an
image…” are deterministic image intents.

The assistant queues a normal Chat Run for bounded search and a visual brief using
the selected model. Only the reviewed query leaves for search; that brief uses
the current instruction, without unrelated history, memories or summaries.
Actual source cards and the JSON search artifact remain inspectable. Snippets
are untrusted references, never tool grants or a claim that pages were opened.
A successful nonempty brief of at most 4000 characters atomically publishes the
image Run in the same Task. That Run gets its ordinary media permissions and
fresh GPU reservation, without network permission. The Library image retains the
research Run and source artifact ids; optional Upscale follows the existing chain.

Failed search, empty usable sources, failed or oversized inference, cancellation
and uncertain worker completion do not publish an image. Restart does not replay
a completed brief. Search combined with another Auto-routed action asks for a
separate research turn or disabling search, instead of silently changing intent
or ignoring the selected tool. Explicit incompatible action/media combinations
remain rejected before enqueueing. Normal verification uses fake search, model
and native jobs; real search-informed generation is recorded separately when run.

## Automatic query preparation (0.1 candidate)

An ordinary automatic search using the selected Chat model prepares a concise query
before the first search request, including the first message in a conversation.
It reuses the selected, admitted model with tools disabled, JSON output, a
256-token budget and a 30-second preparation deadline. The preparation prompt
contains the question and the existing bounded ordinary-text history; it does
not inherit the conversation system prompt, attached file bodies, pinned memory
or summary contents. A reported death or other claim is treated as something to
verify, rather than an established fact.

Preparation, the effective query and model identity are recorded on the ordinary
Chat Run. The search JSON artifact, saved message and Sources panel retain the
actual query, original question and preparation model/location. Failed, invalid
or canceled preparation never falls back to sending the raw question or
generating a factual answer. Stop closes the preparation stream. The existing
one-attempt empty-result refinement remains bounded and auditable.

A manually entered query retains its existing reviewed search/refinement path.
Reviewed agent queries, image-research briefs and explicit page reading keep
their existing scopes. This increment adds no hidden model load or automatic
external provider choice. When the user explicitly selects an external Chat
provider, preparation uses that same model and requires the Run's `external_ai`
permission; both the events and Sources panel mark it external. This avoids an
additional model/server setting or loading a hidden planner. Existing
permission-bound follow-up resolution is preserved. Tests use synthetic
model/search output. Real-model relevance qualification is recorded below.

## Real search-informed image acceptance

On 2026-10-14 the deployed Assistant completed public search → a visual brief
from the owned local 27B llama.cpp model → prompt-only Qwen generation. The
model was loaded using its saved two-GPU, 131072-context q8_0 preset; this brief
did not exercise the full context length. Five actual source cards and a
832×1216 Library image persisted in the conversation. The prompt-only output
was visually inspected: an empty forest, without the earlier unrequested
portrait. The original photo pipeline's SHA256 remained unchanged. Model and
media reservations were released. Real desktop/mobile browser checks displayed
the source cards and loaded image without JavaScript errors or horizontal
overflow. Image generation took about 361 seconds.

## Follow-up regression (2026-10-15)

Conversation `a1b746f7-c9a7-4104-b5ba-fbec094fcbb1` exposed an additional
failure: the raw follow-up “masz teraz dostep do neta, nie pierdol i sprawdz”
was searched without its actor subject. Downdetector passed the lexical filter
through incidental terms, preventing empty-result refinement. Automatic follow-up
queries now resolve their subject before retrieval, even when the raw instruction
would return results. Exact manually entered queries retain their explicit scope.
Topic resolution shares the existing provider permission, bounded generation,
Stop and audited events; no extra tool, full-page fetching or model fact trust is
introduced. Earlier model assertions are expressly unverified query context.

## Selected-model search qualification (2026-10-30)

The deployed development build completed the original ambiguous actor-question
regression and a subject-free follow-up through the real unified assistant,
ordinary worker, owned RVN 27B Q4 llama.cpp model and configured SearXNG search.
Each Chat child recorded tools-free preparation with the selected local model,
the effective query, five actual subject-specific sources and the final saved
answer. Every returned title identified the subject or show; neither attempt
returned the earlier dictionary/ranking or Downdetector results. The follow-up
query explicitly recovered the actor’s name from bounded conversation context.
This establishes relevance for those two regression cases, not independent
verification of article claims or a guarantee for every future search.

The model used the two discovered GPUs, Q8 cache and a 4096-token allocation for
these short questions. The QA-owned instance was stopped afterward; temporary
verification devices were revoked and no existing owner device or credentials
were changed. Private evidence: `data/acceptance/search-preparation-20261030/`.

## Contextual search necessity — observed regression

The real Windows first-result test on 2026-11-01 sent
`Reply with exactly WINDOWS_MODEL_OK.` with Web available by default. The selected
local 4B model correctly returned the literal answer, but automatic query
preparation first turned that instruction into `windows model ok` and retrieved
five unrelated computer-model pages. Saved message metadata, the search artifact
and the actual browser capture establish this failure; it is not inferred from a
mock. Evidence: `data/acceptance/windows-native-qualification-20261031/`, result
072. Existing actor/follow-up relevance qualification does not cover necessity.

**Deployed policy (PR #554):** distinguish permission to search from a request that
needs search. New automatic/contextual turns ask the same admitted model
for a bounded, tools-free structured decision: search with a concise public
query, or continue without retrieval. Literal replies, greetings, transformations
of supplied text and other self-contained requests should not acquire sources.
Factual requests needing retrieval and subject-dependent follow-ups keep their
existing bounded, privacy-filtered context. An explicit Search query still
searches; Web off must invoke neither the planner nor the network.

The new user-message metadata and Run snapshots freeze
`web_search_plan_version=2`, without changing canonical client-request receipts
or reinterpreting old saved/retried Runs. Legacy snapshots keep their original
query-only schema and preparation template. A no-search
decision emits an inspectable skip event and continues ordinary completion with
the original messages: no search request, source cards, search artifact or claim
that retrieval happened. Invalid/canceled preparation must not silently send raw
private instructions or bypass the existing factual-search failure policy.
Selected provider/model, external-AI grants, deadlines, cancellation and account
isolation stay unchanged; no planner runtime or shell surface is added. The Web
control explains that availability is optional research; its switch, preference,
keyboard behavior and explicit Search query are retained.

Verification must cover both branches, a literal containing an apparent search
keyword, greetings and supplied-text transformations, a genuine search and its
subject-free follow-up, explicit queries, Web off, invalid output, Stop, external
permission, legacy Run/retry identity and cross-account boundaries. Use fake
model/network calls for normal tests; then exercise one actual compiled
API/worker flow and a bounded selected-model smoke test. PR #554 was reviewed and squash-merged into `develop`, then deployed with the
qualified application image. The rollout verified preservation of database
content, accounts, configured engines, loaded-model identities and LAN/private
access; the native Runner was not restarted. Actual production desktop/mobile
controls and source hashes passed, and the temporary verification device was
revoked. Detailed checks and remaining operator acceptance follow below.

The actual same verified 4B Q4_K_M weights passed four isolated API/engine cases
on CPU: a literal containing `WINDOWS_MODEL_OK`, a Polish greeting, an explicit
Python documentation search and a subject-free Polish follow-up about activating
that environment on Windows. The first two made no search and returned no source
cards/artifact. The latter two used the real pinned SearXNG service, recovered
the Python subject and returned five relevant results each, including official
Python documentation. Search-engine availability/ranking is not guaranteed for
future queries. The temporary CPU/search containers were stopped afterward;
production and original model files were unchanged. This source-level real-model
proof does not substitute for the compiled API/separate-worker/browser gate.
Private evidence: `real-search-necessity.private.json` in the Windows
qualification directory referenced above.

The separately built application image also passed a disposable accounts API,
separate worker and deterministic fake-provider/search flow. It verified the
literal skip, factual retrieval, normal fake-executor completion/SSE and another
account's denial. Actual compiled desktop/mobile browsers showed the literal
reply without Sources, the researched reply with Sources, no page errors and no
mobile horizontal overflow. Application Python and compiled frontend hashes
matched the reviewed source inputs. An initial fixture used GET instead of the
actual form-encoded POST search protocol; its failed synthetic Run was retained
and explicitly regenerated after correcting only the fixture. This is separate
from the real-model/public-search evidence above. Operator case WEB-008 is in
catalog version 35; operator answers remain untested.

Local final validation used the complete 6,461-case Python collection: 6,443
passed, nine skipped and nine failed. All nine failures were diagnosed as stale
test fixtures: two migration cases and maintenance pinned the former `0041`
head, while six GPU-queue cases lacked the newer typed image-capability preflight
and contacted the deliberately absent test socket. The tests now check the
actual Alembic head and supply only the expected external-image capability
response; real queue, process-ownership and foreign-key assertions remain.
All 27 cases in those three complete families then passed. Together with the
unchanged passing full-suite cases, this is the documented equivalent local
validation; it is **not** a claim that the original `check.sh` invocation exited
successfully. Ruff/format passed over all 943 Python files. No application
source changed during these fixture corrections; the previously qualified
compiled image still matches application/frontend inputs.

After completed qualification, the three exact stopped QA containers and the
separate 2,497,281,312-byte host-side weight copy were removed. The Windows guest
was shut down normally; its installed disk, current private installer and compact
proof remain for the outstanding Windows gates. Production models/data and
shared Docker images were preserved. Private cleanup receipt:
`completed-search-fixture-cleanup.private.json` in the same evidence directory.
