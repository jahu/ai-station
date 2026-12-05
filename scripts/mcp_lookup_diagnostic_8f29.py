"""Temporary diagnostics for the isolated synthetic MCP lookup CI branch."""

import gc
import json
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import anyio.to_thread
from sqlalchemy import event
from sqlalchemy.engine import Engine

clock = time.monotonic
cpu_clock = time.process_time
local = threading.local()
active = {}
serial = 0
gc_marks = {}


def emit(event, **fields):
    sys.stdout.write("MCP-DIAG " + json.dumps({"event": event, "t": round(clock(), 3), **fields}) + "\n")
    sys.stdout.flush()


def gc_event(phase, info):
    key = info["generation"]
    if phase == "start":
        gc_marks[key] = (clock(), cpu_clock())
    elif key in gc_marks:
        start, cpu = gc_marks.pop(key)
        if (elapsed := clock() - start) >= 0.1:
            emit("gc", generation=key, elapsed=round(elapsed, 3), cpu=round(cpu_clock() - cpu, 3))


def before_sql(conn, cursor, statement, params, context, many):
    if row := getattr(local, "row", None):
        row["sql_started"] = clock()
        row["sql_kind"] = statement.split(maxsplit=1)[0].upper()


def after_sql(conn, cursor, statement, params, context, many):
    if row := getattr(local, "row", None):
        elapsed = clock() - row.pop("sql_started")
        row.pop("sql_kind")
        row["sql_count"] += 1
        row["sql_total"] += elapsed
        row["sql_max"] = max(row["sql_max"], elapsed)


def sample(stop):
    samples = Counter()
    while not stop.wait(0.10):
        frames = sys._current_frames()
        for ident, row in tuple(active.items()):
            if clock() - row["submitted"] < 0.25 or samples[ident] >= 12:
                continue
            samples[ident] += 1
            frame = frames.get(row.get("thread", row["loop_thread"]))
            stack = []
            for _ in range(10):
                if frame is None:
                    break
                stack.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}:{frame.f_code.co_name}")
                frame = frame.f_back
            emit(
                "stack", id=ident, op=row["op"], started="thread" in row, sql=row.get("sql_kind"), stack=stack
            )


def tracer(original):
    async def trace(fn, *args, **kwargs):
        global serial
        serial += 1
        ident = serial
        op = getattr(fn, "__name__", type(fn).__name__)
        if len(args) > 1 and hasattr(args[1], "handler"):
            op = args[1].handler.__name__
        limiter = anyio.to_thread.current_default_thread_limiter()
        row = dict(
            op=op,
            submitted=clock(),
            loop_thread=threading.get_ident(),
            process_cpu=cpu_clock(),
            sql_count=0,
            sql_total=0.0,
            sql_max=0.0,
            limiter_borrowed=limiter.borrowed_tokens,
            limiter_total=limiter.total_tokens,
            limiter_waiting=limiter.statistics().tasks_waiting,
        )
        active[ident] = row

        def run(*worker_args, **worker_kwargs):
            row.update(started=clock(), thread=threading.get_ident())
            cpu = time.thread_time()
            local.row = row
            try:
                return fn(*worker_args, **worker_kwargs)
            finally:
                row.update(ended=clock(), worker_cpu=time.thread_time() - cpu)
                local.row = None

        status = "ok"
        try:
            return await original(run, *args, **kwargs)
        except BaseException as exc:
            status = type(exc).__name__
            raise
        finally:
            done = clock()
            active.pop(ident, None)
            if done - row["submitted"] > 0.10 or status != "ok":
                started, ended = row.get("started", done), row.get("ended", done)
                emit(
                    "offload",
                    id=ident,
                    op=op,
                    status=status,
                    queue=round(started - row["submitted"], 3),
                    work=round(ended - started, 3),
                    delivery=round(done - ended, 3),
                    worker_cpu=round(row.get("worker_cpu", 0), 3),
                    process_cpu=round(cpu_clock() - row["process_cpu"], 3),
                    sql_count=row["sql_count"],
                    sql_total=round(row["sql_total"], 3),
                    sql_max=round(row["sql_max"], 3),
                    borrowed=row["limiter_borrowed"],
                    total=row["limiter_total"],
                    waiting=row["limiter_waiting"],
                )

    return trace


def pytest_sessionstart(session):
    import sqlite3

    import pytest
    from app import mcp_http, mcp_protocol

    mcp_http.run_in_threadpool = tracer(mcp_http.run_in_threadpool)
    mcp_protocol.run_in_threadpool = tracer(mcp_protocol.run_in_threadpool)
    event.listen(Engine, "before_cursor_execute", before_sql)
    event.listen(Engine, "after_cursor_execute", after_sql)
    gc.callbacks.append(gc_event)
    session.config.lookup_stop = threading.Event()
    threading.Thread(target=sample, args=(session.config.lookup_stop,), daemon=True).start()
    emit(
        "environment",
        python=sys.version.split()[0],
        sqlite=sqlite3.sqlite_version,
        pytest=pytest.__version__,
        gc_threshold=gc.get_threshold(),
    )


def pytest_sessionfinish(session):
    session.config.lookup_stop.set()
    gc.callbacks.remove(gc_event)
