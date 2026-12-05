"""Model registry selections over shared physical model objects.

Existing file references retain the default definition. Additional complete sets
use their definition UUID; neither source paths nor file observations are aliases.
"""

import re
from contextlib import closing
from itertools import islice
from uuid import UUID

from sqlalchemy import select

from app.models import ModelDefinition, ModelFile

REGISTRY_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.IGNORECASE)
MODEL_DIRECTIVE = re.compile(
    r"^\s*(?:please\s+)?(?:generate|create|render|make|draw|animate)\b"
    r'(?P<subject>[^;\n"“”]*)\busing\s+(?P<selection>[^;\n]{1,512})\s*$',
    re.IGNORECASE,
)


def model_directive(instruction):
    """Return the model clause of a direct request, leaving other prose to the planner."""
    match = MODEL_DIRECTIVE.fullmatch(instruction)
    if match is None:
        return ""
    subject = match["subject"]
    if re.search(r"\b(?:not|never|avoid|without|instead\s+of|rather\s+than)\s*$", subject, re.I) or re.search(
        r"(?:^|[\s(])['‘]", subject
    ):
        return ""
    return match["selection"].strip()


def model_aliases(catalog, name):
    name = name.casefold()
    return [alias for alias, item in catalog.items() if name in (alias.casefold(), item["name"].casefold())]


def named_definition_ids(session, category, name, *criteria, include_removed=False, limit=2):
    """Find exact case-insensitive names, including Unicode names SQLite lower() cannot fold."""
    statement = select(ModelDefinition.id, ModelDefinition.name).where(
        ModelDefinition.category == category, *criteria
    )
    if not include_removed:
        statement = statement.where(ModelDefinition.status != "removed")
    folded = name.casefold()
    with closing(session.execute(statement.execution_options(yield_per=100))) as rows:
        return list(islice((identifier for identifier, label in rows if label.casefold() == folded), limit))


def definition_reference_ids(session, category, reference, *criteria):
    if REGISTRY_ID.fullmatch(reference):
        return [reference.lower()]
    return named_definition_ids(session, category, reference, *criteria)


def prompt_choices(session, category, prompt, *, preferred, limit):
    """Prioritize reviewed choices and exact names or IDs in a bounded planning catalog."""
    registered = select(ModelDefinition.id).where(
        ModelDefinition.category == category, ModelDefinition.status == "registered"
    )
    visible = (
        set(session.scalars(registered.where(ModelDefinition.id.in_(preferred)))) if preferred else set()
    )
    choices = dict.fromkeys(identifier for identifier in preferred if identifier in visible)
    ordered = registered.order_by(ModelDefinition.name, ModelDefinition.id)
    if prompt and len(choices) < limit:
        text = prompt.casefold()
        names = session.execute(ordered.add_columns(ModelDefinition.name).execution_options(yield_per=100))
        for identifier, name in names:
            if any(
                term and term in text and re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text)
                for term in (identifier, name.casefold())
            ):
                choices[identifier] = None
                if len(choices) == limit:
                    break
        names.close()
    remainder = session.scalars(ordered.where(ModelDefinition.id.not_in(choices)).limit(limit - len(choices)))
    return [*choices, *remainder]


def default_definition(session, file_id):
    return session.scalar(
        select(ModelDefinition).where(
            ModelDefinition.file_id == file_id, ModelDefinition.binding_key.is_(None)
        )
    )


def definition_for(session, model, definition_id=None):
    if definition_id is None:
        return default_definition(session, model.id)
    definition = session.get(ModelDefinition, str(definition_id))
    if definition is None or definition.file_id != model.id or not definition.binding_key:
        raise ValueError("The selected logical model does not belong to this primary file")
    return definition


def resolve(session, reference, *, include_removed=False):
    try:
        identity = str(UUID(str(reference).removeprefix("llamacpp:")))
    except ValueError:
        return None, None
    model = session.get(ModelFile, identity)
    if model is not None:
        definition = default_definition(session, model.id)
        return (
            (None, None)
            if definition is not None and definition.status == "removed" and not include_removed
            else (model, definition)
        )
    definition = session.get(ModelDefinition, identity)
    if (
        definition is None
        or not definition.binding_key
        or not definition.file_id
        or definition.status == "removed"
        and not include_removed
    ):
        return None, None
    return session.get(ModelFile, definition.file_id), definition


def selection_id(model, definition=None):
    return definition.id if definition is not None and definition.binding_key else model.id


def definition_id(definition):
    return definition.id if definition is not None and definition.binding_key else None


def matches(metadata, model, definition=None):
    return (
        isinstance(metadata, dict)
        and metadata.get("model_file_id") == model.id
        and metadata.get("model_definition_id") == definition_id(definition)
    )


def choices(session, *, limit=200):
    files = session.scalars(
        select(ModelFile)
        .where(ModelFile.category == "llm", ModelFile.format == "gguf")
        .order_by(ModelFile.filename, ModelFile.id)
        .limit(limit)
        .execution_options(yield_per=200)
    )
    for batch in files.partitions():
        definitions = session.scalars(
            select(ModelDefinition).where(ModelDefinition.file_id.in_([row.id for row in batch]))
        )
        by_file = {}
        for definition in definitions:
            by_file.setdefault(definition.file_id, []).append(definition)
        for model in batch:
            rows = by_file.get(model.id, [])
            default = next((row for row in rows if row.binding_key is None), None)
            if default is None or default.status != "removed":
                yield model, default
            for definition in sorted((row for row in rows if row.binding_key), key=lambda row: row.id):
                if definition.status != "removed":
                    yield model, definition
