"""Typed MCP catalog and capability checks, independent of wire serialization."""

from dataclasses import dataclass
from typing import Callable

from app.mcp_catalog import (
    CapabilityRequest,
    ConversationDetail,
    ConversationList,
    ModelDetail,
    ModelList,
    get_conversation,
    get_model_info,
    image_generation_choices,
    list_conversations,
    list_models,
    readiness,
)
from app.mcp_operations import Chat, ToolArguments, enqueue_chat
from app.mcp_results import (
    OperationRequest,
    StatusRequest,
    WaitRequest,
    get_operation,
    request_operation_stop,
)
from app.mcp_specialists import (
    AnimateImage,
    EditImage,
    GenerateAvatar,
    GenerateImage,
    GenerateMusic,
    GenerateSoundEffects,
    GenerateSpeech,
    GenerateVideo,
    RecomposeImage,
    TranscribeAudio,
    UpscaleImage,
    avatar_job,
    effects_job,
    image_job,
    music_job,
    specialist_submission,
    speech_job,
    transcription_job,
    video_job,
)
from app.mcp_transfer import (
    ArtifactList,
    ArtifactRequest,
    Document,
    Upload,
    artifact_payload,
    create_document,
    list_artifacts,
    upload_artifact,
)
from app.mcp_workflows import (
    AgentChange,
    AgentDetail,
    AgentDraft,
    AgentEdit,
    AgentList,
    CreateProject,
    Research,
    StudioWorkflow,
    create_agent,
    create_creative_project,
    edit_agent,
    get_agent_status,
    list_agents,
    pause,
    research_job,
    run_agent,
    studio_job,
)


@dataclass(frozen=True)
class Tool:
    arguments: type[ToolArguments]
    description: str
    handler: Callable
    capabilities: frozenset[str] = frozenset()
    write: bool = False
    specialist: bool = False
    mutate_operation: Callable | None = None

    def exposed(self, identity):
        return identity.capabilities.issuperset(self.capabilities) and (
            not self.specialist or identity.profile in {"extended", "custom"}
        )


def operation_tool(arguments, description, mutate, capabilities=frozenset(), *, specialist=False):
    def handler(session, control, identity, args, origin):
        operation = mutate(session, control, identity, args)
        return get_operation(session, control, identity, operation.id, origin=origin), None

    return Tool(
        arguments,
        description,
        handler,
        capabilities,
        write=True,
        specialist=specialist,
        mutate_operation=mutate,
    )


def _get_status(session, control, identity, args, origin):
    page = args if isinstance(args, StatusRequest) else None
    return get_operation(session, control, identity, args.operation_id, origin=origin, page=page), None


def _stop(session, control, identity, args):
    return request_operation_stop(session, control, identity, args.operation_id)


def _get_artifact(session, control, identity, args, origin):
    return artifact_payload(session, control, identity, args.artifact_id, origin, args.delivery)


def _capabilities(session, control, identity, args, origin):
    return {
        "preferred_tool": "chat" if "text" in identity.capabilities else None,
        "profile": identity.profile,
        "capabilities": sorted(identity.capabilities),
        "tools": [name for name, tool in TOOLS.items() if tool.exposed(identity)],
        "external_inference_opt_in": "external_ai" in identity.capabilities,
        "readiness": readiness(session, identity, args.check_runtime),
    }, None


TOOLS = {
    "chat": operation_tool(
        Chat,
        "Preferred entry point. Send a natural-language request to the AI Station assistant. "
        "It chooses models and tools and schedules work. Continue with the returned conversation ID. "
        "For image generation, send the user's instruction without adding a model unless explicitly requested. "
        "Use list_image_generation_models for exact render model choices; preferences.model is the language model. "
        "Poll the returned operation instead of resubmitting it. Respect terminal errors and never guess model names. "
        "Reuse the same idempotency key when retrying the same request.",
        enqueue_chat,
        frozenset({"text"}),
    ),
    "get_status": Tool(
        StatusRequest, "Read operation status and page through its saved reply and files.", _get_status
    ),
    "wait_for_result": Tool(
        WaitRequest,
        "Wait briefly for a result and optionally select a saved reply or artifact page. "
        "Poll again if the operation is active.",
        _get_status,
    ),
    "get_artifact": Tool(
        ArtifactRequest,
        "Retrieve an owned Library artifact as compatible MCP image, audio or embedded document content. "
        "Use the authenticated download for large files, full-resolution originals or metadata-only requests.",
        _get_artifact,
        frozenset({"artifacts"}),
    ),
    "cancel": operation_tool(OperationRequest, "Request Stop for an accepted operation.", _stop),
    "get_capabilities": Tool(
        CapabilityRequest,
        "List tools, grants and supported runtime checks. Optionally check one granted local runtime. "
        "Capability and runtime names are not model IDs.",
        _capabilities,
    ),
    "list_image_generation_models": Tool(
        ToolArguments,
        "List exact local text-to-image model choices and the configured automatic default. "
        "Call only when a specific rendered image model is requested or needs correction.",
        image_generation_choices,
        frozenset({"images"}),
    ),
    "upload_artifact": Tool(
        Upload,
        "Import a small image, recording or document into your Library for use in chat.",
        upload_artifact,
        frozenset({"artifacts"}),
        write=True,
    ),
    "list_artifacts": Tool(
        ArtifactList,
        "List available artifacts in your Library. Follow next_before for older files.",
        list_artifacts,
        frozenset({"artifacts"}),
        specialist=True,
    ),
    "list_conversations": Tool(
        ConversationList,
        "List conversations created by this integration. Filter by archived and follow next_before for older conversations.",
        list_conversations,
        frozenset({"text"}),
        specialist=True,
    ),
    "get_conversation": Tool(
        ConversationDetail,
        "Read submitted messages and completed replies from this integration's conversation. "
        "Use operation_id with get_status and input_artifact_ids with get_artifact when available. "
        "Follow next_before for older messages. To continue a long message, pass its id as message_id "
        "and next_character_offset as character_offset.",
        get_conversation,
        frozenset({"text"}),
        specialist=True,
    ),
    "list_models": Tool(
        ModelList,
        "List configured models in this integration's categories. Use next_cursor to continue.",
        list_models,
        specialist=True,
    ),
    "get_model_info": Tool(
        ModelDetail,
        "Read model metadata, including image render limits. "
        "Optionally check a landscape or portrait format for a registered SVI Pro model.",
        get_model_info,
        specialist=True,
    ),
    "create_document": Tool(
        Document,
        "Save supplied text or Markdown as a Library document.",
        create_document,
        frozenset({"documents", "artifacts"}),
        write=True,
        specialist=True,
    ),
    "create_creative_project": Tool(
        CreateProject,
        "Create a brand or editorial identity in Creative Studio.",
        create_creative_project,
        frozenset({"studio"}),
        write=True,
        specialist=True,
    ),
    "create_agent": Tool(
        AgentDraft,
        "Prepare a disabled agent draft for review in AI Station.",
        create_agent,
        frozenset({"agents"}),
        write=True,
        specialist=True,
    ),
    "list_agents": Tool(
        AgentList,
        "List the current account's agent definitions. Pass next_after to continue.",
        list_agents,
        frozenset({"agents"}),
        specialist=True,
    ),
    "get_agent_status": Tool(
        AgentDetail,
        "Read the status of an agent owned by this account.",
        get_agent_status,
        frozenset({"agents"}),
        specialist=True,
    ),
    "update_agent": Tool(
        AgentEdit,
        "Update a paused agent's name and goal. Review it in AI Station before enabling.",
        edit_agent,
        frozenset({"agents"}),
        write=True,
        specialist=True,
    ),
    "pause_agent": Tool(
        AgentChange,
        "Pause future agent scheduling through the ordinary lifecycle service.",
        pause,
        frozenset({"agents"}),
        write=True,
        specialist=True,
    ),
}

for name, schema, description, scope, creator in (
    (
        "generate_image",
        GenerateImage,
        "Generate an image with explicit local model and image settings.",
        {"images"},
        image_job("t2i"),
    ),
    (
        "edit_image",
        EditImage,
        "Edit and verify the changes against the selected Library image references.",
        {"images", "artifacts"},
        image_job("img2img"),
    ),
    (
        "recompose_image",
        RecomposeImage,
        "Recompose a scene using explicitly selected Library image references.",
        {"images", "artifacts"},
        image_job("recompose"),
    ),
    (
        "upscale_image",
        UpscaleImage,
        "Upscale one existing Library image.",
        {"images", "artifacts"},
        image_job("upscale"),
    ),
    (
        "generate_video",
        GenerateVideo,
        "Generate a local video. Choose frames for a clip or duration_seconds for a film.",
        {"video"},
        video_job,
    ),
    (
        "animate_image",
        AnimateImage,
        "Animate a Library image. Choose frames for a clip or duration_seconds for a film.",
        {"video", "artifacts"},
        video_job,
    ),
    (
        "generate_avatar",
        GenerateAvatar,
        "Animate a portrait using a selected audio recording. Choose an installed model ID for the whole recording.",
        {"video", "audio", "artifacts"},
        avatar_job,
    ),
    (
        "generate_speech",
        GenerateSpeech,
        "Synthesize speech with an explicitly configured local voice.",
        {"audio"},
        speech_job,
    ),
    (
        "transcribe_audio",
        TranscribeAudio,
        "Transcribe a Library recording locally. The completed operation returns text and transcript files.",
        {"audio", "artifacts"},
        transcription_job,
    ),
    (
        "generate_music",
        GenerateMusic,
        "Compose instrumental music or a song with explicit lyrics using the local music runtime.",
        {"audio"},
        music_job,
    ),
    (
        "generate_sound_effects",
        GenerateSoundEffects,
        "Generate a local sound-effects track for an existing Library video.",
        {"audio", "video", "artifacts"},
        effects_job,
    ),
    (
        "web_research",
        Research,
        "Search for one explicit public query and save its observed sources.",
        {"research"},
        research_job,
    ),
    (
        "execute_creative_workflow",
        StudioWorkflow,
        "Produce a film from an existing Studio material and saved revision.",
        {"studio", "images", "video", "audio", "artifacts"},
        studio_job,
    ),
    (
        "run_agent",
        AgentChange,
        "Request one reviewed agent Run. Approve it in AI Station before execution.",
        {"agents"},
        run_agent,
    ),
):
    TOOLS[name] = operation_tool(
        schema,
        description
        + " Use this specialist tool when you need deterministic control. Use chat for general requests.",
        specialist_submission(name, creator),
        frozenset(scope),
        specialist=True,
    )
