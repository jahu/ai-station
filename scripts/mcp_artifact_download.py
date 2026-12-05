"""Stage a verified AI Station original in an external client's private directory."""

import argparse
import asyncio
import errno
import hashlib
import os
import re
import ssl
import stat
import time
from calendar import timegm
from contextlib import asynccontextmanager, contextmanager, suppress
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

MAX_BYTES = 2 * 1024**3
MAX_SECONDS = 600
MAX_RETRIES = 2
TRANSIENT_GATEWAY_STATUSES = {502, 503, 504}
TRANSIENT_CONNECT_ERRNOS = {
    errno.ECONNABORTED,
    errno.ECONNREFUSED,
    errno.ECONNRESET,
    errno.EHOSTUNREACH,
    errno.ENETUNREACH,
}
STAGING_SLOTS = 4
STAGING_LOCK_NAME = ".ai-station-download.lock"
STAGING_LOCK_WAIT_SECONDS = 2
RETENTION_SECONDS = 24 * 60 * 60
STAGED_NAME = re.compile(r"attachment-[0-9a-f]{32}-[0-9a-f]{32}\.[a-z0-9]+")
PARTIAL_NAME = re.compile(r"partial-[0-9a-f]{32}\.part")
STRONG_ETAG = re.compile(r'"[\x21\x23-\x7e]*"')
EXTENSIONS = {
    "application/json": ".json",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/x-subrip": ".srt",
    "application/zip": ".zip",
    "audio/flac": ".flac",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/webm": ".webm",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "text/csv": ".csv",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/x-diff": ".diff",
    "text/x-python": ".py",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}
STAGED_SUFFIXES = {*EXTENSIONS.values(), ".bin"}


def _endpoint(endpoint):
    error = ValueError("Set AI_STATION_MCP_ENDPOINT to the configured loopback HTTP or private HTTPS MCP URL")
    if not re.fullmatch(r"[\x21-\x7e]+", endpoint) or "\\" in endpoint:
        raise error
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise error from None
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"/mcp", "/mcp/"}
        or endpoint != f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        or port == 0
        or not (
            parsed.scheme == "https"
            or parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise error
    return endpoint.rstrip("/")


def _private_directory(directory):
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("Configure an absolute, canonical AI_STATION_MCP_DOWNLOAD_DIR")
    if not _is_private_directory(directory.stat()):
        raise ValueError("MCP downloads require a private directory owned by the local client")


def _is_private_directory(info):
    return stat.S_ISDIR(info.st_mode) and (
        os.name != "posix" or (info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0)
    )


def _staging_slots(directory):
    return (directory / f"ai-station-download-{index}" for index in range(1, STAGING_SLOTS + 1))


def _try_file_lock(descriptor):
    try:
        if os.name == "nt":
            import msvcrt

            # The helper opens independent handles at byte zero.
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if not isinstance(exc, (BlockingIOError, PermissionError)) and exc.errno != errno.EDEADLK:
            raise
        return False
    return True


@contextmanager
def _staging_lock(directory):
    _private_directory(directory)
    path = directory / STAGING_LOCK_NAME
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        entry = path.lstat()
        if (
            not stat.S_ISREG(entry.st_mode)
            or info.st_nlink != 1
            or not os.path.samestat(info, entry)
            or (os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077))
        ):
            raise ValueError("The MCP download staging lock must be a private regular file")
        deadline = time.monotonic() + STAGING_LOCK_WAIT_SECONDS
        while not _try_file_lock(descriptor):
            if time.monotonic() >= deadline:
                raise TimeoutError("The MCP download staging directory is busy")
            time.sleep(0.01)
        yield
    finally:
        os.close(descriptor)


def _same_staged_inode(observed, current):
    return (
        os.path.samestat(observed, current)
        and stat.S_ISREG(current.st_mode)
        and current.st_nlink == 1
        and current.st_uid == observed.st_uid
    )


def _same_staged_file(observed, current):
    return (
        _same_staged_inode(observed, current)
        and current.st_mtime_ns == observed.st_mtime_ns
        and current.st_size == observed.st_size
    )


def _remove_expired_partial(path, observed):
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "r+b") as partial:
        descriptor = partial.fileno()
        if not _same_staged_file(observed, os.fstat(descriptor)) or not _try_file_lock(descriptor):
            return False
        if os.name != "nt":
            if not _same_staged_file(observed, path.lstat()):
                return False
            path.unlink()
            return True
    # Windows requires closing the handle before unlink. Partial names are unique
    # to a transfer, so a competing cleanup cannot reopen this path for writing.
    if not _same_staged_file(observed, path.lstat()):
        return False
    path.unlink()
    return True


def _remove_expired_slot(slot, cutoff):
    try:
        slot_info = slot.lstat()
        if not _is_private_directory(slot_info) or slot.resolve(strict=True) != slot:
            return False
        entries = list(slot.iterdir())
        if not entries and slot_info.st_mtime <= cutoff:
            # The reservation lock excludes a transfer between mkdir and partial creation.
            slot.rmdir()
            return True
        if len(entries) != 1:
            return False
        [attachment] = entries
        partial = PARTIAL_NAME.fullmatch(attachment.name)
        published = attachment.suffix in STAGED_SUFFIXES and STAGED_NAME.fullmatch(attachment.name)
        if not (partial or published):
            return False
        info = attachment.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mtime > cutoff:
            return False
        if os.name == "posix" and info.st_uid != os.geteuid():
            return False
        if partial:
            if not _remove_expired_partial(attachment, info):
                return False
        else:
            attachment.unlink()
    except (FileNotFoundError, PermissionError):
        return False
    with suppress(OSError):
        slot.rmdir()
        return True
    return False


def _prune_expired(directory):
    cutoff = time.time() - RETENTION_SECONDS
    return sum(_remove_expired_slot(slot, cutoff) for slot in _staging_slots(directory))


def prune_expired(directory):
    with _staging_lock(directory):
        return _prune_expired(directory)


def _claim_staging_slot(directory):
    for slot in _staging_slots(directory):
        try:
            slot.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return slot
    raise ValueError("The MCP download staging slots are full. Release a slot after delivery")


def _reserve_partial(directory):
    with _staging_lock(directory):
        _prune_expired(directory)
        slot = _claim_staging_slot(directory)
        partial = slot / f"partial-{uuid4().hex}.part"
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        descriptor = None
        try:
            descriptor = os.open(partial, flags, 0o600)
            if not _try_file_lock(descriptor):
                raise ValueError("The MCP download partial file is busy")
            return partial, descriptor, os.fstat(descriptor)
        except (OSError, ValueError):
            if descriptor is not None:
                os.close(descriptor)
                with suppress(OSError):
                    partial.unlink()
            with suppress(OSError):
                slot.rmdir()
            raise


def _discard_partial(path, reserved):
    with _staging_lock(path.parent.parent):
        try:
            _private_directory(path.parent)
            if not _same_staged_inode(reserved, path.lstat()):
                return
            path.unlink()
        except FileNotFoundError:
            return  # Another cleaner may already have released and reused the slot.
        with suppress(OSError):
            path.parent.rmdir()  # Preserve a slot with unexpected files for inspection.


def _retry_delay(response, attempt):
    status = response.status_code
    if status != 429 and status not in TRANSIENT_GATEWAY_STATUSES:
        return None
    hint = response.headers.get("retry-after")
    if hint is None:
        return 2**attempt if status in TRANSIENT_GATEWAY_STATUSES else None
    hint = hint.strip()
    if re.fullmatch(r"[0-9]+", hint):
        return float(hint)
    try:
        when = parsedate_to_datetime(hint)
        # The older asctime form has an implicit UTC time zone.
        retry_at = when.timestamp() if when.tzinfo is not None else timegm(when.timetuple())
        return max(0, retry_at - time.time())
    except (ValueError, OverflowError, OSError):
        return None


def _retryable_connect_error(error):
    # HTTPX uses ConnectError for TCP failures and TLS verification failures.
    while error is not None:
        if isinstance(error, ssl.SSLError):
            return False
        if isinstance(error, BaseExceptionGroup):
            return all(_retryable_connect_error(cause) for cause in error.exceptions)
        if isinstance(error, OSError) and error.errno in TRANSIENT_CONNECT_ERRNOS:
            return True
        error = error.__cause__
    return False


@asynccontextmanager
async def _stream_original(client, url, headers):
    async with client.stream("GET", url, headers=headers, follow_redirects=False) as response:
        try:
            yield response
        except BaseException:
            # Keep a rejection or local failure if releasing the response also fails.
            with suppress(httpx.CloseError):
                await response.aclose()
            raise


async def _verify_staged_original(target, size_bytes, sha256, *, deadline):
    target.flush()
    observed = os.fstat(target.fileno())
    target.seek(0)
    digest = hashlib.sha256()
    remaining = size_bytes
    while remaining and time.monotonic() <= deadline and (chunk := target.read(min(remaining, 1024 * 1024))):
        digest.update(chunk)
        remaining -= len(chunk)
        if remaining:
            await asyncio.sleep(0)
    if time.monotonic() > deadline:
        raise ValueError("The artifact transfer exceeded its size or time limit")
    verified = os.fstat(target.fileno())
    if (
        remaining
        or verified.st_size != size_bytes
        or not _same_staged_file(observed, verified)
        or digest.hexdigest() != sha256
    ):
        raise ValueError("Artifact bytes failed the expected size or SHA-256 check")
    return verified


async def _transfer(client, url, headers, target, size_bytes, sha256, *, deadline):
    count = 0
    etag, suffix = None, ".bin"
    for attempt in range(MAX_RETRIES + 1):
        if time.monotonic() > deadline:
            raise ValueError("The artifact transfer exceeded its size or time limit")
        request_headers = headers
        resume = count > 0 and etag is not None
        if resume:
            request_headers = {**headers, "Range": f"bytes={count}-", "If-Range": etag}
        try:
            async with _stream_original(client, url, request_headers) as response:
                if (
                    attempt < MAX_RETRIES
                    and (delay := _retry_delay(response, attempt)) is not None
                    and delay < deadline - time.monotonic()
                ):
                    with suppress(httpx.CloseError):
                        await response.aclose()
                    await asyncio.sleep(delay)
                    continue
                response_etag = response.headers.get("etag", "")
                if response.status_code == 200:
                    # A full response replaces the partial file.
                    if count:
                        target.seek(0)
                        target.truncate()
                        count = 0
                    etag = response_etag if STRONG_ETAG.fullmatch(response_etag) else None
                    mime_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                    suffix = EXTENSIONS.get(mime_type, ".bin")
                elif response.status_code == 206 and resume:
                    expected_range = f"bytes {count}-{size_bytes - 1}/{size_bytes}"
                    if response_etag != etag or response.headers.get("content-range") != expected_range:
                        raise ValueError("AI Station returned an unexpected artifact range or validator")
                else:
                    raise ValueError(f"AI Station artifact download returned HTTP {response.status_code}")
                length = response.headers.get("content-length")
                if (length is not None and length != str(size_bytes - count)) or response.headers.get(
                    "content-encoding", "identity"
                ) != "identity":
                    raise ValueError("AI Station returned an unexpected artifact length or encoding")
                async for chunk in response.aiter_bytes():
                    count += len(chunk)
                    if count > size_bytes or time.monotonic() > deadline:
                        raise ValueError("The artifact transfer exceeded its size or time limit")
                    target.write(chunk)
        except httpx.ConnectError as exc:
            delay = 2**attempt
            if (
                attempt == MAX_RETRIES
                or delay >= deadline - time.monotonic()
                or not _retryable_connect_error(exc)
            ):
                raise
            await asyncio.sleep(delay)
            continue
        except (
            httpx.CloseError,
            httpx.ConnectTimeout,
            httpx.ReadError,
            httpx.ReadTimeout,
            httpx.RemoteProtocolError,
            httpx.WriteError,
            httpx.WriteTimeout,
        ):
            # The transport can fail after the expected bytes arrive. Check the final
            # size and digest below before deciding whether to publish.
            if not count or count != size_bytes:
                if attempt == MAX_RETRIES:
                    raise
                continue
        if time.monotonic() > deadline:
            raise ValueError("The artifact transfer exceeded its size or time limit")
        if count == size_bytes:
            verified = await _verify_staged_original(target, size_bytes, sha256, deadline=deadline)
            return suffix, verified
    raise ValueError("Artifact bytes failed the expected size or SHA-256 check")


async def download_original(client, *, endpoint, token, directory, artifact_id, size_bytes, sha256):
    endpoint = _endpoint(endpoint)
    try:
        artifact_id = UUID(artifact_id)
    except (AttributeError, ValueError):
        raise ValueError("An artifact UUID from AI Station is required") from None
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise ValueError("Set AI_STATION_MCP_TOKEN in the client's private environment")
    if type(size_bytes) is not int or not 0 <= size_bytes <= MAX_BYTES:
        raise ValueError("The artifact size must be between 0 bytes and 2 GiB")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("The artifact SHA-256 must come from AI Station metadata")

    headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"}
    path, descriptor, reserved = _reserve_partial(directory)
    complete = False
    try:
        with os.fdopen(descriptor, "w+b") as target:
            deadline = time.monotonic() + MAX_SECONDS
            try:
                suffix, verified = await asyncio.wait_for(
                    _transfer(
                        client,
                        f"{endpoint}/artifacts/{artifact_id}",
                        headers,
                        target,
                        size_bytes,
                        sha256,
                        deadline=deadline,
                    ),
                    timeout=MAX_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                raise ValueError("The artifact transfer exceeded its size or time limit") from exc
        published = path.parent / f"attachment-{artifact_id.hex}-{uuid4().hex}{suffix}"
        with _staging_lock(directory):
            _private_directory(path.parent)
            current = path.lstat()
            # Closing the writer can update its timestamp on Windows.
            if (
                verified.st_size != size_bytes
                or current.st_size != size_bytes
                or not _same_staged_inode(verified, current)
                or (os.name == "posix" and current.st_mtime_ns != verified.st_mtime_ns)
            ):
                raise ValueError("The MCP download partial file changed before publication")
            os.utime(path, None)
            stamped = path.lstat()
            if not _same_staged_inode(verified, stamped) or stamped.st_size != verified.st_size:
                raise ValueError("The MCP download partial file changed before publication")
            path.rename(published)
            if not _same_staged_file(stamped, published.lstat()):
                raise ValueError("The MCP download file changed during publication")
        complete = True
        return published
    finally:
        if not complete:
            # Keep the transfer outcome if the staging directory now fails validation.
            with suppress(OSError, ValueError):
                _discard_partial(path, reserved)


async def _download_from_environment(directory, artifact_id, size_bytes, sha256):
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        return await download_original(
            client,
            endpoint=os.getenv("AI_STATION_MCP_ENDPOINT", ""),
            token=os.getenv("AI_STATION_MCP_TOKEN", ""),
            directory=directory,
            artifact_id=artifact_id,
            size_bytes=size_bytes,
            sha256=sha256,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prune-expired", action="store_true", help="Remove expired staged files")
    parser.add_argument("artifact_id", nargs="?", help="Library UUID returned by get_artifact")
    parser.add_argument(
        "size_bytes", nargs="?", type=int, help="Original size_bytes returned by get_artifact"
    )
    parser.add_argument("sha256", nargs="?", help="Original sha256 returned by get_artifact")
    args = parser.parse_args()
    values = (args.artifact_id, args.size_bytes, args.sha256)
    directory = Path(os.getenv("AI_STATION_MCP_DOWNLOAD_DIR", ""))
    try:
        if args.prune_expired:
            if any(value is not None for value in values):
                parser.error("Use --prune-expired without artifact arguments")
            print(f"Reclaimed {prune_expired(directory)} expired staging slot(s).")
            return
        if None in values:
            parser.error("Provide the artifact ID, size and SHA-256")
        path = asyncio.run(_download_from_environment(directory, *values))
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, httpx.HTTPError):
        parser.exit(1, "The AI Station attachment operation could not be completed\n")
    print(path)


if __name__ == "__main__":
    main()
