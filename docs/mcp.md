# AI Station MCP server

Use AI Station's assistant and local generation tools from an MCP client. AI Station saves the conversation, chooses the configured models, queues work through the same scheduler the UI uses, and registers the results in your Library.

## Enable the server

1. Open **Settings → Integrations → MCP Server**. In operator mode, set an operator password first under **Access**. In accounts mode, a station administrator enables the server and each account manages its own credentials.
2. Enable the server and create a credential with a name, a tool profile and an optional expiration. Copy the token while it is displayed and store it in the client's private credential store.
3. Configure your client for Streamable HTTP using the endpoint displayed in Settings. The default local endpoint is `http://127.0.0.1:8765/mcp`. When you open Settings from an approved private HTTPS origin, Settings selects its endpoint automatically. The authorization header is `Authorization: Bearer <token>`.

The endpoint selector shows readiness for the chosen client address. Use loopback for clients running on the station. To verify a configured private HTTPS address, open Settings at that address.

The default listener is loopback. On a different device use an explicitly configured private HTTPS origin under [Private access](private-network-access.md), with certificate verification enabled. Preserve the authorized `Host` at TLS termination. If the normal deployment forwards HTTPS as HTTP to the control plane, configure `AI_STATION_MCP_PROXY_PEER` as the exact private socket peer of the trusted proxy as observed by the control plane. The proxy must replace `X-Forwarded-Proto` with `https` for connections originating at that HTTPS listener. The setting accepts one private or loopback address. The packaged server disables Uvicorn's forwarding-header rewriting so MCP can check the actual socket peer. Use `--no-proxy-headers` if you run a standalone Uvicorn command. Keep the upstream listener loopback-only. The plaintext LAN listener disables loopback HTTP and proxy-header authorization for MCP because both addresses can reach the same internal listener. Tailscale production transport needs a deployment smoke test. Use Tailscale Serve for private access and keep Funnel off.

Settings can rotate a token while keeping its integration identity and operation history. After a password change, **Rotate token to reconnect** identifies the integrations that need a new token. Disabling an account or changing its role revokes its active integration credentials. After regaining account access, create a new credential and use the authenticated browser UI to inspect existing work. Expiration, revocation and the station switch cut off later requests, including the next status check in a pending `wait_for_result` call. Token rotation and integration revocation alone leave accepted work in the station's queue. Integration tokens grant scoped access to operations from the issuing integration and, with the artifact capability, eligible files from their own account's Library.

Settings lists active credentials and those that need rotation first, followed by recent expired and revoked credentials, up to 100 entries.

When AI Station activates accounts and assigns existing work to its sole owner, that account also receives the saved operator integrations. Use **Rotate token to reconnect** in Settings and give the client the new token. The integration keeps its capability grants and the same conversation and operation IDs.

Turning off the MCP server blocks new MCP requests. Accepted operations continue in AI Station, and you can inspect them in browser Chat. After re-enabling MCP, a still-active credential can reconnect and poll the same operation ID.

When a Streamable HTTP POST finishes uploading, AI Station checks the current credential and server setting before it processes the request. AI Station returns HTTP 401 for a replaced or revoked token and while the server is disabled.

After preparing a tool result, AI Station checks the current credential and endpoint policy again before returning it. New progress notifications use the same check. If a submission committed before the check denied the reply, it keeps its original operation. After token rotation, reconnect with the new token and retry using the original idempotency key.

When the owner retires a managed private HTTPS address, subsequent status reads in a pending wait and file replies still being prepared also check the current address policy. Reconnect over loopback or another approved endpoint with the same active credential and operation or artifact ID.

Offline backup restore disables MCP, revokes restored integration tokens, and marks unfinished work as interrupted for inspection. Sign in again to inspect saved work and access retained Library files. To reconnect a client, enable MCP and issue a fresh credential. The new credential starts its own conversation and operation history. With the Artifacts grant, it can still retrieve eligible files from the account's Library.

## Tool profiles

Settings shows the grants for Chat-first and Extended beside the profile selector before you create a credential. Custom lets you select each capability.

**Strict local** is available from the [Hermes setup](managed-inference.md#hermes-agent). Its token binds MCP chat to the selected managed alias and offers local text, media and artifact tools. The server validates the selected model and rejects external providers, web search and research capabilities. Use a separate inference token for `/v1`.

| Profile | Tool visibility and capability grants |
| --- | --- |
| Chat-first | The core tools below. Grants text, images, video, audio, artifacts and Studio through `chat`. |
| Extended | Includes the core and specialist tools. Grants research, documents, agents and scoped local coding in addition to Chat-first capabilities. Review the granted capabilities before issuing the token. |
| Custom | Choose grants in Settings. The minimum grants in the catalog determine tool visibility. `chat` uses the same grants when its planner offers and dispatches capabilities. |

### Core tools

| Capability | Tools | Minimum grants | Additional checks |
| --- | --- | --- | --- |
| Conversation | `chat` | `text` | Attachments need `artifacts`. Explicit web search needs `research`. External inference needs `external_ai`, `preferences.local_only` set to `false`, and an explicitly selected external provider. |
| Execution | `get_status`, `wait_for_result`, `cancel` | Any active credential | Access is limited to the integration's own operations. File delivery requires `artifacts`. |
| Diagnostics | `get_capabilities` | Any active credential | Runtime observations require the grants for the selected runtime. The response lists the available check names. |
| Image generation models | `list_image_generation_models` | `images` | Returns configured text-to-image choices and the current default if it is in the catalog. Check runtime readiness separately. |
| File transfer | `get_artifact`, `upload_artifact` | `artifacts` | Access is limited to eligible files in the account's Library. |

### Specialist tools

Extended and Custom credentials can see these tools when they have the minimum grants.

| Capability | Tools | Minimum grants | Execution and additional checks |
| --- | --- | --- | --- |
| Images | `generate_image` | `images` | Generate an image through the installed model registry and workspace Run service. |
| Image references | `edit_image`, `recompose_image`, `upscale_image` | `images`, `artifacts` | Use eligible Library images with the existing image services. Edits use the verified edit workflow. |
| Video | `generate_video` | `video` | Use the local clip or film publisher. Films can use continuous motion, independent shots, and optional scene prompts and durations. |
| Image animation | `animate_image` | `video`, `artifacts` | Use a Library image with the same clip and film publishers. |
| Avatar | `generate_avatar` | `video`, `audio`, `artifacts` | Animate a selected portrait using a voice recording. |
| Speech and music | `generate_speech`, `generate_music` | `audio` | Use the local speech or music service. Voice recordings also need `artifacts`. |
| Transcription | `transcribe_audio` | `audio`, `artifacts` | Transcribe an eligible Library recording offline. |
| Sound effects | `generate_sound_effects` | `audio`, `video`, `artifacts` | Generate effects for an existing Library video. |
| Library | `list_artifacts` | `artifacts` | List the same owned Library files eligible for `get_artifact`. |
| Research | `web_research` | `research` | Queue one explicit public query. Use `artifacts` to retrieve a saved report and ask `chat` to compose a sourced narrative. |
| Documents | `create_document` | `documents`, `artifacts` | Save supplied text or Markdown in the Library. |
| Studio identity | `create_creative_project` | `studio` | Save a production identity. A Library logo also needs `artifacts`. |
| Studio production | `execute_creative_workflow` | `studio`, `images`, `video`, `audio`, `artifacts` | Queue a production using an existing Studio material and revision. |
| Agents | `create_agent`, `list_agents`, `get_agent_status`, `update_agent`, `pause_agent`, `run_agent` | `agents` | New definitions are disabled. Edits are limited to a paused draft's name and goal. Running requires a reviewed, enabled agent, grants for its saved tools and inputs, and browser approval. Start agents with configured external delivery in AI Station. |
| Models | `list_models`, `get_model_info` | Any active Extended or Custom credential | The catalog includes only categories and runtime checks allowed by the credential. |
| Conversation history | `list_conversations`, `get_conversation` | `text` | The integration can read conversations it opened. Eligible attachment references require `artifacts`. |

Use `get_capabilities` to see the effective grants, tools and the `readiness.runtime_checks` permitted by the credential. An empty call reads the station's configuration. For a fresh observation of one default runtime, pass a value such as `{"check_runtime":"video"}`. The result reports `available`, `unavailable` or `unknown` for that runtime. Extended and Custom clients can browse installed models with `list_models` and inspect them with `get_model_info`. For video, speech, music and avatar, `registered` describes the saved binding and `workload` names its supported use. Model-specific runtime setup and scheduler admission still apply. Image details include supported modes, backend and reference limits. The dedicated Live workspace needs interactive camera and microphone capture in the AI Station UI. Persistent agent activation, approvals and externally visible actions stay subject to the AI Station approval flow.

For `{"check_runtime":"speech"}`, `readiness.runtime_observation.engines` reports the engine status and available voice sources for the credential. Chatterbox and Fish's `reference` source require the Artifacts grant and an eligible recording. Fish's `model` source can synthesize a voice without a recording when the Runner supports it. An Extended or Custom client can then call `generate_speech` with `engine: "fish_s2_pro"` and `voice_source: "model"`. Reference speech may also need offline transcription. GPU admission still happens through the scheduler.

For `{"check_runtime":"video"}`, an available managed Wan profile includes `managed_settings` with the effective memory profile, minimum steps and native frame limit for each qualified resolution. An Extended or Custom client can use these settings for `generate_video` or, with the Artifacts grant, `animate_image`. For longer films, pass `duration_seconds` and AI Station uses those native windows to plan the segments. An unavailable result indicates that the managed profile needs attention in Video setup.

For an enabled one-time agent, `run_agent` leaves the upcoming schedule in place while its manual Run awaits review. Granting approval consumes the one-time activation reviewed by that request. After denial or cancellation, the existing scheduler can queue the original run when due. A later activation from the UI retains its own scheduled time.

If the saved agent uses media references, data files or documents, `run_agent` checks the Artifacts grant and verifies that each input is still available in the account's Library before requesting approval. A source-free media agent can run with its media and Agents grants.

If a saved input leaves the Library while the Run is waiting, approval returns a conflict and keeps the Run pending. Restore the input and approve the same Run, or deny it. A one-time schedule retains its original activation while approval is pending or denied.

After approval, the worker checks the same saved inputs before publishing the workflow steps. If a source is unavailable at that point, the original operation reports a failure on its coordinator Run. Restore the source before submitting a fresh Run.

When a bounded data-agent repair produces a verified result, the same operation can finish successfully. Its Run list keeps the earlier attempt for inspection. If the repair budget is exhausted, the receipt identifies the remaining error and lists any eligible files already published.

If the data agent starts a notification check after saving its report, the operation can finish and deliver that report while the check is queued or running. Poll the same operation ID for `alert_status` and use `alert_run_id` to open the check at `/runs/<run-id>` in AI Station. `cancel` can still stop a pending check on the operation's Task. The saved report keeps its successful status and remains available.

An agent operation needs its final workflow Run to finish successfully. If a saved plan finishes only intermediate steps, the receipt reports `interrupted` or `partially_completed` when it has eligible output files. The error points to the workflow Run to inspect.

Agent receipts list deliverable files such as reports and generated media. Workflow plans, document captures and media preparation records remain available in the account Library and Run history. If execution fails after producing only those records, the receipt reports the failure and identifies the failed Run.

When a browser media retry stays on the Agent's original Task, poll the existing operation ID. The receipt follows the retry's outcome and keeps the previous attempt in Run history. A retry that starts a separate Task after Stop has its own lifecycle in AI Station.

For `update_agent`, `pause_agent` and `run_agent`, pass the agent's `updated_at` as `expected_updated_at`. A retry with the same idempotency key accepts equivalent timestamp offsets for the same instant. If you are retrying an older receipt saved with a non-UTC offset, send the original timestamp once to update that receipt. A different version or edit still requires a new key.

`list_agents` orders your account's agents by name and then ID. It may return fewer rows than requested to fit the goals in an MCP response. To continue, pass the fields from `next_after` as supplied. A null `next_after` marks the last page. Offset-based clients can keep passing `next_offset` as `offset` until they reach the offset limit, then continue with the cursor.

MCP redacts credential-shaped text in saved agent names and goals. If a saved definition matches AI Station's credential redactor, remove that text in AI Station before starting the agent. If a pending Run already contains that text in its saved definition, deny the request and correct the agent before submitting it again.

Registered Krea and SVI Pro model entries can include a `runtime_check` value. Pass that value as `check_runtime` to inspect the engine. The `krea2` and `svi` checks are independent of the default `image` and `video` checks. The `svi` check uses the video and artifact grants required to animate a Library image. An available SVI result includes the default engine's reported `resolutions` after the recipe and compatible GPU list pass preflight validation. A legacy report without a format list confirms landscape only. Submission checks the selected model binding and requested resolution through the canonical service.

For a registered SVI Pro model, `operation_recipe` gives the first-frame image requirement, the fixed rendering settings, and the candidate landscape and portrait resolutions. With video and artifact grants, call `get_model_info` with `{"model_id":"<registered SVI model UUID>","check_svi_format":"portrait"}` or use `"landscape"`. The optional check reports the selected binding's format, dimensions and current status, independently of the default engine. The status is `unknown` when the Runner cannot supply a report. Supply the chosen `width` and `height` to `animate_image`, with `frames` for a short clip or `duration_seconds` for a film. The submission service checks the binding and resolution again before queuing a Run.

Managed media models with missing or invalid saved runtime bindings appear as `unavailable`. Explicit selection of one of these models returns a setup error before queuing work. Inspect the model's setup in AI Station before submitting again.

Each integration can continue its own conversations. Access to saved Memory across conversations requires the **Personal memory** capability on a Custom credential. For a conversation created with that capability, the account's and conversation's Memory settings control recall and learning. Chat-first and Extended credentials keep their conversation history and start with account Memory unavailable.

To browse a model registry, call `list_models` with your preferred `category` and a `limit` from 1 to 100. Keep the category and pass `next_cursor` as `cursor` for the next page, including any null field inside the cursor. A null `next_cursor` marks the last page. Offset-based clients can keep using `next_offset` as `offset` up to the offset limit, then continue with the cursor. If a model or provider change invalidates the cursor, restart the listing. Pass a returned model ID to `get_model_info` for its details.

Model detail accepts equivalent spellings of registered model UUIDs. Keep the `llamacpp:` prefix when looking up a managed language model. AI Station redacts credential-shaped text in registered display names. Select those models by their catalog IDs. AI Station hides affected configured model IDs or provider keys from discovery until they are corrected in Settings.

When a configured provider's key is a UUID or the legacy built-in alias `openai-compatible`, catalog entries use the provider's assigned UUID. Pass the `provider` value from the catalog as `preferences.provider`.

## Current limits

- The station owns queued work and returns durable operation IDs. Clients collect results through ordinary Streamable HTTP tool calls, bounded waiting or polling, with MCP progress notifications during a wait. The durable state lives in AI Station's database, so clients can reconnect without the original MCP connection.
- Media generation inherits the station's model registry, supported output controls, approval rules, scheduler and runtime availability. Ask for composed media in `chat` or submit a saved material through the Studio specialist.
- AI Station allows four concurrent runtime checks. When `get_capabilities` uses `check_runtime` or `get_model_info` uses `check_svi_format`, a check returns tool code 503 if all four slots are occupied or the observation takes more than three seconds. Retry the check in a moment. You can still read the saved configuration and poll ongoing operations.
- Native MCP content is useful for small attachments. Full-size originals use bearer-authenticated downloads. Clients that forward media need access to the returned file and control whether it is attached.
- MCP conversation IDs are isolated by integration. An artifact grant allows access to eligible files within the same AI Station account. Use separate named accounts when integrations must have separate Libraries.

## Send a message and collect a result

Call `chat` with a message. Add an idempotency key if your client may retry after a timeout.

Chat considers each attachment ID once, in its first position in the list. Repeating an ID or changing `wait_seconds` leaves a retry equivalent. Reordering distinct attachment IDs with the same key returns a conflict.

For retries, the built-in provider keys `local-openai-compatible` and `openai-compatible` are equivalent. An explicit `llamacpp:…` model selects that provider automatically, so its retry can omit the provider. If you explicitly selected a provider, you can retry with the key or UUID recorded on the accepted Run. For other model selections, keep the original choice to omit the provider.

```json
{
  "message": "Generate a photorealistic image of a futuristic Warsaw at night.",
  "idempotency_key": "warsaw-image-1"
}
```

The result includes `operation_id`, `conversation_id`, current state and a next action when appropriate. Keep the conversation ID for follow-ups, such as `{"conversation_id":"<returned-id>","message":"Make the previous image look like a watercolor painting"}`. Omit it to start a fresh conversation. Equivalent retries with the same key return the saved operation. A different request with the same key produces a conflict.

When you open a conversation from an integration in AI Station Chat, its header shows the integration label from Settings. The label records which integration started the conversation and remains visible after credential rotation or revocation.

`create_creative_project` also accepts an idempotency key. A retry returns the saved project. Its logo appears in the response while the integration can access it in the Library.

After the edit succeeds, ask to animate the latest image using the same conversation ID. AI Station recommends the newest eligible result as the reference. Attach a new image or explicitly describe an earlier result when you want a different reference.

With `list_conversations`, set `archived` to `false` to find active conversations or `true` to browse archived ones. Omitting it includes both. Pass the `before` and `before_id` from `next_before` with the same filter to continue through older conversations. A missing or null cursor marks the end. Refresh from the first page to see recently updated conversations. Archived conversations still support history reads and replay of accepted turns. Restore one in AI Station Chat before sending a new turn.

With a profile that exposes `get_conversation`, use it to retrieve submitted messages and completed replies. AI Station redacts credential-shaped text in the displayed provider and model labels. Each message page is returned in chronological order. `limit` is an upper bound, so a page with long messages can contain fewer entries. To read older messages, pass the `before` and `before_id` fields from `next_before` with the same conversation ID. This keeps the page boundary stable when newer turns arrive. A `null` cursor marks the end of the history. For offset pagination, pass `next_offset` as `offset`.

When a conversation, history, or Library listing reaches the 50,000 offset limit, continue with `next_before` if the response still contains a cursor.

Each history entry has a stable `id` and contains up to 4,000 characters. If it includes `next_character_offset`, call `get_conversation` with the same `conversation_id`, the entry's `id` as `message_id`, and that offset as `character_offset`. Append the returned text in order and continue until there is no next offset. Offsets count Unicode code points in the redacted text. Use the history cursor for moving between different messages and a character offset for reading the rest of one message.

Messages associated with an MCP operation include its `operation_id`. Use it with `get_status` to recover the latest reply and its output files. With the Artifacts grant, user messages can also include `input_artifact_ids` for attachments still available to the credential in the Library. For MCP submissions with a saved input order, the available attachments follow that order. Use `get_artifact` to retrieve any listed attachment. Trashing a file hides its reference, and restoring a file makes its reference available again. Retain the originally submitted IDs if you may need to retry the turn after a file leaves the Library.

A saved reply with recorded document, transcript or agent-result sources can be read through MCP while the credential has the required grants and the sources remain eligible in the Library. If that access changes, history keeps the message position and returns `source_unavailable: true` with empty text. The operation status remains available, and the saved reply stays visible to its authorized user in AI Station Chat.

If a saved message's metadata is unreadable, MCP preserves its position and reports `source_unavailable: true`. Subsequent Chat turns use the remaining eligible history.

Poll `get_status` with the operation ID. `wait_for_result` can wait up to 25 seconds and reports the latest state if work still runs. A tool connection can close while the station continues its work. Studio and agent results follow the child Runs after their coordinator has queued them. `cancel` uses the normal Task Stop mechanism. Repeating it during a stop returns the current state of that stop. Keep polling while the status is `cancel_requested`. `waiting_for_clarification` ends the current operation and includes the question in `assistant_message`. Reply with `chat` using the same conversation ID and a new idempotency key if you use keys.

Operation submissions and `cancel` commit before reading the operation's current state. If that read fails or takes longer than two seconds, the station can return the accepted receipt after checking the bearer again. A failed refresh during a bounded wait can also return the last readable status. These receipts include `operation_id`, `status_stale: true` and the next action. Follow `next_action` for the current status, including whether Stop cleanup has finished.

When `next_action.tool` is `get_status`, send its `operation_id` and any included `artifact_limit`, `artifact_offset`, `artifact_cursor` and `assistant_message_offset` as tool arguments. Use `suggested_poll_interval_seconds` to schedule the call. The action refreshes the same page. To advance, use the continuation offset or cursor from the refreshed result.

After worker recovery, `run_status` can be `queued` while the worker prepares to inspect and stop an existing native process. The operation reports `cancel_requested` until that cleanup finishes.

If a result needs a compact text receipt, it retains `run_status` and the first eight `run_ids` in their original order. A true `run_ids_truncated` flag indicates an excerpt. Check `structuredContent` for the full list when it fits, or open an included Run in AI Station to inspect its Task.

For `waiting_for_approval`, open `/runs/<run-id>` in AI Station using an ID from `next_action.run_ids`. Each `pending_approvals` entry gives the Run ID, approval action and Run capability. The authenticated user can review the full approval and make the decision on the Run page. Poll the same operation ID after their decision. A later step may ask for another approval.

If a required step fails or is canceled before a later step can run, the worker closes the blocked approval. Poll the original operation to see the workflow outcome and any earlier failure.

Compact receipts show up to eight approval Run IDs and four `pending_approvals` entries. `next_action.run_ids_truncated` and `pending_approvals_truncated` indicate which lists are excerpts. Check `structuredContent` for any additional entries, or open the Task in AI Station from an included Run.

When a user denies an approval, the operation receipt includes the affected IDs in `denied_approval_run_ids`. The denied Run remains canceled in AI Station. Compact receipts include up to eight denied IDs and set `denied_approval_run_ids_truncated` when there are more.

Each status read has a two-second budget. Direct `get_status` polls have eight read slots, and bounded waits and post-commit status refreshes share eight other slots. A stalled read holds its slot until the worker finishes, even after the response returns. If `get_status` or the first read of `wait_for_result` stalls, SQLite is busy, or its slots are full, the tool returns `status_code: 503`. Retry with the same operation ID and page arguments. You can also switch between `get_status` and `wait_for_result` with `wait_seconds: 0`. If a committed mutation or an earlier read in the current bounded wait supplied a receipt and the current status read fails, MCP spends up to one additional second checking the bearer before returning `status_stale: true`. A denied or unavailable authorization check returns an error. Follow `next_action` on the stale receipt to refresh and collect results with `get_status`.

For a multi-stage Chat operation, `status` follows the active stage. A controller recorded as `waiting_for_tool` in `run_status` can have a stage that is `queued`, `preparing`, `running` or `waiting_for_resources`. The operation reports `queued` between a completed stage and the controller's next scheduler claim. A terminal `interrupted` result gives the Run's recovery reason when available. Reusing its idempotency key returns that same result.

When a required Run is interrupted and the dependent assembly records a prerequisite failure, `status` reports `interrupted` and `error.run_id` identifies the interrupted Run. `run_status` keeps the assembly's recorded state. Eligible partial results still use `partially_completed`. If the interruption reason is recorded in the Run timeline, MCP can include it in `error.message`. When the current attempt has no recorded reason, the receipt identifies the Run to inspect.

After Stop, `cancel_requested` indicates that owned work is still settling. If recovery records that cleanup could not be confirmed, the terminal receipt identifies the interrupted Run in `error.run_id`. Open that Run in AI Station to review the recovery reason. A Stop on a later media revision reports that revision's outcome.

For a Studio production, a successful receipt links the MP4 from the export Run registered by that production. `error.run_id` can identify an interrupted stage after its coordinator has finished queuing work. `status` reports `interrupted` if the production has no completed deliverables, or `partially_completed` when it has completed files to keep.

While Studio reports `cancel_requested`, the operation can return completed takes and audio that are available in the Library. Canceling a required Run can end the production as `canceled`. The terminal receipt can still include its completed files. If Stop cleanup could not be confirmed, Studio history reports `interrupted`, and the MCP receipt identifies that Run. The receipt reports `partially_completed` when there are recorded completed files. Use `get_artifact` or the authenticated original download to retrieve available files.

For a Studio production started through Chat, stopping the coordinator also stops the unfinished work it registered. The Chat receipt remains at `cancel_requested` while that work settles. Stopping the coordinator or a required stage closes that film request for the current turn. Other explicitly requested outputs can still finish. The receipt identifies the stopped Run in `failed_steps` and lists the unfinished film in `remaining_outcomes`. Send a new message when you want to resume production.

If the registered film completed before Stop, its original stays available on the Chat receipt while the file is in the Library. Stopping the whole Chat turn still records the turn as canceled and lists any other unfinished requests. The completed film can be used as a Studio source in the same conversation.

A terminal operation can return `partially_completed` with the files it produced and an error that identifies the failed Run. For a Chat operation with planned work still outstanding, `remaining_outcomes` reports each unfinished deliverable's kind and remaining count. When a turn stops with earlier tool failures, `failed_steps` identifies those steps and includes their redacted error or setup details. A compact receipt keeps the first two failed steps, with the tool name, Run ID and up to one short cause per step. `failed_steps_truncated` marks an excerpt. Read the full structured details when available or open a listed Run in AI Station. Clarification questions are available in `assistant_message`. A failed direct Studio export can return completed takes and soundtrack files. An unfinished agent report carries `partial: true` in its artifact metadata.

When a required Run fails, MCP summarizes the dependency error. Use the listed step Run in AI Station to inspect its dependencies. Previously completed files remain eligible for retrieval through the original operation. Queued planning and reply work uses the scoped summary when it resumes after an update.

Terminal status reflects the recorded execution outcome. The artifact list reflects the current credential grant and Library availability. Moving a produced file to Trash can empty the list while the operation retains its recorded success or partial completion.

Studio history shows the production's recorded completion and measured duration when the finished film is unavailable. Restoring the film in the Library makes the same export available in Studio and the MCP receipt.

To page through eligible operation files in creation order, start with `"artifact_cursor": {}`. Pass the returned `next_artifact_cursor` as `artifact_cursor` with the same operation ID. The cursor includes earlier eligible outputs from a Chat turn's workflow. It keeps your place when an earlier result leaves the Library, including the last file you saw. A `null` cursor marks the end. Clients using offsets can still pass `next_artifact_offset` as `artifact_offset`.

The Run list in a receipt can focus on active and recent Runs for a long Task. Artifact pages can also include eligible files from earlier Runs. Use each file's `run_id` to identify its source.

Set `artifact_limit` from 1 to 100. Pages may contain fewer files when their metadata fills the byte budget. For the full list, start paging after the operation is terminal so the files have settled. `wait_for_result` accepts the same page arguments and keeps them for each poll. `next_action` carries the page arguments for an active operation, including on a stale receipt after a busy poll.

A direct `web_research` result includes `web_research.artifact_id` on any page while the integration can access the report in the Library. Compact receipts keep that link. Pass the ID to `get_artifact` for the JSON report.

When the report link is unavailable, a compact direct research receipt includes up to two source titles and URLs. A compact Chat result includes up to two research steps, with the Run ID and up to two links per step. URLs are preserved in full. The structured result retains the full source details when they fit.

Operation status includes up to 32,000 characters of the saved assistant reply. Read `structuredContent` when available. A true `assistant_message_truncated` flag indicates more text follows. If the receipt you read includes `next_assistant_message_offset`, pass that value as `assistant_message_offset` with the same operation ID to `get_status` or `wait_for_result`. Append the returned `assistant_message` and follow its next offset until it is absent or null. Offsets count Unicode code points after redaction. A compact text receipt can contain a shorter excerpt, so take the offset from the same receipt as the text you append. Reply and artifact paging can be used independently.

If a saved reply loses access to its source between pages, `get_status` and `wait_for_result` return `assistant_message_source_unavailable: true` and keep the operation status and eligible artifacts available. A single-message continuation through `get_conversation` reports `source_unavailable: true`. If the same source becomes available again, reuse the saved offset to continue the reply.

A compact text receipt also carries the operation ID, current state, model label, and available file IDs. A failed operation includes the error type, failed Run ID and a redacted explanation. The `error.message_truncated` flag marks a shortened explanation. When `details_truncated` is true, the structured receipt retains details such as media progress, soundtrack links and frozen media selections as space allows. Use `get_artifact` with the returned file IDs.

For video jobs, `media_jobs` reports the current revision, planned duration, completed and total segments, and the scheduler phase. A completed job includes `final_artifact_id` when the file is available to the integration, even when its metadata appears on another artifact page. Compact receipts carry up to four of these links in `media_outputs`, with the current artifact page's final files first. If `media_outputs_truncated` is true, consult the full structured `media_jobs` when available or set `artifact_limit` to four or fewer to see which files on each page are final outputs. Use `get_artifact` to retrieve the file by ID. When the result includes a composed soundtrack, `soundtrack_mixes[].video_artifact_id` identifies the finished film with audio.

Jobs with a scene plan include `media_jobs[].scenes` in scene order. Each scene reports its zero-based index, duration, status, and completed and total segments. If a scene is waiting for resources, its `resource_wait` identifies the Run and records the scheduler's reason when available. A failed scene can include its causal Run ID, error type, and redacted message under `error`, even while another scene is still running. For an interrupted Run, the message can come from its saved timeline. Progress notifications include completed, active, and failed scene counts.

If someone resumes a direct film or whole-recording avatar in AI Station, `get_status`, `wait_for_result` and `cancel` follow the new revision under the original operation ID. Run history includes the original submission, registered revisions, and their reused stages and prompt approvals. Reusing the original idempotency key reads the same operation. Only the Resume action in AI Station queues the additional work. For a film submitted with a registered model, Resume checks that model at the saved resolution before queuing the remaining stages.

When Chat is still waiting for a film or avatar, Resume on its media Task lets the same turn finish with the current revision. Earlier stages remain in Run history, and completed stages reused by the new revision keep their provenance.

When AI Station retries an image, video clip, short avatar, music or sound-effects render on the same Task, `get_status`, `wait_for_result` and `cancel` follow the latest attempt under the original operation ID. Earlier attempts remain in the Run history. A short avatar that starts with speech synthesis keeps the completed WAV available while the render retry determines the operation's outcome. A sound-effects retry also reports the new preview's progress. A retry that starts a separate Task after Stop has its own status in AI Station.

For `generate_video` and `animate_image`, choose `frames` for a short clip or `duration_seconds` for a film. A request that supplies both receives a `video_length_conflict` validation error, including when retrying with a previously used idempotency key.

For a direct Chat request such as `Generate a five-second video of Warsaw using Émeraude Motion.`, use the model name or exact ID shown in `list_models`. When two current video definitions share a name, even if one is unavailable, Chat asks for an exact ID. An unavailable registry choice returns an error with the requested name or ID before any replacement video is queued.

For a film, `composition_mode: "shots"` makes the shots independent. You can also pass `scenes` with a prompt and `duration_seconds` for each shot. Their durations must add up to the film duration. In `chat`, describe the independent shots and their timing in your request. The controller can pass that plan to the same film service. The station scheduler decides when each shot can run. A running shot keeps the operation in `running` while `resource_wait` identifies a queued sibling's blocker.

During a bounded wait, clients that request MCP progress notifications receive the operation state and aggregate media counts when a poll observes a change, including changes on the final poll. Notifications identify the observed waiting Run and its resource, even while another Run is active. A change in the waiting Run or resource type triggers an update. The numeric values report elapsed wait time capped at the requested total, in seconds. Use `media_jobs` in the result for each job's counts. Compact replies preserve the aggregate in `media_progress`, with completed and total counts for segments, stages or scenes when applicable. Scene counts also include running and failed scenes.

The `resource_wait` observation includes the affected Run ID, reason, and available memory figures. Compact receipts keep those fields and the observation time when recorded. For managed model loads, they also keep the requested GPU indices or the observed free and total memory on blocking devices, including the required memory when available. Wait progress names those devices and updates when the blocker moves to another GPU on the same Run. Shared startups can report `reason: "model_startup"` using a Run in the waiting operation. A private readiness Run includes its own check time. A same-account dependency uses the Run waiting for the model. Poll the same operation ID while the station scheduler handles admission.

For a film with a generated soundtrack, `soundtrack_mixes[].video_artifact_id` identifies the completed MP4 with audio, including when the file is on another artifact page or its producing Run is older than the receipt's Run list. `source_video_artifact_id` and `soundtrack_artifact_id` link the original video and separate WAV while they are eligible in the account's Library. Links can point to files from an earlier operation or a different artifact page. Musical scores carry `kind: "music"`. `generate_sound_effects` stays active while the WAV awaits its video preview, and `cancel` can stop the remaining work.

Compact receipts include up to four soundtrack mixes, with the current artifact page's mixes first. If `soundtrack_mixes_truncated` is true in the receipt you read, use the full structured result when available or request artifact pages with `artifact_limit` of four or fewer to see the mixes for each page's files.

Ask `chat` to generate a film and mix a musical score into it, or to add a generated score to a recognized, completed AI Station film selected in the conversation. The timeline accepts media up to five minutes. The score must cover the film's duration. AI Station saves the mix in an editable timeline and queues the existing CPU renderer. While this runs, `remaining_outcomes[].soundtrack` distinguishes scene effects from a musical score. A completed WAV remains available if mixing fails. For projects with multiple shots, narration or a full editorial workflow, you can request a Studio production.

For connection or tool errors, keep the HTTP `X-Request-ID` or the returned operation ID. The station log correlates it with the integration, Task, Run and artifact IDs. The acceptance audit event saves the original request ID with the operation, Task and Run when submission commits. This link survives a disconnect before the client receives its receipt. The operation result and the ordinary Run inspector carry the error details.

Operation receipts with a current status include `run_timing` for the Run identified there. It contains the Run's stored `queued_at`, `started_at` and `finished_at` timestamps. `execution_ms` is the elapsed wall time between the recorded start and finish and is null when that interval is unavailable. A workflow coordinator can finish while its child Runs are active. Follow the operation's `status` for the whole workflow. The correlated tool log includes the same timing and records the MCP request duration separately as `elapsed_ms`.

Use the optional `preferences.model` and `preferences.provider` for the conversation model. Default inference is local. A new conversation starts with the account's usable local preference or the built-in local choice when configured. It can also select a ready managed llama.cpp instance whose model file and logical definition match the current registry. If these choices supply no model, the station can select an enabled local provider that has a default model. If a saved llama.cpp default has left the registry, discovery and automatic selection check the remaining local choices. Automatic selection skips providers with a missing configured credential. An explicit choice of that provider or its model reports the setup error.

When you pass a discovered local model ID by itself, Chat uses the current provider if it advertises that ID or selects the single matching local provider. If multiple providers match and the current provider is outside that set, pass the intended provider key from `list_models` as `preferences.provider`.

To select a managed llama.cpp model, pass its discovered `llamacpp:…` ID as `preferences.model`. That ID selects the built-in local provider when `preferences.provider` is omitted, including when continuing a conversation. If the model is installed and unloaded, the scheduler prepares it as part of the Chat operation. Poll the returned operation ID while it loads. Stop cancels an unshared startup before dispatch. If another active conversation needs the load, the scheduler retains it for that conversation. Each account can inspect and stop only its own turns, including when another account uses the same model. An incompatible explicit provider or a model that has become unavailable returns a conflict.

If model startup fails after acceptance, `error.stage` is `model_startup` and `next_action.action` is `inspect_model_setup_in_ai_station`. Open `/runs/<run-id>` in AI Station using `next_action.run_id` to inspect the affected Run, then check the selected model in **Models**. When multiple turns share a model startup, each receipt points to a Run in its own operation.

To use an explicitly configured external provider, issue a Custom token with the `external_ai` grant and choose that provider with `"local_only":false`. With the `research` grant, `preferences.web_search` overrides the account's saved web-search choice for the turn.

The station accepts up to four active operations per integration and 12 per account. An operation keeps its slot while an owned Run is still stopping, including a video segment, Studio shot, or model loader on a linked Chat Task. This applies when Stop is requested through MCP or the browser. Protocol and download requests share 16 concurrent credential checks. Authenticated requests are limited to 120 per minute and eight in flight per integration, with up to 32 in flight across the application. Downloads can use up to seven of the eight integration slots and 31 of the 32 application slots, leaving capacity for protocol calls. Back off after HTTP 429 and follow the returned poll interval. The MCP admission limits apply before the ordinary station scheduler decides which tasks can run.

Settings lists current credentials first, followed by expired or revoked credentials that still have active operations. Use the AI Station browser UI to inspect or stop the work associated with a retired credential.

When you need explicit media control, select an installed image model by ID or unique name and call `generate_image` with a specialist-enabled credential.

```json
{
  "prompt": "A futuristic Warsaw skyline after dark",
  "model": "LUSTIFY v10",
  "width": 768,
  "height": 1024,
  "steps": 8,
  "idempotency_key": "warsaw-lustify-1"
}
```

Use the installed name shown in `list_models`, including built-in names such as Juggernaut XL. Name matching ignores case, including for accented letters. If more than one catalog entry matches the name, pass the exact model ID. `generate_image` validates the stated model and render settings before creating an operation. For a numeric argument outside the schema, read `fields[].constraint` for the rule, such as `{"multipleOf":32}` for image width. A Krea-specific rejection explains the applicable render limit in `error`. You can correct a rejected submission and reuse its idempotency key.

For a queued image render, `media_models` reports the catalog model ID, display name and recorded render settings. This includes built-in models such as Juggernaut XL and the RealESRGAN upscaler. A display-name change before rendering preserves the selected model ID and binding. The renderer records the display name in use when its Run is queued. Retrying a verified edit from the Run inspector uses the editing mode saved on the original Run.

Retries for `generate_image`, `edit_image` and `recompose_image` treat equivalent UUID spellings as the same model ID. If an older receipt was saved with a noncanonical UUID, retry once with the original spelling to update it. A different model ID or render setting requires a new key.

Before submitting, use `get_model_info` with the model ID and read `render_limits`. The `t2i`, `recompose` and `img2img` entries describe the controls accepted by Generate, Recompose and Edit when the model supports those modes. Numeric limits use the same minimum, maximum and alignment rules as submission. If `maximum_pixels` is present, width multiplied by height must stay at or below that limit. Runtime availability and scheduler admission still apply separately.

The same choice can be made in a natural-language `chat` message, such as `Generate an image using LUSTIFY v10 with 768x1024 resolution and eight steps.` For a direct request to generate one standalone image, an unavailable model or an ambiguous name returns an error before any image render is queued. If two current registry entries share a name, use the installed model's exact ID from `list_models`. An exact ID points to its own registry entry even if another model uses it as its display name. If an explicit render setting is rejected, `get_status.error.message` identifies the rejected value and the applicable limit. Successful selections appear under `media_models` with the producing Run ID, frozen model ID and supported dimensions, step count or frame count from that Run. For a composed request, describe the desired outputs in `chat` and let AI Station coordinate supported stages. If the configured workflows cannot produce a requested stage, check the reported limitation before choosing a different result.

Compact receipts include up to four frozen media selections. If `media_models_truncated` is true, use the full structured result when available or open the operation's Task in AI Station to inspect the Run settings.

## Select an image generation model

Send the user's image instruction to `chat` and let AI Station choose the
configured default when the user has left the choice open. If the user names a
specific render model, use `list_image_generation_models` to resolve its exact
ID or unique name. Capability names, runtime check names and the language-model
ID in `preferences.model` belong to separate fields. A chat receipt labels
its conversation model with `model_role: "language"`. Rendered model choices
are reported separately in `media_models`.

A standalone `Model:` field is treated as a model option and kept separate from
the text used to infer the requested output. The controller can fall back to the
captured default when the planner invents an automatic image model outside the
available choices. An unavailable or
ambiguous explicit selection produces a terminal `invalid_image_model` error
with `retryable: false`. Report the selection problem, check the catalog, and
submit a new request only after the user corrects the choice or delegates it.
Poll accepted jobs by operation ID and reuse the original idempotency key for
transport retries.

## Animate a speaking portrait

Call `list_models` with `{"category":"video"}` and look for `workload: "avatar"`. With the video, audio and artifact grants, call `generate_avatar` with `{"model_id":"<installed model UUID>","image_artifact_id":"<portrait UUID>","audio_artifact_id":"<WAV UUID>"}`. To use the station's default whole-recording engine, supply `"generation_profile":"sonic_whole_768_v1"` in place of the model ID. Check that default with `get_capabilities` and `{"check_runtime":"whole_avatar"}`. The check reports `available` when the Runner advertises availability and its recipe passes the same validation used at job submission. The whole-recording profile owns the resolution, steps and duration. An optional `speech_text` first generates a reading using the WAV as a voice reference.

Poll `get_status`. Whole-recording jobs report `completed_stages` and `total_stages` under `media_jobs`. A completed job returns `final_artifact_id` for its MP4 when the integration can access the file. Use `get_artifact` to collect its download metadata.

## Research and save a document

A `chat` operation with the research grant can return `research_steps` with source titles, public URLs and producing Run IDs. For one explicit search, call `web_research` with `{"query":"Python documentation on control flow","idempotency_key":"python-control-flow"}` and collect the sources with `get_status`. With an artifact grant, the operation also includes its JSON report. Use `list_artifacts` with `{"kind":"json"}` to find saved reports.

With document and artifact grants, call `create_document` with a `.md` or `.txt` filename and the text you want to save. For example, use `{"filename":"research-notes.md","content":"# Research notes\n\nSee the cited sources.\n","idempotency_key":"research-notes"}`. The returned Library record includes the original-file download URL and checksum.

## Work with speech and recordings

Use `generate_speech` with the text to speak and `reference_artifact_id` for an eligible Library voice recording. For example, pass `{"text":"Witaj z Warszawy","reference_artifact_id":"<Library artifact UUID>"}`. Collect the completed operation and pass the output artifact ID to `get_artifact` to receive the WAV or its authenticated download.

For an explicitly selected music model, call `list_models` with `{"category":"audio"}` and look for `workload: "music"`. Pass the chosen ID to `generate_music` with `{"model_id":"<installed model UUID>","caption":"Quiet piano","duration_seconds":10}`. The operation's `media_models` records the model ID, name and duration saved on the Run. Use a credential with the artifact grant to collect the WAV.

To check the default profile, call `get_capabilities` with `check_runtime` set to `music` or `sound_effects`. Both checks use the profile rules applied at submission. An available music profile includes `maximum_duration_seconds`, capped at the limit accepted by `generate_music`.

With audio and artifact grants, call `get_capabilities` with `{"check_runtime":"transcription"}` before submitting a recording. An available `runtime_observation` includes `input_mime_types` for the formats the current Runner can transcribe. A legacy Runner that reports a usable profile without a format list supports WAV. Upload and transcription still validate each recording.

To transcribe through `chat`, pass the recording in `input_artifact_ids` and ask for a transcript. Poll the operation for `transcriptions`, which contains the text, detected language, duration and producing Run ID for each completed transcribe step. These entries share a 32,000-character inline limit in execution order. Each entry includes `artifact_ids` for its accessible TXT, SRT and JSON files, even when those files are on another artifact page.

For direct control, call `transcribe_audio` with `{"audio_artifact_id":"<Library artifact UUID>","language":"pl"}`. The completed operation includes `transcription.text`, the detected language, the recording duration and the same file links. Compact text receipts share up to 512 characters of transcript excerpts across their entries. Inline results set `truncated` when text exceeds the applicable limit. Pass the `txt`, `srt` or `json` ID to `get_artifact` for the complete text, timed subtitles or segment report.

Inline text requires a matching TXT record in the Library. If the TXT becomes unavailable or its saved checksum differs from the transcript, that entry reports `source_unavailable: true` and empty text. The operation retains its recorded outcome and still links any eligible SRT and JSON files. Restoring the matching TXT makes its inline text available again.

To ask a question about a recording, attach it and send the question through `chat`. AI Station transcribes it locally and builds the answer from the verified TXT using the provider selected for that turn. If the provider changes before the answer is prepared, the transcript stays in the Library and the answer Run reports the change. If the TXT leaves the Library before the answer Run starts, that Run reports an unavailable source.

Answers and clarifications derived from that transcript retain its source reference. If the TXT is withdrawn, MCP keeps the operation status and history position and withholds the dependent text. Later turns can use the saved text while the source remains eligible and the credential has the Audio and Artifacts grants.

## Use actual files

Call `get_artifact` with an artifact ID from the operation. PNG, JPEG, and WebP images and WAV and MP3 audio up to 704 KiB can be returned as standard MCP media content. PDF, Markdown, text, CSV, JSON and SRT in that size range can be returned as MCP embedded resources with the original bytes. The size budget leaves room for base64 and metadata within common 1 MiB event limits. When the complete response exceeds that budget, use its authenticated download URL. Larger images can return a labelled JPEG preview. Use `delivery: "download"` to request the metadata and download URL directly.

For a cached preview, `get_artifact` loads the JPEG and checks that both edges fit within 480 pixels. If the preview is unavailable or unsuitable, the result gives the authenticated original download.

If AI Station cannot check the original file, `get_artifact` returns a tool error with `status_code: 404` and the original URL returns HTTP 404. An inline read failure for an original also returns a tool error with `status_code: 404`.

AI Station rechecks the bearer and Library record after reading an inline original or preview. If access changed during the read, `get_artifact` returns the tool error before including any media or resource content.

`download_url` serves the Library original and supports video, full-size audio, large documents, archives and other files. Send the same Bearer credential in the HTTP `Authorization` header. The HTTP download checks the saved size and SHA-256 before sending headers. A mismatch at that point returns HTTP 409. The quoted SHA-256 in `ETag` identifies the verified original for `Range` and `If-Range` requests.

After download admission, file verification and opening share a 30-second preparation budget. If preparation is still running at that deadline, AI Station returns HTTP 503 with `Retry-After`. The worker keeps its download slot until preparation ends and closes any unused file before releasing the slot. Retry the same URL with the same bearer and any range headers.

The `get_artifact` tool has a separate two-second budget for reading the result and rechecking the Library. If a read stalls or its eight slots are full, the tool returns `status_code: 503`. Retry with the same artifact ID. A pending worker keeps its slot until it exits. Library listing and authenticated original downloads remain available through their own paths.

After opening the verified file, AI Station rechecks the credential, endpoint and Library record before sending any original-file headers. This check also applies to HEAD and ranges. If authorization takes longer than one second, AI Station returns HTTP 503 with `Retry-After` and closes the opened file.

AI Station checks the descriptor's identity before sending response headers or bytes. If the file changes during delivery, AI Station interrupts the response and records `original_changed`. Fetch the file again after restoring the Library original.

AI Station watches for a disconnect from download preparation through delivery. If the client disconnects during verification or opening, the request ends promptly and the worker keeps its slot until it has closed any unused file. After the worker hands over the file, the request closes it on disconnect or after a response write stalls for 30 seconds. A download that keeps making progress can run longer. Retry from the last received byte using the same `ETag`, then compare the completed file with the Library SHA-256. The control-plane `mcp_artifact_interrupted` event carries the request ID and interruption reason.

The compact text receipt retains the original file's ID, size, SHA-256 and download URL. An inline preview is labelled `embedded: "preview"` in that receipt so a text-oriented client can retrieve the full-resolution file.

`list_artifacts` and `get_artifact` include the producing Run and, when they belong to the calling integration, the originating operation and conversation. That also links completed Studio takes to the operation that produced them. Account-owned Library files from another integration can still be shared within the account under its artifact grant. The other integration's operation and conversation IDs stay private.

To page through the Library, pass the `before` and `before_id` from `list_artifacts.next_before` and keep the same `kind` filter. This keeps your place when new files arrive or items from earlier pages move to Trash. Pages can contain fewer files than `limit` when their metadata fills the response budget. A missing or `null` cursor marks the end. Clients using offset pagination can pass `next_offset` as `offset`.

Verified image edits become available through MCP when the edit coordinator accepts them. If you retry an edit on its original Task while Chat is still waiting for the result, Chat uses the current attempt's review to finish the turn. Earlier attempts remain in the Run history. Inspect pending and rejected attempts in AI Station.

Reusing a file from an earlier turn requires the artifact grant. This includes generated results and files attached in the browser. AI Station checks Library eligibility when the follow-up is queued and again before planning or using the reference. Stages within one turn can share their own eligible outputs under the stage capabilities. AI Station checks those outputs again before planning and queuing the next stage. Retrieval and downloads require the artifact grant.

Chat can quote an earlier transcript with the Audio and Artifacts grants, or an earlier agent result with the Agents and Artifacts grants. Later replies and rolling summaries carry those source requirements forward when they reuse the recorded context. If a saved reply or summary includes an unavailable source, a fresh follow-up uses the eligible conversation history. If access changes after a planner, summary or reply has queued, submit a new follow-up to refresh the context.

MCP follow-ups retain the typed text of browser messages. With the Documents and Artifacts grants, Chat can read an eligible browser attachment through the Library, including a text file or a PDF with extractable text. Automatic MCP summaries use the typed conversation text.

During a turn, AI Station rechecks saved document reads before planning and before sending a final reply to the completion provider. If a source is withdrawn, the planner can ask for a current copy.

A video can report its measured duration from the frame count and frame rate recorded at publication. Station backups and their reports require the authenticated administration surface.

For clients with a trusted local execution step, the optional download helper can stage a verified original for attachment. The client operator creates an empty private staging directory with mode `0700` on Unix, then configures `AI_STATION_MCP_ENDPOINT`, `AI_STATION_MCP_DOWNLOAD_DIR` and `AI_STATION_MCP_TOKEN` in the trusted process environment. Pass the `id`, `size_bytes` and `sha256` from `get_artifact` as the three arguments.

On a Linux workstation with the AI Station Debian package installed, use the bundled Python and script.

```bash
/usr/lib/ai-station/python/bin/python3 -IB /usr/lib/ai-station/scripts/mcp_artifact_download.py \
  "$artifact_id" "$size_bytes" "$sha256"
```

On a separate client host, use a Python interpreter with `httpx` and the script from the reviewed AI Station checkout.

```bash
python scripts/mcp_artifact_download.py "$artifact_id" "$size_bytes" "$sha256"
```

The helper prints the local path after verifying the full size and SHA-256. It requires loopback HTTP or trusted HTTPS. Use a directory restricted to the client account for all four slots, each capped at 2 GiB. After confirming receipt, remove the staged file and its now-empty `ai-station-download-N` slot.

The helper preserves the original container when staging an M4A, Ogg, WebM audio, or FLAC recording. It gives the staged file the corresponding extension from the authenticated download's media type.

Published Excel workbooks, Python source files, and Git diffs stage with `.xlsx`, `.py`, and `.diff` extensions. The helper chooses these extensions from the authenticated media type and preserves the verified original bytes.

A connection timeout, interrupted request or interrupted response before the first file byte can be retried from byte zero. After receiving some of the file, the helper uses `Range` and `If-Range` with a strong ETag to resume. If the ETag is missing or weak, it requests the full original again. Temporary TCP failures, including connection refusals while AI Station restarts, use a one- or two-second delay according to the attempt. A TLS verification or network permission failure ends the transfer.

For HTTP 429, 502, 503 or 504, the helper accepts `Retry-After` as a delay in seconds or an HTTP date when the wait fits within the remaining time. For 502, 503 or 504 without that header, it waits one second before the first retry or two seconds before the second. All retries share a limit of two additional requests and a ten-minute transfer deadline per invocation, including time spent waiting for headers or bytes.

If AI Station sends a full response, the helper starts writing that response from byte zero. Before publishing, the helper reads the staged file and compares its size and SHA-256 with the Library metadata. Verification shares the transfer's time limit. A read or response-close error can resume within the same retry budget. If the error occurs after the last expected byte, the helper publishes only when verification succeeds. AI Station checks the credential and Library record again after verifying an original on disk and before sending the response. An authorization denial ends the transfer. After a terminal error, the helper tries to remove the partial file once it has verified that the staging paths are still private.

Completed files staged by the current helper expire 24 hours after publication. A subsequent download reclaims an empty abandoned slot after 24 hours, or a partial file after 24 hours without writes and once its transfer lock has been released. The helper keeps a small `.ai-station-download.lock` file in the directory to coordinate reservation, publication and cleanup. For an idle directory, run the local cleanup command with the same `AI_STATION_MCP_DOWNLOAD_DIR`. It only needs the staging directory. Before publishing an attachment, the helper checks that the staging directory and reserved slot are still private and that the partial file matches the file used for the verified download. If a local file replaced the partial during a transfer, the transfer fails and leaves the replacement for inspection. An expired partial can be reclaimed after private permissions are restored.

```bash
python scripts/mcp_artifact_download.py --prune-expired
```

The operator owns cleanup of legacy files. Confirm a legacy transfer has exited before removing its partial file and slot. [Download helper](../scripts/mcp_artifact_download.py)

`upload_artifact` accepts base64-encoded images, audio recordings, and supported PDF, text or Markdown files. The decoded upload limit is 1 MiB. Text and Markdown also have the Library's 256 KiB limit. The tool returns `status_code: 413` when the upload exceeds a file limit. The Streamable HTTP request body has its own 2 MiB limit and returns HTTP 413 when exceeded. Provide a filename, `kind`, `data_base64`, and an idempotency key if the client may retry.

Retry the same upload with its original key if the response is lost. After a transaction error, AI Station checks whether the new Library record committed before reclaiming files from that attempt. A committed upload keeps its original file and receipt.

After admission, the entire body of an MCP request passed to the SDK must arrive within 30 seconds. HTTP 408 means the server timed out before accepting a tool invocation. Retry the complete request. A tool's requested result wait starts after the body arrives.

If the connection closes before the body arrives in full, AI Station discards the request before tool dispatch. If you lose the connection after sending the full request, use the original idempotency key when retrying to recover any operation that was accepted.

After admission, each protocol response write has a 30-second budget. A stalled or closed write ends the exchange and releases its request slot. Use the original idempotency key to recover a missing submission receipt, or poll the same operation ID when you already have it. The `mcp_protocol_interrupted` diagnostic records the request ID and interruption reason. Settings continues to show the last completed response.

Early protocol errors and original-download errors have the same per-write budget. If the connection closes or a write stalls, the `mcp_http_failure_interrupted` event records which surface was affected and the request ID.

If MCP returns HTTP 400 for malformed JSON or an invalid JSON-RPC envelope, check the JSON-RPC error code and use the `X-Request-ID` header to correlate the response with Settings diagnostics. These errors carry a server-written message and no submitted field values.

Pass the returned ID to `chat`, for example `{"message":"Which cities does the document list?","input_artifact_ids":["<returned-id>"]}`. AI Station links the file from the message in the browser and preserves the Library record. Reading a document through `chat` requires the document and artifact grants. You can also pass Library IDs for larger inputs after uploading them through the normal AI Station UI.

## Hermes Agent

In the Hermes profile that will use AI Station, add only the following entry to the existing `mcp_servers` mapping. Set `AI_STATION_MCP_TOKEN` in that profile's protected `.env` or configured secret source. Use restrictive permissions on the file. Keep the placeholder in YAML and keep the actual token out of prompts, chat history, source control and shell command arguments.

```yaml
mcp_servers:
  ai_station:
    url: "http://127.0.0.1:8765/mcp"
    headers:
      Authorization: "Bearer ${AI_STATION_MCP_TOKEN}"
    tools:
      include:
        - chat
        - get_status
        - wait_for_result
        - get_artifact
        - cancel
        - get_capabilities
        - upload_artifact
```

Run `hermes mcp test ai_station` in that profile and confirm the expected tool list. Use a fresh session or `/reload-mcp` where supported. The installed Hermes client inspected for this work was `v0.23.5` at `a428f5344f`. It resolves header variables and maps native MCP image and audio blocks to local `MEDIA:` files. It also saves embedded documents to its local cache and reports their paths. Isolated tests used that client to submit the Warsaw request, reconnect for a watercolor revision, and animate the verified revision. They verified the cached PNG, WAV and Markdown files against their Library hashes. The tests used in-process HTTP and synthetic media executors. Hermes owns messaging and forwarding. WhatsApp delivery still requires a live check. [Hermes MCP feature guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) · [Hermes integration guide](https://hermes-agent.nousresearch.com/docs/guides/use-mcp-with-hermes)

For a download-only result, an approved same-host Hermes workflow can call the helper above and use its returned path in a `MEDIA:` line. Give the execution step only the three artifact metadata arguments and leave endpoint, credential and staging directory in the operator-controlled environment. For profiles with strict media delivery, use that dedicated directory in `gateway.media_delivery_allow_dirs`. The installed client's path validator and attachment parser accepted a staged synthetic MP4 in the isolated test.

### Suggested Hermes instruction

> For requests for local media, use AI Station `chat` first and give it the user's complete natural-language request. Omit a model override unless the user requested one. Resolve an explicit render model with `list_image_generation_models`. Treat `invalid_image_model` as a terminal selection error and avoid guessing replacements. Keep separate AI Station conversation IDs for separate users and conversations. Reuse the idempotency key for retries, poll accepted operations with `get_status`, and describe pending, failed or completed states from the actual result. When collecting multiple files, start `get_status` with `"artifact_cursor": {}` and pass each returned `next_artifact_cursor` back as `artifact_cursor` until you have the requested files or reach the end. Use `get_artifact` and send the attached media to the originating conversation. If it reports `embedded: "preview"`, use the approved download helper to stage the full-resolution original. Send it with `[[as_document]]` and its staged `MEDIA:` path. If only the preview can be sent, label it as a preview and tell the user the original is available in AI Station. When the result includes `soundtrack_mixes`, use each mix's `video_artifact_id` to get the finished film with audio. For a completed film or avatar job, find its `final_artifact_id` in `media_jobs` or the compact `media_outputs` list. Include the source clip or separate audio stem if the user asks for it. Use a specialist tool when explicit settings require it. Let AI Station orchestrate each stage, including stages backed by ComfyUI or another local runtime, and deliver the files it produces.

In a Hermes profile dedicated to local image generation through AI Station, add `image_gen` to the existing `agent.disabled_toolsets` list. Merge the entry into the profile's existing configuration.

```yaml
agent:
  disabled_toolsets:
    - image_gen
```

Hermes applies this profile setting across its surfaces and strips its built-in `image_generate` tool. AI Station tools are registered in the separate `ai_station` toolset. If a surface has an explicit MCP server selection in `platform_toolsets`, include `ai_station` in that surface's list. The `mcp_servers.ai_station.tools.include` list selects which AI Station tools to expose.

## Codex and Claude Code

Load `AI_STATION_MCP_TOKEN` from a private credential store or protected file into the client process environment. Keep the secret value out of configuration snippets, command arguments, shell history, and source control.

For Codex, add this entry to the Codex configuration and provide the environment variable to the Codex process. `codex mcp list` reports the configured server. `enabled_tools` can further narrow the client-visible tools. [Codex MCP configuration](https://developers.openai.com/codex/mcp)

```toml
[mcp_servers.ai_station]
url = "http://127.0.0.1:8765/mcp"
bearer_token_env_var = "AI_STATION_MCP_TOKEN"
enabled_tools = ["chat", "get_status", "wait_for_result", "get_artifact", "cancel", "get_capabilities"]
```

For Claude Code, use an `mcpServers` entry with `type: "http"` in `.mcp.json` and give the process access to `AI_STATION_MCP_TOKEN`. Inspect the connection using `claude mcp list` or `/mcp`. [Claude Code MCP configuration](https://code.claude.com/docs/en/mcp)

```json
{
  "mcpServers": {
    "ai_station": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer ${AI_STATION_MCP_TOKEN}" }
    }
  }
}
```

For a generic client, enable Streamable HTTP and set the endpoint. Store the token in the client's private credential store and use it to supply the `Authorization: Bearer` header. Use environment variable expansion when the client supports it. Negotiate MCP and list tools before invoking them. Cursor versions that support HTTP MCP and headers can use the equivalent `mcpServers` entry. See [Verification and owner acceptance](#verification-and-owner-acceptance) for what the tests cover and what to verify on your own installation.

## Troubleshoot

| Symptom | Check |
| --- | --- |
| HTTP 401 | Check that the station is enabled and the integration token is current. A browser cookie cannot authorize an MCP call. |
| HTTP 400 or 403 at connection | Use the exact displayed host and port. Use the approved private HTTPS endpoint for remote access. |
| HTTP 503 with `Retry-After` | Wait for the specified interval and retry. Initial credential checks and the check after a POST body each have a two-second deadline. A pending check keeps its slot until the worker finishes. Keep the same idempotency key when retrying a submission. Use `X-Request-ID` to find the failed request in the control-plane log. |
| HTTP 200 with tool `status_code: 503` | Retry `get_status`, `wait_for_result` or `cancel` with the same `operation_id`. For a submission that included an idempotency key, reuse that key. Refresh Settings diagnostics to find the request ID and tool status. |
| HTTP 200 with tool `status_code: 500` | Use `X-Request-ID` to find the `mcp_tool_failed` event for the tool and error class in the control-plane log. Retry a status read with the same operation ID. If retrying a keyed submission, reuse its idempotency key. |
| HTTP 503 reporting a missing MCP transport | Check the control-plane log for the missing import and repair the control-plane installation with the reviewed image. Browser Chat and Settings remain available. Existing integration credentials can reconnect after restart. |
| MCP is enabled and Settings asks for private HTTPS | Configure an approved private HTTPS endpoint in Access. For the packaged control plane behind a trusted TLS proxy, turn off the plaintext LAN listener. |
| A tool is missing or rejected | Check the station credential profile and capability list, then the client's own filters. |
| No model or runtime is ready | Choose a local conversation model and complete the normal model setup in AI Station. |
| An operation is still active | Poll the existing operation ID. The Run timeline shows its wait state, approvals and error details. |
| The result contains a preview or link | Fetch the original with the same Bearer header. Keep it in your client's private directory before attaching it. |

The private HTTPS endpoints in **Settings → Integrations → MCP Server** come from the access allowlist. The displayed URL uses the browser's canonical spelling, including a lowercase hostname and an omitted default port of 443. When you open Settings through an approved private address, the status reflects that connection's Host and HTTPS ingress checks. If it reports unavailable, check the proxy's socket peer and HTTPS forwarding configuration. With the plaintext LAN listener enabled, open Settings through the approved direct HTTPS endpoint to check its status.

Select **Refresh diagnostics** after running your client's MCP connection check. The current credential shows the latest diagnostic with its time, HTTP status and request ID. For a protocol POST, Settings records the diagnostic when the server finishes the response. For an artifact download, it records when the response headers are ready. A rejected tool call can show HTTP 200 alongside a tool error code and the tool's name if it appears in the server catalog. For a validation error, read the tool response to see which argument needs correction. For an unknown argument, `fields[].path` identifies the object that contains it. For deeper troubleshooting, look up the same request ID in the control-plane log. The `mcp_artifact_response` event records the integration, artifact, HTTP method and status, and time from authentication to response headers. The diagnostic record stays in the control-plane process for up to 24 hours and clears from Settings when the credential is rotated or revoked. Confirm the expected tool list in your client to verify protocol negotiation.

## Verification and owner acceptance

The [automated HTTP and SDK loopback tests](../backend/tests/test_mcp_loopback.py) exercise the server with an MCP SDK client, including tool calls and original-file delivery. Backend fixtures use isolated databases, the canonical scheduler and fake executors where described. These tests do not qualify the Codex, Claude Code or Cursor UI, a deployed private HTTPS endpoint, a local model, a messaging gateway or Windows/WSL. Verify those separately before relying on them. See the [0.9.0 release notes](releases/0.9.0.md) for the scope of the Linux Hermes check.

The owner decides when a review instance and a disposable Hermes profile can be used for live qualification. Use a separate station data root, port, Compose project and test account. Keep the current station, existing gateway sessions, private WhatsApp credentials and unrelated workloads untouched. The owner or reviewer should capture the client and server versions, chosen model, operation and Run IDs, timestamps and artifact hash, with prompts and credentials omitted from shared logs where possible.

1. On the review host, use a separate Compose project such as `ai-station-mcp-review`, a free published port such as `AI_STATION_PORT=18765`, an empty dedicated `AI_STATION_DATA_HOST_PATH`, and the socket directory of the dedicated review Runner as `AI_STATION_RUNNER_SOCKET_DIR`. Set any installed runtime and GPU selections through normal review-instance setup. Enable MCP and create a short-lived test credential. Use `hermes mcp test ai_station` against the review endpoint. Separately run the SDK test suite and connect the installed Codex client or Claude Code using a temporary user-approved configuration. For private access, repeat initialization and an original-file download through the approved HTTPS origin with certificate verification enabled. For an original larger than 16 bytes, record the ETag from the full response and send authenticated requests for `Range: bytes=0-15` and `Range: bytes=16-` with that ETag in `If-Range`. Confirm both responses are HTTP 206 and the combined bytes match the Library's SHA-256. Check that MCP Settings reports the private endpoint as available. In the isolated review configuration, confirm that removing proxy trust makes the private view unavailable and that the forwarded MCP request is denied.
2. On a confirmed owner-approved WhatsApp test conversation, ask Hermes for a photorealistic futuristic Warsaw at night. Record initiation through `chat`, the generated Library artifact, the retrieved image hash and actual receipt of the attached file. If MCP returns `embedded: "preview"`, stage the full-resolution original with the helper. Use Hermes' `[[as_document]]` directive with the staged `MEDIA:` path to request original-file delivery. Compare the received file's SHA-256 with the Library digest.
3. In the same WhatsApp conversation, request a watercolor revision. Confirm the same station conversation ID and the previous image as the accepted input. Collect the verified revision and compare its download hash with the new Library artifact. In the approved video window, ask to animate the latest image for five seconds and check that the animation Run uses the verified revision. If the review station has Krea or SVI Pro configured, use the model entry's `runtime_check` value and record the engine's reported state beside the installed model ID. Request the configured LUSTIFY model with 768×1024 and eight steps and compare `get_status.media_models` with the frozen settings in the Run inspector. Then request a width of 769 with the same installed model. Capture the reported dimension limit and confirm in the Run inspector that the second operation queued no render. If the named model is unavailable, record that result and check that the operation queued no replacement.
4. Request an image, animation and soundtrack as one message. Check stage provenance, composition and artifact delivery. Follow `soundtrack_mixes[].video_artifact_id` and verify that the downloaded MP4 contains audio and matches its Library hash. Repeat with an explicitly generated musical score if the local music runtime is approved. Check `kind: "music"` and both source links. If a stage is unavailable, record its `failed_steps` entry and verify that completed files are still retrievable.
5. Start a ten-second video job in the authorized window. Confirm the first response returns an operation ID, reconnect Hermes, and recover its status. Retry with the same idempotency key. Confirm one submission and follow the duration, segment counts and final file in `media_jobs`. Verify the delivered file against its Library hash. If a review-instance restart is authorized, record the operation and active Run IDs before restarting, then query the same operation and replay the same idempotency key. Record the recovered artifact hash or the canonical interruption reason and confirm that the replay created no additional Run.

### Verify account isolation and capability grants

1. In the first review account, use MCP to create a conversation and complete an operation with a Library output. Save the conversation, operation and artifact IDs and confirm that the first credential can read all three.
2. In a second named review account, create a Custom credential with Text and Artifacts. Connect with that credential and call `get_conversation`, `get_status` and `get_artifact` using the respective IDs from the first account. Record denials and confirm each response withholds the first account's content.
3. Use the same second-account credential to call `generate_image` directly through the SDK. Then ask `chat` to generate an image with a new idempotency key and poll the returned operation if the request was accepted. Capture the capability denial from each entry point. Check the Run inspector for the Chat task and confirm it created no image Run.

### Verify resource contention and Stop

1. Before using reserved review GPU capacity, run the three fixture cases below from a disposable checkout with the locked environment. They exercise MCP against the canonical scheduler with synthetic resource telemetry and a fake Runner.

   ```bash
   .venv/bin/python -m pytest -q \
     backend/tests/test_mcp_worker.py::test_mcp_video_observes_resource_wait_and_never_dispatches_early \
     backend/tests/test_mcp_transport.py::test_mcp_wait_tracks_gpu_blocker_changes_on_the_same_managed_load \
     backend/tests/test_mcp_worker.py::test_cancel_during_dispatch_and_runtime_failure_use_the_canonical_cleanup
   ```

2. With the owner's approval for live GPU contention, use two disposable video submissions on the same review GPU. Use a preset already verified in the review station and distinct idempotency keys. Submit the first through MCP and wait until its generation Run is running. While that Run still holds the resource, submit the second through MCP. Poll both operation IDs with `get_status` and record their Run IDs and the second operation's `resource_wait` reason, Run ID and GPU observation when available. Confirm that the waiting Run stays out of execution until the scheduler admits it. Allow the first Run to finish, then confirm that the second resumes and completes under its original operation ID. If the scheduler admits both concurrently, record that the chosen workload did not reproduce contention.
3. During an approved Stop test, submit a separate disposable generation through MCP and wait for its generation Run to enter `running`. Call `cancel` twice with the same operation ID. Poll to terminal `canceled`, check the Run inspector for a single Stop event on each targeted Run, and confirm the canceled work released its resources. For the simulated failure in the fixture above, record the terminal `failed` receipt, its error details and the scheduler's released locks. The installed runtime stays under its normal configuration during the test.

Revoke the test credentials, stop the review helpers, and preserve the redacted evidence before removing temporary fixtures. Record installed package, live inference, messaging and fixture results with their respective provenance.
