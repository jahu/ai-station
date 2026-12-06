"""Server-owned strict MCP selection for local Hermes profiles."""

from fastapi import HTTPException
from sqlalchemy import select

from app import model_selection
from app.chat_providers import BUILTIN_KEY
from app.models import InferenceEndpoint, ModelDefinition, ModelFile


def selected_model(session, identity):
    # The MCP credential is already authenticated. This fixed projection
    # returns only its selected registry IDs, never another owner's settings.
    row = (
        session.connection()
        .execute(
            select(InferenceEndpoint.model_definition_id, InferenceEndpoint.configuration).where(
                InferenceEndpoint.id == identity.local_endpoint_id,
                InferenceEndpoint.enabled.is_(True),
                InferenceEndpoint.archived_at.is_(None),
            )
        )
        .first()
    )
    if row is None or row.configuration["profile"].get("kind") != "chat":
        raise HTTPException(409, "The integration's local model alias is unavailable")
    definition = session.get(ModelDefinition, row.model_definition_id)
    file = session.get(ModelFile, definition.file_id) if definition and definition.file_id else None
    from app.llama import loadable_model

    if definition is None or definition.status == "removed" or not loadable_model(file):
        raise HTTPException(409, "The integration's installed local model is unavailable")
    return "llamacpp:" + model_selection.selection_id(file, definition)


def enforce(session, identity, preferences):
    model = selected_model(session, identity)
    if not preferences.local_only or preferences.web_search:
        raise HTTPException(403, "This integration is restricted to local inference and local tools")
    if preferences.provider is not None and preferences.explicit_provider != BUILTIN_KEY:
        raise HTTPException(403, "This integration cannot select a different inference provider")
    if preferences.model is not None and preferences.model != model:
        raise HTTPException(403, "This integration cannot select a different inference model")
    return preferences.model_copy(update={"model": model, "provider": BUILTIN_KEY, "web_search": False})
