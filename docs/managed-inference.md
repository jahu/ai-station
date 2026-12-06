# Managed inference

AI Station can expose installed local models to OpenAI-compatible clients.
The control plane owns aliases, integration credentials, request admission and
runtime lifecycle. llama.cpp runs through the existing private Host Runner.
External agents handle their own conversation history and execute their own
tool calls. MCP remains the interface for AI Station workflows and artifacts.

## Connect a client

1. Prepare an installed model in Models. Managed chat uses a supported
   llama.cpp profile. Managed embeddings use a verified registered local CPU
   encoder.
2. Open **Settings → Integrations → Managed inference**. The first card shows
   **Gateway on** or **Gateway off** and gives administrators the corresponding
   action. Click **Enable gateway**. Under **Model endpoints**, create an
   endpoint with a stable API alias, choose the model and context, and enable
   that endpoint too.
3. Create an inference token scoped to the required aliases. Save it in the
   client's credential store. The plaintext is displayed at issuance or
   rotation.
4. Use the displayed base URL. A default workstation uses
   `http://127.0.0.1:8765/v1`. Clients on other devices use the station's
   configured private HTTPS address. Plaintext LAN, unknown Host headers and
   cross-origin browser requests are rejected.

Set `AI_STATION_INFERENCE_TOKEN` to the issued credential in the environment
of a local client. This example uses the OpenAI Python SDK:

```python
import os

from openai import OpenAI

with OpenAI(
    base_url="http://127.0.0.1:8765/v1",
    api_key=os.environ["AI_STATION_INFERENCE_TOKEN"],
    timeout=300,
    max_retries=0,
) as client:
    print([model.id for model in client.models.list().data])
    reply = client.chat.completions.create(
        model="hermes-local",
        messages=[{"role": "user", "content": "Summarize how a heat pump works."}],
        max_tokens=300,
    )
    print(reply.choices[0].message.content)
    with client.chat.completions.create(
        model="hermes-local",
        messages=[{"role": "user", "content": "Count from one to five."}],
        max_tokens=60,
        stream=True,
    ) as stream:
        for chunk in stream:
            if chunk.choices:
                print(chunk.choices[0].delta.content or "", end="", flush=True)
```

Pass OpenAI function definitions in `tools` to request native tool calls. The
client runs the selected tool, appends the previous assistant message with its
`tool_calls`, then appends a message with `role="tool"` and the matching
`tool_call_id`. Send the updated messages to the same alias. The gateway neither
runs the function nor starts a workflow on behalf of the client.

## Hermes Agent

Create a separate local profile. Keep the existing default profile and any
messaging gateways in place. Open **Connect Hermes Agent** directly under the
gateway card. The panel shows which prerequisite is missing. Once the gateway is
on, choose the station address, main model and any optional auxiliary models.
Create the scoped inference token there or reuse one that covers the selected
aliases. Use **Test connection** from the selected station address to check the
token and optionally run a model probe. Download or copy `config.yaml`.
The output is JSON-formatted YAML. Save the inference token in the profile's
protected `.env` as `AI_STATION_INFERENCE_TOKEN`.

The installed Hermes 0.23.5 client was verified with the provider `custom`, an
explicit local base URL, a dedicated credential and true streaming. It requires a
model window of at least 64,000 tokens. The physical test used 65,536 tokens with
Q8 cache on a supported llama.cpp model. Other clients can choose smaller
windows, including the fixed prepared CPU model profile. Context is always
checked against the loaded runtime and the native tokenizer. Set enough
output capacity for tool arguments and the response. Hermes may request more
output after a truncated tool call, so tight limits can stop a multi-step turn.
The export gives the installed Hermes client a main request and stale-stream
deadline above the alias's combined queue and inference limit. Auxiliary
requests receive the corresponding deadline for their own aliases.

For AI Station workflow tools, select the MCP option in the same panel.
If the MCP server is off, administrators can enable it there. Create a
separate **strict local MCP token**. It is bound to the
selected managed chat endpoint and can use local text, image, video, audio and
artifact capabilities. Requests to change provider/model, use web search, or opt
into external inference are rejected. The MCP token does not grant model
inference and the inference token does not grant MCP access. Set
`AI_STATION_MCP_TOKEN` in the same profile's protected `.env`.

Run `hermes profile create ai-station-local --no-credentials` to create the profile, then
`hermes --profile ai-station-local chat` to use it. If Hermes is on another
device, use the configured private HTTPS base URL in both sections. The two
stored credentials remain distinct. See [MCP configuration](mcp.md) for tool
capabilities, result retrieval and authenticated downloads.

AI Station enforces managed local inference and the selected strict MCP
capability boundary. Hermes controls its own plugins, update flows, messaging,
web tools and other providers. A profile export scopes the supported model and
MCP routes. For strict confidentiality, also isolate Hermes and the relevant
station services from external egress after provisioning.

### Play generated audio in WhatsApp

The WhatsApp gateway belongs to Hermes. Its existing messaging profile can
run alongside the separate AI Station profile. When WhatsApp displays an
attachment as **BIN**, ask Hermes to send it **as a voice note** for playback.
Hermes can transcode a WAV to Opus for that message. Keep the original WAV
when you also need a lossless file. Files generated in AI Station remain
downloadable from Library with the appropriate account.

When providing a generated file through Hermes's attachment directive, place
`[[audio_as_voice]]` on its own line before the `MEDIA:` line to select the
WhatsApp voice-note route. With FFmpeg available, Hermes creates the playable
copy from the original. See the [Hermes WhatsApp guide](https://hermes-agent.nousresearch.com/docs/user-guide/messaging/whatsapp).

## API and admission

| Endpoint | Contract |
|---|---|
| `GET /v1/models` | Enabled, authorized stable aliases, including unloaded models |
| `POST /v1/chat/completions` | Text roles and assistant/tool history, non-streaming and SSE, native function calls, supported reasoning fields, sampling, output caps and structured output |
| `POST /v1/embeddings` | Registered local CPU encoder, 384 dimensions, a string or up to 16 strings, float or base64 response, actual encoder token usage |

Tool and reasoning behavior depends on the loaded model and its native chat
template. `reasoning_effort: none` disables thinking on compatible templates.
The supported effort levels `minimal`, `low`, `medium` and `high` request bounded
native thinking budgets of 64, 128, 256 and 512 tokens. Requests must leave at
least 32 output tokens for the answer. Where provided, native reasoning deltas
are streamed alongside the answer. The gateway accepts Hermes's replayed
`reasoning` and `reasoning_content` spellings and normalizes equal values to
one native history field. Conflicting values are rejected. Stream usage is
passed through when requested. A supported vision
endpoint accepts up to four validated inline PNG, JPEG or WebP images. Each may
be at most 2 MiB and four megapixels. Remote media URLs, paths, unbounded payloads,
arbitrary native parameters and externally resolved schema references are
rejected. Bounded nonrecursive local JSON schema references are allowed.

Aliases have optimistic revisions. A queued request fails if the alias, grant
or model source changes before admission. An active request finishes with the
admitted model and revision. Rotation, revocation and disabling reject new calls.
In-flight work can drain within its bounded deadline. No cloud substitute or
automatic replay after partial output is used.

The same SQLite transaction authority admits raw and first-party workloads.
A managed reply owns one native slot during generation. Aged, ready work
from ordinary Runs and the gateway has precedence over newer work for the
same slot. The resident model
holds its device or CPU allocation between requests and may be evicted when
other work needs it. Reserved groups match stable device identities. Dynamic
placement checks each shard's capacity and prefers a compatible available group.
Incompatible profiles of the same installed model can stay resident on separate
compatible GPU groups. Overlapping profiles still require the usual safe handoff.
The [pinned llama.cpp CUDA build](https://github.com/ggml-org/llama.cpp/blob/aa39d7a3e145a88202793a89462d65e94a5fc25f/ggml/include/ggml-cuda.h)
can split one model across at most 16 devices. The station can still discover
and use additional devices for other placements.
Existing load and stop Runs perform native actions; chat payloads and tool
outputs are kept out of the application database. An embedding Run uses the same
CPU/RAM accounting as memory indexing and accepts its transient input only
through a private application-data Unix socket.

Typical errors include 401 for a revoked or missing token, 404 for an
unavailable alias for that credential, 409 for a changed endpoint revision,
429 for queue or capacity limits, and 503/504 for temporary runtime failure or a
deadline. If a stream fails after headers, it sends a structured SSE error
without a successful `[DONE]` marker. On disconnect, the private bridge drains
only until the original request deadline. The slot stays protected until the
Runner proves that decoding ended or the owned process is gone.

Request diagnostics show the alias, status, total wait, model startup time
when the request waited for a load, inference timing and observed token usage.
They exclude prompts, tool data and credentials.
See the [implementation and qualification record](plans/managed-inference-gateway.md)
for exact hardware, commands, observed timings and validation status.


## Qualified hosts

The managed llama.cpp gateway was exercised on Linux x86-64 with CPU-only
visibility, one NVIDIA device and a model split across two NVIDIA devices.
Tests simulated larger and asymmetric inventories. Windows/WSL packaging and
upgrade checks ran against disposable fixtures. Physical Windows GPU and
macOS native gateway inference are outside the evidence for this feature.
The existing native model surfaces remain separately managed by AI Station.
