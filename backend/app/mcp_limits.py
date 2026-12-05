"""Bounded HTTP admission and recent request diagnostics for MCP integrations."""

from asyncio import create_task
from collections import Counter, OrderedDict
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

from fastapi import HTTPException

MAX_RECENT_REQUESTS = 1024
RECENT_REQUEST_MAX_AGE = 24 * 60 * 60
MAX_INFLIGHT_AUTHORIZATIONS = 16
MAX_INFLIGHT_REQUESTS = 32
MAX_INFLIGHT_WAIT_READS = 8
MAX_INFLIGHT_POLL_READS = 8
MAX_INFLIGHT_ARTIFACT_READS = 8
MAX_INFLIGHT_RUNTIME_PROBES = 4


class Admission:
    def __init__(self, *, max_requests=120, max_inflight=8, clock=monotonic):
        self.max_requests = max_requests
        self.max_inflight = max_inflight
        self.max_downloads = max(1, max_inflight - 1)
        self.clock = clock
        self.lock = Lock()
        self.window = clock()
        self.requests = Counter()
        self.active = Counter()
        self.active_downloads = Counter()
        self.total_requests = 0
        self.total_active = 0
        self.total_downloads = 0
        self.authorizing = 0
        self.wait_reads = set()
        self.poll_reads = set()
        self.artifact_reads = set()
        self.runtime_probes = set()
        self.authorization_checks = set()
        self.download_preparations = set()
        self.recent = OrderedDict()

    def start_wait_read(self, read, *args):
        return self._start_bounded_read(self.wait_reads, MAX_INFLIGHT_WAIT_READS, read, *args)

    def start_poll_read(self, read, *args):
        return self._start_bounded_read(self.poll_reads, MAX_INFLIGHT_POLL_READS, read, *args)

    def start_artifact_read(self, read, *args):
        return self._start_bounded_read(self.artifact_reads, MAX_INFLIGHT_ARTIFACT_READS, read, *args)

    def start_runtime_probe(self, read, *args):
        return self._start_bounded_read(self.runtime_probes, MAX_INFLIGHT_RUNTIME_PROBES, read, *args)

    def _start_bounded_read(self, reads, capacity, read, *args):
        with self.lock:
            if len(reads) >= capacity:
                return None
            return self._track_read(reads, create_task(read(*args)))

    def start_authorization(self, check, request, lookup):
        task = create_task(check(request, lookup))
        with self.lock:
            return self._track_read(self.authorization_checks, task)

    def start_download_preparation(self, prepare, *args):
        with self.lock:
            return self._track_read(self.download_preparations, create_task(prepare(*args)))

    def _track_read(self, reads, task):
        reads.add(task)
        task.add_done_callback(lambda finished: self._finish_read(reads, finished))
        return task

    def _finish_read(self, reads, task):
        with self.lock:
            reads.discard(task)
        # Retrieve the exception even when the caller stopped waiting.
        if not task.cancelled():
            task.exception()

    def record_response(self, identity, request_id, surface, status, *, tool_error=None):
        # Renewing a token preserves its integration ID, but not its connection evidence.
        key = (identity.id, identity.credential_revision)
        with self.lock:
            result = {
                "responded_at": datetime.now(UTC).isoformat(),
                "http_status": status,
                "request_id": request_id,
                "surface": surface,
            }
            if tool_error is not None:
                code, name = tool_error
                result["tool_status_code"] = code
                if name is not None:
                    result["tool_name"] = name
            self.recent[key] = (self.clock(), result)
            self.recent.move_to_end(key)
            if len(self.recent) > MAX_RECENT_REQUESTS:
                self.recent.popitem(last=False)

    def recent_requests(self, credentials):
        with self.lock:
            now = self.clock()
            return {
                key[0]: dict(record[1])
                for key in credentials
                if (record := self.recent.get(key)) is not None and now - record[0] < RECENT_REQUEST_MAX_AGE
            }

    @contextmanager
    def authorization_slot(self):
        with self.lock:
            if self.authorizing >= MAX_INFLIGHT_AUTHORIZATIONS:
                raise HTTPException(429, "MCP authorization is busy", headers={"Retry-After": "1"})
            self.authorizing += 1
        try:
            yield
        finally:
            with self.lock:
                self.authorizing -= 1

    @contextmanager
    def slot(self, integration_id, *, download=False):
        with self.lock:
            now = self.clock()
            if now - self.window >= 60:
                self.requests.clear()
                self.total_requests = 0
                self.window = now
            if self.active[integration_id] >= self.max_inflight or self.total_active >= MAX_INFLIGHT_REQUESTS:
                raise HTTPException(429, "Too many MCP requests in flight", headers={"Retry-After": "1"})
            if download and (
                self.active_downloads[integration_id] >= self.max_downloads
                or self.total_downloads >= MAX_INFLIGHT_REQUESTS - 1
            ):
                raise HTTPException(429, "Too many MCP downloads in flight", headers={"Retry-After": "1"})
            if self.requests[integration_id] >= self.max_requests or self.total_requests >= 1200:
                retry = max(1, 60 - int(now - self.window))
                raise HTTPException(
                    429, "MCP request rate limit reached", headers={"Retry-After": str(retry)}
                )
            self.requests[integration_id] += 1
            self.total_requests += 1
            self.active[integration_id] += 1
            self.total_active += 1
            if download:
                self.active_downloads[integration_id] += 1
                self.total_downloads += 1
        try:
            yield
        finally:
            with self.lock:
                self.active[integration_id] -= 1
                self.total_active -= 1
                if self.active[integration_id] == 0:
                    del self.active[integration_id]
                if download:
                    self.active_downloads[integration_id] -= 1
                    self.total_downloads -= 1
                    if self.active_downloads[integration_id] == 0:
                        del self.active_downloads[integration_id]
