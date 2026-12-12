"""Private Chat source uploads. Only the worker opens a media decoder."""

import hashlib
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.artifacts import PendingArtifactFiles
from app.config import get_settings
from app.db import session_scope
from app.models import Artifact
from app.paths import artifact_relative, safe_join
from app.podcast_media import MAX_SOURCE
from app.recordings import FORMATS, recording_format
from app.serialize import artifact_dict

router = APIRouter(prefix="/api/audio/podcast")


@router.post("/uploads", status_code=201)
def upload(request: Request, session: Annotated[Session, Depends(session_scope)], filename: str = "podcast"):
    # The control plane's small /tmp cannot hold multipart spools of long episodes.
    # Read with backpressure, keeping blocking filesystem writes off the event loop.
    size_hint = int(request.headers.get("content-length", "0"))
    if not 12 <= size_hint <= MAX_SOURCE:
        raise HTTPException(413 if size_hint > MAX_SOURCE else 422, "Choose an episode up to 4 GiB")
    stream = request.stream()
    header = b""
    while len(header) < 32:
        chunk = from_thread.run(anext, stream, None)
        if not chunk:
            break
        header += chunk
    try:
        fmt = recording_format(header[:32])
    except ValueError as exc:
        raise HTTPException(422, "Choose an MP3 or MP4 podcast recording") from exc
    mime, suffix = FORMATS[fmt]
    kind = "audio"
    if fmt == "mov" and Path(filename).suffix.lower() != ".m4a":
        kind, mime, suffix = "video", "video/mp4", ".mp4"
    elif fmt == "matroska" and request.headers.get("content-type", "").startswith("video/"):
        kind, mime = "video", "video/webm"
    identity = str(uuid4())
    relative = artifact_relative(identity, suffix)
    root = get_settings().data_dir.resolve()
    path = safe_join(root, relative)
    if path != root / relative:
        raise HTTPException(409, "Choose unchanged artifact storage")
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = PendingArtifactFiles()
    try:
        digest = hashlib.sha256()
        size = 0
        with pending.create(identity, path) as out:
            chunk = header
            while chunk:
                size += len(chunk)
                if size > MAX_SOURCE:
                    raise HTTPException(413, "Choose a podcast source up to 4 GiB")
                digest.update(chunk)
                out.write(chunk)
                chunk = from_thread.run(anext, stream, None)
            if size != size_hint:
                raise HTTPException(422, "The podcast upload is incomplete")
        row = Artifact(
            id=identity,
            artifact_type=kind,
            mime_type=mime,
            relative_path=relative,
            original_filename=Path(filename).name[:255]
            if filename and filename != "podcast"
            else f"podcast{suffix}",
            size_bytes=size,
            sha256=digest.hexdigest(),
            metadata_json={"source": "upload", "operation": "podcast.input"},
        )
        session.add(row)
        session.flush()
        result = artifact_dict(row)
        session.commit()
        return result
    except BaseException:
        session.rollback()
        if session.get(Artifact, identity) is None:
            pending.discard_uncommitted(set())
        raise
    finally:
        pending.close()
