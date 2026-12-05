"""Bounded native MCP media and authenticated original Library delivery."""

import base64
import binascii
import hashlib
import json
import os
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from math import isfinite
from threading import Lock
from typing import Literal
from uuid import UUID
from weakref import WeakValueDictionary

from fastapi import HTTPException
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import AwareDatetime, ConfigDict, Field, model_validator
from sqlalchemy import and_, or_, select
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

from app.artifacts import THUMBNAIL_MAX_EDGE, file_identity, open_artifact_file, verify_artifact_file
from app.config import get_settings
from app.mcp_operations import (
    MAX_PAGE_OFFSET,
    MCP_UPLOAD_FILES,
    ToolArguments,
    entity_mutation,
    library_artifact,
    library_artifacts,
    next_page_offset,
    require,
)
from app.models import Artifact, Conversation, McpOperation, Run, Task
from app.paths import PathBoundaryError, safe_join

MAX_UPLOAD_BYTES = 1024 * 1024
UPLOAD_SIZE_ERROR = "Upload a file between one byte and 1 MiB"
# Budget for base64 growth and JSON/SSE metadata under a 1 MiB client event limit.
MAX_INLINE_BYTES = 704 * 1024
# Leave room for structured metadata, the escaped text copy and the SDK envelope.
MAX_LIBRARY_PAGE_BYTES = 256 * 1024
IMAGES = {"image/png", "image/jpeg", "image/webp"}
SOUND = {"audio/wav", "audio/mpeg"}
RESOURCE_EXTENSIONS = {
    "application/json": "json",
    "application/pdf": "pdf",
    "application/x-subrip": "srt",
    "text/csv": "csv",
    "text/markdown": "md",
    "text/plain": "txt",
}
_download_locks = WeakValueDictionary()
_download_locks_guard = Lock()
CHANGED_ORIGINAL = "Artifact bytes no longer match the Library record"


class ArtifactRequest(ToolArguments):
    artifact_id: UUID
    delivery: Literal["auto", "download"] = "auto"


class ArtifactList(ToolArguments):
    kind: str | None = Field(default=None, max_length=40, pattern=r"^[a-z_]+$")
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=MAX_PAGE_OFFSET)
    before: AwareDatetime | None = None
    before_id: UUID | None = None

    @model_validator(mode="after")
    def validate_pagination(self):
        if (self.before is None) != (self.before_id is None):
            raise ValueError("Supply both before and before_id from the Library cursor")
        if self.before is not None and self.offset:
            raise ValueError("Use the Library cursor or an offset")
        return self


class Upload(ToolArguments):
    kind: Literal["image", "audio", "document"]
    filename: str = Field(min_length=1, max_length=200, pattern=r"^[^/\\\x00-\x1f\x7f]+$")
    data_base64: str = Field(min_length=4, max_length=4 * ((MAX_UPLOAD_BYTES + 2) // 3))
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


class Document(ToolArguments):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    filename: str = Field(min_length=1, max_length=200, pattern=r"^[^/\\\x00-\x1f\x7f]+\.(md|txt)$")
    content: str = Field(min_length=1, max_length=64_000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=160)


@dataclass(frozen=True)
class InlineArtifact:
    data: bytes
    mime_type: str
    resource_uri: str | None = None


@lru_cache(maxsize=128)
def _verify_download(path, size_bytes, sha256, observed):
    if file_identity(verify_artifact_file(path, size_bytes, sha256)) != observed:
        raise ValueError("Artifact changed before download")


def _download_lock(path):
    with _download_locks_guard:
        lock = _download_locks.get(path)
        if lock is None:
            lock = Lock()
            _download_locks[path] = lock
        return lock


class ArtifactDeliveryInterrupted(Exception):
    pass


@dataclass(frozen=True)
class _DownloadFileDescriptor:
    descriptor: int

    def __index__(self):
        # FileResponse opens its input with Python's open(). Give it its own descriptor to close.
        return os.dup(self.descriptor)


def _open_verified_original(path, observed):
    try:
        source = open_artifact_file(path)
        try:
            if file_identity(os.fstat(source.fileno())) != observed:
                raise ValueError("Artifact changed before opening the response")
        except BaseException:
            source.close()
            raise
    except OSError as exc:
        raise HTTPException(404, "Artifact file is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(409, CHANGED_ORIGINAL) from exc
    return source


class VerifiedOriginalResponse(FileResponse):
    def open_original(self):
        return _open_verified_original(self.path, file_identity(self.stat_result))

    async def __call__(self, scope, receive, send, *, source, authorize):
        path = self.path
        observed = file_identity(self.stat_result)
        descriptor = source.fileno()

        async def checked_send(message):
            if message["type"] == "http.response.start":
                await authorize()
                if message["status"] in (400, 416):
                    # Starlette sends a separate plain-text response for range errors.
                    headers = MutableHeaders(scope=message)
                    for name in ("Cache-Control", "X-Content-Type-Options", "X-Request-ID"):
                        if name in self.headers:
                            headers[name] = self.headers[name]
            if file_identity(await run_in_threadpool(os.fstat, descriptor)) != observed:
                if message["type"] == "http.response.start":
                    raise HTTPException(409, CHANGED_ORIGINAL)
                raise ArtifactDeliveryInterrupted("original_changed")
            await send(message)

        # Keep Starlette's range handling and stream from the verified descriptor.
        extensions = scope.get("extensions", {})
        if "http.response.pathsend" in extensions:
            scope = {
                **scope,
                "extensions": {
                    key: value for key, value in extensions.items() if key != "http.response.pathsend"
                },
            }
        self.path = _DownloadFileDescriptor(descriptor)
        try:
            await super().__call__(scope, receive, checked_send)
        finally:
            self.path = path


@dataclass(frozen=True)
class ArtifactDownload:
    relative_path: str
    mime_type: str
    filename: str
    size_bytes: int
    sha256: str

    def response(self):
        path = artifact_path(self.relative_path, "artifacts")
        try:
            # A concurrent range can reuse the verification after checking the current file identity.
            with _download_lock(path):
                observed = path.stat(follow_symlinks=False)
                _verify_download(path, self.size_bytes, self.sha256, file_identity(observed))
        except OSError as exc:
            raise HTTPException(404, "Artifact file is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(409, CHANGED_ORIGINAL) from exc
        return VerifiedOriginalResponse(
            path,
            stat_result=observed,
            media_type=self.mime_type,
            filename=self.filename or path.name,
            content_disposition_type="attachment",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "ETag": f'"{self.sha256}"',
            },
        )


def artifact_path(relative, directory):
    try:
        root = get_settings().data_dir.resolve()
        path = safe_join(root, relative)
        if path == root / relative and path.is_relative_to(root / directory) and path.is_file():
            return path
    except (OSError, PathBoundaryError, RuntimeError) as exc:
        raise HTTPException(404, "Artifact file is unavailable") from exc
    raise HTTPException(404, "Artifact file is unavailable")


def artifact_metadata(artifact, *, origin=None, operation_id=None, conversation_id=None):
    metadata = artifact.metadata_json if isinstance(artifact.metadata_json, dict) else {}
    dimensions = {
        key: metadata[key]
        for key in ("width", "height")
        if type(metadata.get(key)) is int and metadata[key] > 0
    }
    duration = metadata.get("duration_seconds", metadata.get("duration"))
    if type(duration) not in {int, float} or not (isfinite(duration) and duration > 0):
        frames, fps = metadata.get("frames"), metadata.get("fps")
        duration = (
            frames / fps
            if artifact.artifact_type == "video"
            and type(frames) is int
            and frames > 0
            and type(fps) in {int, float}
            and isfinite(fps)
            and fps > 0
            else None
        )
    delivery = ["authenticated_download"]
    fits_inline = 0 < artifact.size_bytes <= MAX_INLINE_BYTES
    if fits_inline and artifact.mime_type in IMAGES | SOUND:
        delivery.append("native_media")
    elif fits_inline and artifact.mime_type in RESOURCE_EXTENSIONS:
        delivery.append("embedded_resource")
    elif artifact.mime_type in IMAGES and artifact.thumbnail_relative_path == f"thumbnails/{artifact.id}.jpg":
        delivery.append("native_preview")
    return {
        "id": artifact.id,
        "type": artifact.artifact_type,
        "mime_type": artifact.mime_type,
        "filename": artifact.original_filename,
        "size_bytes": artifact.size_bytes,
        "sha256": artifact.sha256,
        "created_at": artifact.created_at.isoformat(),
        "dimensions": dimensions or None,
        "duration_seconds": duration,
        "partial": metadata.get("partial") is True,
        "run_id": artifact.run_id,
        "operation_id": operation_id,
        "conversation_id": conversation_id,
        "download_url": f"{origin}/mcp/artifacts/{artifact.id}" if origin else None,
        "delivery": delivery,
    }


def _bounded_file(path):
    with path.open("rb") as handle:
        return handle.read(MAX_INLINE_BYTES + 1)


def _inline_preview(relative_path):
    try:
        data = _bounded_file(artifact_path(relative_path, "thumbnails"))
        if not data or len(data) > MAX_INLINE_BYTES:
            return None
        with Image.open(BytesIO(data), formats=("JPEG",)) as image:
            if max(image.size) > THUMBNAIL_MAX_EDGE:
                return None
            image.load()
    except (HTTPException, OSError, ValueError, Image.DecompressionBombError):
        return None
    return data


def artifact_payload(session, control, identity, artifact_id, origin, delivery="auto"):
    require(identity, "artifacts")
    artifact = library_artifact(session, identity, artifact_id)
    [metadata] = _library_metadata(session, control, identity, [artifact], origin)
    original = artifact_path(artifact.relative_path, "artifacts")
    if delivery == "download":
        return metadata, None
    if "native_media" in metadata["delivery"] or "embedded_resource" in metadata["delivery"]:
        try:
            data = _bounded_file(original)
        except OSError as exc:
            raise HTTPException(404, "Artifact file is unavailable") from exc
        if len(data) != artifact.size_bytes or hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise HTTPException(409, "Artifact bytes no longer match the Library record")
        extension = RESOURCE_EXTENSIONS.get(artifact.mime_type)
        uri = f"ai-station://library/{artifact.id}.{extension}" if extension else None
        return {**metadata, "embedded": "original"}, InlineArtifact(data, artifact.mime_type, uri)
    if "native_preview" in metadata["delivery"]:
        if preview := _inline_preview(artifact.thumbnail_relative_path):
            return {**metadata, "embedded": "preview"}, InlineArtifact(preview, "image/jpeg")
        metadata["delivery"].remove("native_preview")
    return metadata, None


def _artifact_provenance(session, control, identity, artifacts):
    # Resolve one page a level at a time so a list does not query per artifact.
    pending = {artifact.run_id: artifact.run_id for artifact in artifacts if artifact.run_id}
    links = {}
    for _ in range(32):
        if not pending:
            break
        runs = {
            row.id: row
            for row in session.execute(
                select(
                    Run.id,
                    Run.task_id,
                    Run.parent_run_id,
                    Run.conversation_id,
                    Task.metadata_json["studio_production_root_id"].as_string().label("studio_root_id"),
                )
                .join(Task, Task.id == Run.task_id)
                .where(
                    Run.id.in_(set(pending.values())),
                    Run.owner_id == identity.owner_id,
                    Task.owner_id == identity.owner_id,
                )
            )
        }
        if not runs:
            break
        operations = {}
        for row in control.execute(
            select(McpOperation.id, McpOperation.task_id, McpOperation.conversation_id)
            .where(
                McpOperation.integration_id == identity.id,
                McpOperation.task_id.in_({run.task_id for run in runs.values()}),
            )
            .order_by(McpOperation.created_at.desc(), McpOperation.id)
        ):
            operations.setdefault(row.task_id, row)
        next_pending = {}
        for start, run_id in pending.items():
            run = runs.get(run_id)
            if run is None:
                continue
            _, conversation_id = links.get(start, (None, run.conversation_id))
            operation = operations.get(run.task_id)
            if operation is not None:
                links[start] = operation.id, operation.conversation_id or conversation_id
                continue
            links[start] = None, conversation_id
            # Studio children may be attached to late stages. Their Task records
            # the production root directly, even when the parent chain is long.
            parent_id = run.studio_root_id if run.studio_root_id != run.id else None
            parent_id = parent_id or run.parent_run_id
            if parent_id and parent_id != run.id:
                next_pending[start] = parent_id
        pending = next_pending
    conversation_ids = {conversation_id for _, conversation_id in links.values() if conversation_id}
    allowed = (
        set(
            session.scalars(
                select(Conversation.id).where(
                    Conversation.id.in_(conversation_ids),
                    Conversation.owner_id == identity.owner_id,
                    Conversation.mcp_integration_id == identity.id,
                )
            )
        )
        if conversation_ids
        else set()
    )
    return {
        run_id: (operation_id, conversation_id if conversation_id in allowed else None)
        for run_id, (operation_id, conversation_id) in links.items()
    }


def _library_metadata(session, control, identity, artifacts, origin):
    provenance = _artifact_provenance(session, control, identity, artifacts)
    result = []
    for artifact in artifacts:
        operation_id, conversation_id = provenance.get(artifact.run_id, (None, None))
        result.append(
            artifact_metadata(
                artifact, origin=origin, operation_id=operation_id, conversation_id=conversation_id
            )
        )
    return result


def download_artifact(session, identity, artifact_id):
    require(identity, "artifacts")
    artifact = library_artifact(session, identity, artifact_id)
    return ArtifactDownload(
        artifact.relative_path,
        artifact.mime_type,
        artifact.original_filename,
        artifact.size_bytes,
        artifact.sha256,
    )


def list_artifacts(session, control, identity, args, origin):
    require(identity, "artifacts")
    statement = library_artifacts(identity.owner_id)
    if args.kind:
        statement = statement.where(Artifact.artifact_type == args.kind)
    if args.before is not None:
        statement = statement.where(
            or_(
                Artifact.created_at < args.before,
                and_(Artifact.created_at == args.before, Artifact.id > str(args.before_id)),
            )
        )
    rows = list(
        session.scalars(
            statement.order_by(Artifact.created_at.desc(), Artifact.id)
            .offset(args.offset)
            .limit(args.limit + 1)
        )
    )
    page = []
    remaining = MAX_LIBRARY_PAGE_BYTES
    for metadata in _library_metadata(session, control, identity, rows[: args.limit], origin):
        remaining -= len(json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if page and remaining < 0:
            break
        page.append(metadata)
    has_more = len(rows) > len(page)
    result = {
        "artifacts": page,
        "next_offset": next_page_offset(args.offset, len(page)) if has_more and args.before is None else None,
    }
    if has_more:
        last = rows[len(page) - 1]
        result["next_before"] = {"before": last.created_at.isoformat(), "before_id": last.id}
    elif args.before is not None:
        result["next_before"] = None
    return result, None


def upload_artifact(session, control, identity, args, origin):
    require(identity, "artifacts")
    try:
        data = base64.b64decode(args.data_base64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(422, "Upload canonical base64 data") from exc
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, UPLOAD_SIZE_ERROR)
    return _save_artifact(session, control, identity, args, origin, "upload_artifact", args.kind, data)


def create_document(session, control, identity, args, origin):
    require(identity, "documents", "artifacts")
    return _save_artifact(
        session, control, identity, args, origin, "create_document", "document", args.content.encode()
    )


def _save_artifact(session, control, identity, args, origin, tool, kind, data):
    from app.agent_documents import save_document_upload
    from app.images import save_image_upload
    from app.transcription import save_recording_upload

    def save_new():
        save = {"image": save_image_upload, "audio": save_recording_upload, "document": save_document_upload}[
            kind
        ]
        artifact = save(session, args.filename, data, pending_files=control.info.get(MCP_UPLOAD_FILES))
        artifact.metadata_json = {**artifact.metadata_json, "mcp_integration_id": identity.id}
        session.flush()
        return artifact.id

    inputs = [kind, args.filename, hashlib.sha256(data).hexdigest()]
    artifact_id = entity_mutation(control, identity, tool, args.idempotency_key, inputs, save_new)
    artifact = library_artifact(session, identity, artifact_id)
    return artifact_metadata(artifact, origin=origin), None
