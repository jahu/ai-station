"""Private Chat source uploads. Only the worker opens a media decoder."""

import hashlib
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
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
def upload(session: Annotated[Session, Depends(session_scope)], file: Annotated[UploadFile, File()]):
    header = file.file.read(32)
    try:
        fmt = recording_format(header)
    except ValueError as exc:
        raise HTTPException(422, "Choose an MP3 or MP4 podcast recording") from exc
    mime, suffix = FORMATS[fmt]
    kind = "audio"
    if fmt == "mov" and Path(file.filename or "").suffix.lower() != ".m4a":
        kind, mime, suffix = "video", "video/mp4", ".mp4"
    elif fmt == "matroska" and (file.content_type or "").startswith("video/"):
        kind, mime = "video", "video/webm"
    identity = str(uuid4())
    relative = artifact_relative(identity, suffix)
    path = safe_join(get_settings().data_dir, relative)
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
                chunk = file.file.read(1024**2)
        row = Artifact(
            id=identity,
            artifact_type=kind,
            mime_type=mime,
            relative_path=relative,
            original_filename=Path(file.filename or f"podcast{suffix}").name[:300],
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
