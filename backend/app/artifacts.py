"""Artifact registration, hashing, and thumbnails."""

from __future__ import annotations

import hashlib
import os
import stat
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import get_settings
from app.events import append_event
from app.models import Artifact
from app.paths import artifact_relative, safe_join, validate_relative

THUMBNAIL_MAX_EDGE = 480


def file_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def open_artifact_file(path: Path, *, label: str = "Artifact"):
    if path.resolve() != path:
        raise ValueError(f"{label} media traverses a symlink")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    return os.fdopen(descriptor, "rb")


def verify_artifact_file(
    path: Path, size_bytes: int, sha256: str, *, label: str = "Artifact"
) -> os.stat_result:
    """Check a canonical owned file against its publication record."""
    with open_artifact_file(path, label=label) as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size_bytes:
            raise ValueError(f"{label} source is not the recorded regular file")
        actual = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
        current = path.stat(follow_symlinks=False)
        if (
            actual != sha256
            or path.resolve() != path
            or any(file_identity(before) != file_identity(item) for item in (after, current))
        ):
            raise ValueError(f"{label} source changed during inspection")
        return current


class PendingArtifactFiles:
    """Keep handles for files created exclusively by the current upload."""

    def __init__(self):
        self._files = []
        self._handles = ExitStack()

    @property
    def artifact_ids(self):
        return {artifact_id for artifact_id, _, _, _ in self._files}

    @contextmanager
    def create(self, artifact_id, path):
        with ExitStack() as opened:
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            opened.callback(os.close, directory)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            descriptor = os.open(path.name, flags, 0o666, dir_fd=directory)
            output = opened.enter_context(os.fdopen(descriptor, "wb"))
            self._files.append((artifact_id, directory, path.name, output))
            self._handles.enter_context(opened.pop_all())
        yield output
        output.flush()

    def discard_uncommitted(self, committed):
        for artifact_id, directory, name, output in self._files:
            if artifact_id in committed:
                continue
            with suppress(FileNotFoundError):
                current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                created = os.fstat(output.fileno())
                if (
                    stat.S_ISREG(current.st_mode)
                    and current.st_nlink == 1
                    and os.path.samestat(current, created)
                ):
                    os.unlink(name, dir_fd=directory)

    def close(self):
        self._handles.close()


def register_file(
    session: Session,
    *,
    source: Path,
    artifact_type: str,
    mime_type: str,
    original_filename: str,
    run_id: str | None,
    metadata: dict | None = None,
    parent_artifact_ids: list[str] | None = None,
    artifact_id: str | None = None,
    pending_files: PendingArtifactFiles | None = None,
) -> Artifact:
    settings = get_settings()
    artifact = Artifact(
        id=artifact_id,
        artifact_type=artifact_type,
        mime_type=mime_type,
        relative_path="",
        original_filename=original_filename,
        run_id=run_id,
        metadata_json=metadata or {},
        parent_artifact_ids=parent_artifact_ids or [],
    )
    session.add(artifact)
    session.flush()
    suffix = source.suffix or ".bin"
    relative = artifact_relative(artifact.id, suffix)
    destination = safe_join(settings.data_dir, relative)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != destination.resolve():
        if pending_files is None:
            destination.write_bytes(source.read_bytes())
        else:
            with pending_files.create(artifact.id, destination) as output:
                output.write(source.read_bytes())
    data = destination.read_bytes()
    artifact.relative_path = relative
    artifact.size_bytes = len(data)
    artifact.sha256 = hashlib.sha256(data).hexdigest()
    if artifact_type == "image":
        artifact.metadata_json = {**artifact.metadata_json, **_dimensions(destination)}
        artifact.thumbnail_relative_path = _thumbnail(
            settings.data_dir, artifact.id, destination, pending_files
        )
    session.flush()
    if run_id:
        append_event(
            session,
            run_id,
            "artifact.created",
            {"artifact_id": artifact.id, "type": artifact_type, "path": relative},
        )
    return artifact


def adopt_existing(
    session: Session,
    *,
    relative_path: str,
    artifact_type: str,
    mime_type: str,
    original_filename: str,
    run_id: str | None,
    metadata: dict | None = None,
    parent_artifact_ids: list[str] | None = None,
    artifact_id: str | None = None,
) -> Artifact:
    settings = get_settings()
    relative = validate_relative(relative_path)
    path = safe_join(settings.data_dir, relative)
    if not path.is_file():
        raise FileNotFoundError(relative)
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    artifact = Artifact(
        id=artifact_id,
        artifact_type=artifact_type,
        mime_type=mime_type,
        relative_path=relative,
        original_filename=original_filename,
        size_bytes=size,
        sha256=digest.hexdigest(),
        run_id=run_id,
        metadata_json=metadata or {},
        parent_artifact_ids=parent_artifact_ids or [],
    )
    session.add(artifact)
    session.flush()
    if artifact_type == "image":
        artifact.metadata_json = {**artifact.metadata_json, **_dimensions(path)}
        artifact.thumbnail_relative_path = _thumbnail(settings.data_dir, artifact.id, path)
    if run_id:
        append_event(
            session,
            run_id,
            "artifact.created",
            {"artifact_id": artifact.id, "type": artifact_type, "path": relative},
        )
    session.flush()
    return artifact


def _dimensions(source: Path) -> dict:
    from PIL import Image

    with Image.open(source) as image:
        if image.format not in {"PNG", "JPEG", "WEBP"} or image.width * image.height > 64 * 1024 * 1024:
            raise ValueError("Unsupported image output")
        return {"width": image.width, "height": image.height}


def _thumbnail(
    root: Path, artifact_id: str, source: Path, pending_files: PendingArtifactFiles | None = None
) -> str:
    try:
        from PIL import Image
    except ImportError:
        return ""
    relative = f"thumbnails/{artifact_id}.jpg"
    target = safe_join(root, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        image = image.convert("RGB")
        image.thumbnail((THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE))
        if pending_files is None:
            image.save(target, format="JPEG", quality=82)
        else:
            with pending_files.create(artifact_id, target) as output:
                image.save(output, format="JPEG", quality=82)
    return relative
