# Localune Search

In an ordinary **Auto** conversation, turn **Web search** on and ask a question. The interactive assistant can look up a named person, check a previous answer or read a public site. Open **Search options** to enter an exact query. Use `site:example.org annual report` to focus discovery on one publisher. Source cards stay visible below the answer when task activity collapses. They show links, excerpts and available page previews. A thumbnail represents a page and does not establish a person's identity.

## What goes online

Localune reads public sites directly. DNS sees candidate hostnames derived from search terms and publishers see anonymous HTTPS requests from your network. Use public search terms only. Disable Web for a private conversation. The search service fallback is optional. When selected, the worker can send the short public query to the configured endpoint if direct discovery lacks a close match. A site filter keeps discovery on that site. Image search, agent runs and legacy API clients have separate contracts below.

## How discovery works

- The interactive client sends `web_search.enabled` and `discovery` set to `local` or `hybrid`. Only the assistant's validated `web.search` child may use the added scope. Older requests omit it. Web availability alone does not force every message to search.
- For a simple public question the managed model can select a short lookup drawn from the user's words. One successful search observation allows the normal answer to stream without another tool-selection round. Complex requests still use full planning.
- The worker considers direct domain names, likely .com, .pl, .org and agency .gov roots, technology domains for single terms, and title-based English and Polish encyclopedia pages. Candidates are leads. It checks robots policies, reads public HTML and follows up to three relevant same-host links from page navigation or advertised sitemaps. With an explicit site filter, one of those links can be an HTML directory. It limits each search to 30 requests across at most five concurrent page readers. Sites that require JavaScript, cookies or authentication may have no usable excerpt.
- The worker indexes overlapping passages in a fresh SQLite FTS5 database in memory. Term coverage, phrases, titles, a small set of word ending variants and BM25 select the strongest passage per host. A match on a common first name alone is insufficient for a full name. Up to five results are saved. The index is discarded after the search.
- A page preview comes from a same-host image, with up to three locally re-encoded thumbnails per search. No site markup is rendered as trusted application HTML. Search evidence, the retrieval time and public query are recorded with the Run. Preview bytes are separate from the model's evidence.
- The index only covers the pages reached during this request. Obscure sites, breaking news, hard-to-guess domains and complex queries can be missed. Try an explicit domain, a more precise query or the optional fallback. A miss cannot establish that a person or publication does not exist.

## Configured provider and legacy Chat

Web search starts enabled in the unified assistant. The switch saves the current account’s preference across conversations and devices; turning it off keeps it off. This does not force a search for every instruction: known non-research actions retain their existing routing and permissions. Each request still records its own search selection and network permission; API requests that omit search remain offline. It runs in the existing worker before local inference and records its query, results, timestamps and failures as Run events plus a JSON artifact. A visible Sources panel links the actual retrieved results independently of model-generated citations. The Search the web toggle is a keyboard sequence with a unique Search name; Space or Enter selects it and does not send. There is no inspectable search-toggle Run. Arrow keys, Home and End move through those cards; Enter opens the selected public URL. This is search, not browser automation. Regeneration reuses the user's explicit search intent. Cancellation closes the search request; an unavailable search service fails the Run rather than pretending the answer is current.

An explicit Search query is used exactly as entered, without history. Otherwise, a follow-up is resolved by the selected permission-bound model using at most six recent ordinary text messages (1200 characters each), before contacting a search engine. Only the resulting short query leaves for search; the full conversation, system prompt, pinned memory, summaries and attachment bodies are excluded. Replies based on private attachments, memory, summaries or other executors are excluded from query context. The actual query and original follow-up are recorded separately in source details. A failed or canceled topic resolution never searches the ambiguous raw instruction. Long messages use a bounded 4000-character question draft rather than imposing the search query limit on Chat. Queries are bounded. Retrieved titles/snippets are untrusted reference data, cannot grant tools/permissions, and are passed to the local model with citation instructions. The tool searches; it does not fetch arbitrary result pages, execute scripts or perform browser automation.

A private SearXNG container provides the JSON search API without account credentials. It has no host ports, host resources or Docker socket. Chat and agent search run from the control plane. Local coding search runs from the Host Runner only when `AI_STATION_WEB_SEARCH_URL` is set to an operator-configured reachable endpoint; the default Compose service remains unpublished, so runner-side search is off unless that setting is provided. Its image is pinned, capabilities dropped and filesystem read-only, with temporary cache and an ephemeral signing secret. No Redis/Valkey is required with the limiter disabled. Only the worker contacts the fixed operator-configured search endpoint. Result links permit HTTP(S) public hosts only; no automatic page fetching occurs.

References: [SearXNG Search API](https://docs.searxng.org/dev/search_api.html), [server configuration](https://docs.searxng.org/admin/settings/settings_server.html), [container installation](https://docs.searxng.org/admin/installation-docker.html). Search engines can throttle requests; such failures remain visible. Normal tests use fake HTTP results and never access the internet.

The default SearXNG profile sends general searches to Yahoo and Mwmbl in parallel through SearXNG. Both may receive the query even when only one supplies matches. Image engines are unchanged. During an avatar call test on 2026-12-15, Yahoo returned HTTP 500 for both Polish and English queries. Mwmbl returned relevant matches for both languages. These engines are enabled in `config/search/settings.yml`.
`keep_only` does not override an upstream disabled flag, so it is enabled explicitly.
On 2026-10-15, an actual user question about a Breaking Bad cast member reproduced
Bing returning dictionary/ranking pages for just “aktor”, and unrelated results
for an English multiword query. Those responses had no engine error. Bing was
removed from the default profile; Yahoo returned relevant article results for a
concise English query in the same pinned SearXNG image. This is availability
and relevance evidence for those queries, not a permanent provider guarantee.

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
