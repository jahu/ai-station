"""Real disposable SQLite upgrades; no production database, Docker or models."""

import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from app import db as database
from app import desktop_upgrade as upgrade
from app.accounts import authenticate, bootstrap_admin, login
from app.config import get_settings
from app.db import alembic_config, control_session_factory, migrate, reset_engine
from app.models import Agent, Conversation
from app.runs import create_run, create_task
from fastapi.testclient import TestClient
from launch import ensure_recovery_finished
from sqlalchemy import URL, create_engine
from test_account_private_api import private_app as private_app

PREVIOUS, TARGET = "a" * 64, "b" * 64
HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()
NEW_INFERENCE_TABLES = {
    "inference_alias_grants": [],
    "inference_endpoints": [],
    "inference_requests": [],
    "mcp_local_inference_policies": [],
}


def installer_permissions(root):
    # Normal tests inherit the developer's cooperative umask. The desktop
    # installer creates private owned storage; do not relax production checks.
    for path in (root, root / "db", root / "runtime"):
        path.chmod(0o700)
    for path in (root / "db/ai-station.sqlite", root / "runtime/migrations.lock"):
        if path.exists():
            path.chmod(0o600)


def rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        result = {}
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            values = db.execute("SELECT * FROM " + quoted).fetchall()
            columns = {row[1] for row in db.execute("PRAGMA table_info(" + quoted + ")")}
            # 0043 only appends a nullable tombstone. Preserve all old values
            # and verify populated tombstones too when comparing modern DBs.
            if name in {"agents", "projects"} and "deleted_at" not in columns:
                values = [(*row, None) for row in values]
            if name == "run_dependencies" and "require_success" not in columns:
                values = [(*row, 1) for row in values]
            if name == "creative_sessions" and "creative_project_id" not in columns:
                values = [(*row, None) for row in values]
            if name == "conversations" and "mcp_integration_id" not in columns:
                values = [(*row, None) for row in values]
            if name == "conversations" and "mcp_personal_memory_granted" not in columns:
                values = [(*row, 0) for row in values]
            if name == "conversations" and "mcp_integration_name" not in columns:
                values = [(*row, None) for row in values]
            result[name] = sorted(values, key=repr)
        # Treat tables introduced by later migrations as empty in older copies.
        # Tables that already exist still have every row compared.
        result.setdefault("creative_projects", [])
        result.setdefault("studio_materials", [])
        result.setdefault("studio_revisions", [])
        result.setdefault("mcp_credentials", [])
        result.setdefault("mcp_operations", [])
        result.setdefault("mcp_mutation_receipts", [])
        return result


@pytest.fixture
def saved():
    root = get_settings().data_dir.resolve()
    with control_session_factory()() as session:
        user = bootstrap_admin(session, "Owner", "synthetic upgrade account password", local_setup=True)
        session.commit()
        grant = login(session, "Owner", "synthetic upgrade account password", remember_me=True)
        session.add(Conversation(title="Retained conversation", owner_id=user.id))
        session.add(
            Agent(name="Retained enabled agent", goal="Keep schedule", enabled=True, owner_id=user.id)
        )
        task = create_task(
            session, title="Retained task", prompt="Private synthetic prompt", capability="test"
        )
        create_run(session, task, run_type="test", capability="test", executor_type="fake")
        session.commit()
        token = grant.token
    reset_engine()  # Real offline handoff, not concurrent live SQLite ownership.
    installer_permissions(root)
    artifact = root / "artifacts/keep.txt"
    artifact.write_text("existing artifact bytes")
    return root, str(uuid4()), token


@pytest.fixture
def legacy_saved():
    root = get_settings().data_dir.resolve()
    reset_engine()
    legacy = root / "db/.legacy-upgrade-fixture.sqlite"
    engine = create_engine(URL.create("sqlite", database=str(legacy)))
    try:
        with engine.begin() as connection:
            config = alembic_config()
            config.attributes["connection"] = connection
            command.upgrade(config, "0041")
    finally:
        engine.dispose()
    os.replace(legacy, root / "db/ai-station.sqlite")
    installer_permissions(root)
    return root, str(uuid4()), None


def prepare(saved):
    root, identity, _ = saved
    return upgrade.prepare(root, identity, PREVIOUS, TARGET)


def test_prepare_publish_preserves_all_rows_cookie_agents_jobs_and_artifact(saved):
    root, identity, token = saved
    path = root / "db/ai-station.sqlite"
    before, source = rows(path), upgrade.fingerprint(root)
    result = prepare(saved)
    assert result["phase"] == "prepared" and upgrade.fingerprint(root) == source
    assert rows(root / result["backup_relative"]) == before
    assert (root / result["backup_relative"]).stat().st_mode & 0o777 == 0o600
    assert prepare(saved) == result  # Exact prepared resume never rewrites its backup.
    assert upgrade.publish(root, identity)["phase"] == "applied"
    assert rows(path) == before
    assert not (root / "runtime" / upgrade.MARKER).exists()
    assert (root / "artifacts/keep.txt").read_text() == "existing artifact bytes"
    migrate()
    with control_session_factory()() as session:
        assert authenticate(session, token) is not None
    assert "synthetic upgrade account password" not in json.dumps(result)


def test_desktop_upgrade_keeps_enabled_mcp_credential_grants_and_operation(saved):
    from app.db import utcnow
    from app.mcp_credentials import ENABLED_KEY, rotate
    from app.mcp_credentials import authenticate as authenticate_mcp
    from app.models import IntegrationCredential, McpOperation, Run, Setting
    from sqlalchemy import select

    root, identity, _ = saved
    path = root / "db/ai-station.sqlite"
    with control_session_factory()() as session:
        conversation = session.scalar(select(Conversation))
        credential = IntegrationCredential(
            owner_id=conversation.owner_id, name="Upgrade fixture", profile="custom", capabilities=["text"]
        )
        token = rotate(credential, None, utcnow())
        session.add_all([credential, Setting(key=ENABLED_KEY, value={"enabled": True})])
        session.flush()
        conversation.mcp_integration_id = credential.id
        run = session.scalar(select(Run))
        run.task.owner_id = run.owner_id = conversation.owner_id
        run.task.conversation_id = run.conversation_id = conversation.id
        receipt = McpOperation(
            integration_id=credential.id,
            task_id=run.task_id,
            run_id=run.id,
            conversation_id=conversation.id,
            tool="chat",
            request_hash="b" * 64,
        )
        session.add(receipt)
        session.commit()
        credential_id, operation_id, conversation_id = credential.id, receipt.id, conversation.id
        assert authenticate_mcp(session, token, accounts_active=True).id == credential_id
    reset_engine()
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.begin() as connection:
            config = alembic_config()
            config.attributes["connection"] = connection
            command.downgrade(config, "0050")
    finally:
        engine.dispose()

    before = rows(path)
    result = prepare(saved)
    assert rows(root / result["backup_relative"]) == before
    assert upgrade.publish(root, identity)["phase"] == "applied"
    after = rows(path)
    assert before.pop("alembic_version") == [("0050",)]
    assert after.pop("alembic_version") == [(HEAD,)]
    # Revision 0052 backfills the label of the integration that owns this conversation.
    [old_conversation] = before["conversations"]
    assert old_conversation[-1] is None
    before["conversations"] = [(*old_conversation[:-1], "Upgrade fixture")]
    assert after == {**before, **NEW_INFERENCE_TABLES}
    migrate()
    with control_session_factory()() as session:
        grant = authenticate_mcp(session, token, accounts_active=True)
        assert grant is not None and grant.id == credential_id and grant.capabilities == {"text"}
        assert session.get(McpOperation, operation_id).conversation_id == conversation_id
        assert session.get(Conversation, conversation_id).mcp_integration_id == credential_id
        assert session.get(Conversation, conversation_id).mcp_integration_name == "Upgrade fixture"


@pytest.mark.asyncio
@pytest.mark.parametrize("baseline", ["0050", "0051"], ids=["before-memory-grant", "with-memory-grant"])
async def test_mcp_sdk_recovers_its_operation_across_desktop_package_upgrade(
    saved, private_app, monkeypatch, baseline
):
    pytest.importorskip("mcp", reason="Requires the locked MCP SDK dependencies")
    import base64
    from contextlib import asynccontextmanager

    import httpx2
    from app.config import clear_settings_cache
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    monkeypatch.setenv("AI_STATION_PORT", "8791")
    clear_settings_cache()
    root, identity, _ = saved
    origin = "http://127.0.0.1:8791"
    endpoint = origin + "/mcp"
    settings_url = "/api/mcp/settings"
    memory_granted = baseline == "0051"
    grants = ["artifacts", "personal_memory", "text"] if memory_granted else ["artifacts", "text"]
    record = b"Benign evidence from the desktop lifecycle fixture."
    upload = {
        "kind": "document",
        "filename": "desktop-evidence.txt",
        "data_base64": base64.b64encode(record).decode("ascii"),
        "idempotency_key": "desktop-upgrade-upload",
    }

    @asynccontextmanager
    async def connect(token):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=private_app),
                headers={"Authorization": f"Bearer {token}"},
            ) as transport,
            streamable_http_client(endpoint, http_client=transport) as (read, write),
            ClientSession(read, write, read_timeout_seconds=5) as sdk,
        ):
            assert (await sdk.initialize()).server_info.name == "ai-station"
            yield sdk, transport

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=private_app), base_url=origin
    ) as browser:
        async with private_app.router.lifespan_context(private_app):
            (
                await browser.post(
                    "/api/auth/login",
                    json={"username": "Owner", "password": "synthetic upgrade account password"},
                )
            ).raise_for_status()
            settings = (await browser.get(settings_url)).raise_for_status().json()
            assert settings["enabled"] is False and settings["endpoint"] == endpoint
            (await browser.put(settings_url, json={"enabled": True})).raise_for_status()
            credential = (
                (
                    await browser.post(
                        "/api/mcp/credentials",
                        json={
                            "name": "Desktop preview client",
                            "profile": "custom",
                            "capabilities": grants,
                        },
                    )
                )
                .raise_for_status()
                .json()
            )
            async with connect(credential["token"]) as (sdk, _):
                capabilities = (await sdk.call_tool("get_capabilities", {})).structured_content
                assert capabilities["capabilities"] == grants
                saved_file = await sdk.call_tool("upload_artifact", upload)
                assert not saved_file.is_error
                artifact_id = saved_file.structured_content["id"]
                args = {
                    "message": "Keep this operation pending through the upgrade.",
                    "preferences": {"model": "fixture"},
                    "input_artifact_ids": [artifact_id],
                    "idempotency_key": "desktop-upgrade-retry",
                }
                result = await sdk.call_tool("chat", args)
                assert not result.is_error, result.structured_content
                accepted = result.structured_content
                assert accepted["status"] == "queued"

            preceding_token = None
            if memory_granted:
                preceding_token = credential["token"]
                integration_id = credential["credential"]["id"]
                rotated = (
                    (await browser.post(f"/api/mcp/credentials/{integration_id}/rotate"))
                    .raise_for_status()
                    .json()
                )
                assert rotated["credential"]["id"] == integration_id
                assert rotated["token"] != preceding_token
                credential = rotated

        reset_engine()
        path = root / "db/ai-station.sqlite"
        engine = create_engine(URL.create("sqlite", database=str(path)))
        try:
            with engine.begin() as connection:
                config = alembic_config()
                config.attributes["connection"] = connection
                command.downgrade(config, baseline)
        finally:
            engine.dispose()
        prepared = prepare(saved)
        assert rows(root / prepared["backup_relative"])["alembic_version"] == [(baseline,)]
        assert upgrade.publish(root, identity)["phase"] == "applied"

        async with (
            private_app.router.lifespan_context(private_app),
            connect(credential["token"]) as (sdk, http),
        ):
            settings = (await browser.get(settings_url)).raise_for_status().json()
            assert settings["enabled"] and settings["operational"]
            assert settings["endpoint"] == endpoint and settings["credentials"] == [credential["credential"]]
            grants_after = await sdk.call_tool("get_capabilities", {})
            assert not grants_after.is_error and grants_after.structured_content["capabilities"] == grants
            if preceding_token is not None:
                retired = await http.get(endpoint, headers={"Authorization": f"Bearer {preceding_token}"})
                assert retired.status_code == 401
            status = await sdk.call_tool("get_status", {"operation_id": accepted["operation_id"]})
            assert not status.is_error
            assert status.structured_content == accepted
            replay = await sdk.call_tool("chat", args)
            assert not replay.is_error and replay.structured_content == accepted
            repeated_upload = await sdk.call_tool("upload_artifact", upload)
            assert not repeated_upload.is_error
            assert repeated_upload.structured_content == saved_file.structured_content
            conflicting_upload = await sdk.call_tool("upload_artifact", {**upload, "filename": "other.txt"})
            assert conflicting_upload.is_error and conflicting_upload.structured_content["status_code"] == 409
            listed = await sdk.call_tool("list_artifacts", {"kind": "text"})
            assert not listed.is_error
            assert [item["id"] for item in listed.structured_content["artifacts"]] == [artifact_id]
            original = await sdk.call_tool(
                "get_artifact", {"artifact_id": artifact_id, "delivery": "download"}
            )
            assert not original.is_error
            url = original.structured_content["download_url"]
            assert url == f"{endpoint}/artifacts/{artifact_id}"
            assert (await http.get(url)).raise_for_status().content == record

            conversation = f"/api/chat/conversations/{accepted['conversation_id']}"
            view = (await browser.get(conversation)).raise_for_status().json()
            assert view["mcp_integration_name"] == "Desktop preview client"
            assert view["personal_memory"] is memory_granted
            assert view["personal_memory_available"] is memory_granted
            (await browser.put(settings_url, json={"enabled": False})).raise_for_status()
            assert (await http.post(endpoint, json={})).status_code == 401
            assert (await http.get(url)).status_code == 401
            assert (await browser.get(conversation)).raise_for_status().json() == view
            browser_file = await browser.get(f"/api/artifacts/{artifact_id}/file")
            assert browser_file.raise_for_status().content == record


def test_existing_same_filesystem_upgrade_keeps_its_request_and_staging_layout(saved):
    root, identity, _ = saved
    prepare(saved)
    folder = root / "desktop-upgrades" / identity
    assert "staged_relative" not in upgrade.read(folder / "request.json")
    assert (folder / "staged.sqlite").is_file()
    assert not (root / "db/desktop-upgrade-staging").exists()


def test_database_local_staging_preserves_cookie_rows_backup_and_exact_resume(saved, monkeypatch):
    root, identity, token = saved
    monkeypatch.setattr(upgrade, "separate_database_storage", lambda root, folder: True)
    path = root / "db/ai-station.sqlite"
    before = rows(path)
    result = prepare(saved)
    folder = root / "desktop-upgrades" / identity
    request = upgrade.read(folder / "request.json")
    expected = f"db/desktop-upgrade-staging/{identity}/staged.sqlite"
    assert request["staged_relative"] == expected and (root / expected).is_file()
    assert not (folder / "staged.sqlite").exists()
    assert (root / expected).stat().st_mode & 0o777 == 0o600
    backup = root / result["backup_relative"]
    frozen = (backup.read_bytes(), backup.stat().st_mtime_ns)
    assert prepare(saved) == result and (backup.read_bytes(), backup.stat().st_mtime_ns) == frozen
    assert upgrade.publish(root, identity)["phase"] == "applied" and rows(path) == before
    assert (backup.read_bytes(), backup.stat().st_mtime_ns) == frozen and rows(backup) == before
    assert not (root / expected).exists()
    migrate()
    with control_session_factory()() as session:
        assert authenticate(session, token) is not None


@pytest.mark.parametrize("after_replace", [False, True])
def test_database_local_migration_resumes_publication_without_rewriting_its_backup(
    legacy_saved, monkeypatch, after_replace
):
    root, identity, _ = legacy_saved
    monkeypatch.setattr(upgrade, "separate_database_storage", lambda root, folder: True)
    before = rows(root / "db/ai-station.sqlite")
    result = prepare(legacy_saved)
    backup = root / result["backup_relative"]
    frozen = (backup.read_bytes(), backup.stat().st_mtime_ns)
    original = upgrade.os.replace

    def crash(source, destination):
        if Path(destination) == root / "db/ai-station.sqlite":
            if after_replace:
                original(source, destination)
            raise SystemExit("synthetic exit during database-local publication")
        return original(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(upgrade.os, "replace", crash)
        with pytest.raises(SystemExit, match="synthetic exit"):
            upgrade.publish(root, identity)
    assert (root / "runtime" / upgrade.MARKER).is_file()
    assert upgrade.publish(root, identity)["phase"] == "applied"
    after = rows(root / "db/ai-station.sqlite")
    assert before.pop("alembic_version") == [("0041",)]
    assert after.pop("alembic_version") == [(HEAD,)]
    assert after == {**before, **NEW_INFERENCE_TABLES}
    assert (backup.read_bytes(), backup.stat().st_mtime_ns) == frozen


@pytest.mark.parametrize("relative", ["../escape.sqlite", "/data/other.sqlite", "db/other/staged.sqlite"])
def test_database_stage_cannot_select_another_location(saved, relative):
    root, identity, _ = saved
    with pytest.raises(ValueError, match="staging location changed"):
        upgrade.staged_path(
            root,
            root / "desktop-upgrades" / identity,
            {"operation_id": identity, "staged_relative": relative},
            create=True,
        )
    assert not (root / "db/desktop-upgrade-staging").exists()


def test_replaced_database_stage_directory_preserves_external_files_and_original_db(
    saved, tmp_path, monkeypatch
):
    root, identity, _ = saved
    monkeypatch.setattr(upgrade, "separate_database_storage", lambda root, folder: True)
    prepare(saved)
    before = upgrade.fingerprint(root)
    parent = root / "db/desktop-upgrade-staging" / identity
    parent.rename(parent.with_name(identity + "-retained"))
    external = tmp_path / "external"
    external.mkdir()
    (external / "keep.txt").write_text("preserve unrelated data")
    parent.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe ownership or permissions"):
        upgrade.publish(root, identity)
    assert (
        upgrade.fingerprint(root) == before
        and (external / "keep.txt").read_text() == "preserve unrelated data"
    )
    assert upgrade.abort(root, identity)["phase"] == "aborted"


def test_cross_device_stage_is_refused_before_publication_phase_or_database_change(saved, monkeypatch):
    root, identity, _ = saved
    shared = Path("/dev/shm")
    if not shared.is_dir() or shared.stat().st_dev == (root / "db").stat().st_dev:
        pytest.skip("This refusal control requires two actual filesystems")
    prepare(saved)
    folder = root / "desktop-upgrades" / identity
    before = upgrade.fingerprint(root)
    with tempfile.TemporaryDirectory(prefix="ast-upgrade-", dir=shared) as temporary:
        foreign = Path(temporary) / "staged.sqlite"
        foreign.write_bytes((folder / "staged.sqlite").read_bytes())
        foreign.chmod(0o600)
        monkeypatch.setattr(upgrade, "staged_path", lambda *a, **kw: foreign)
        with pytest.raises(ValueError, match="another filesystem"):
            upgrade.publish(root, identity)
        assert upgrade.read(folder / "state.json")["phase"] == "prepared"
        assert upgrade.fingerprint(root) == before
        assert upgrade.abort(root, identity)["phase"] == "aborted"


@pytest.mark.parametrize(
    "marker",
    [
        upgrade.MARKER,
        "desktop-upgrade-dispatch-pending.json",
        "desktop-snapshot-pending.json",
        "desktop-restore-pending.json",
    ],
)
def test_pending_upgrade_blocks_api_migration_and_supervisor_start(saved, marker):
    from app.api import app

    root, _, _ = saved
    if marker == upgrade.MARKER:
        prepare(saved)
    else:
        (root / "runtime" / marker).write_text("Pre-dispatch installer fence")
    message = {
        "desktop-snapshot-pending.json": "pending private backup",
        "desktop-restore-pending.json": "pending private restore",
    }.get(marker, "pending offline desktop upgrade")
    before = upgrade.fingerprint(root)
    with pytest.raises(RuntimeError, match=message):
        migrate()
    with pytest.raises(RuntimeError, match=message):
        ensure_recovery_finished(root / "runtime")
    with pytest.raises(RuntimeError, match=message):
        with TestClient(app):
            pass
    assert upgrade.fingerprint(root) == before


@pytest.mark.parametrize(
    "marker",
    [
        upgrade.MARKER,
        "desktop-upgrade-dispatch-pending.json",
        "desktop-snapshot-pending.json",
        "desktop-restore-pending.json",
    ],
)
def test_api_rechecks_pending_upgrade_after_waiting_for_migration_lock(saved, monkeypatch, marker):
    root, _, _ = saved
    reached, errors = threading.Event(), []
    original = database.require_upgrade_finished

    def observe(path):
        original(path)
        reached.set()

    monkeypatch.setattr(database, "require_upgrade_finished", observe)

    def start():
        try:
            migrate()
        except Exception as error:
            errors.append(error)

    with (root / "runtime/migrations.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        worker = threading.Thread(target=start)
        worker.start()
        assert reached.wait(5)
        (root / "runtime" / marker).write_text("pending fixture")
    worker.join(timeout=10)
    assert not worker.is_alive() and len(errors) == 1 and isinstance(errors[0], RuntimeError)
    message = {
        "desktop-snapshot-pending.json": "pending private backup",
        "desktop-restore-pending.json": "pending private restore",
    }.get(marker, "pending offline desktop upgrade")
    assert message in str(errors[0])


def test_safe_abort_keeps_source_and_original_backup(saved):
    root, identity, _ = saved
    before = upgrade.fingerprint(root)
    result = prepare(saved)
    backup = root / result["backup_relative"]
    retained = backup.read_bytes()
    assert upgrade.abort(root, identity)["phase"] == "aborted"
    assert upgrade.fingerprint(root) == before and backup.read_bytes() == retained
    assert not (root / "runtime" / upgrade.MARKER).exists()
    assert upgrade.abort(root, identity)["phase"] == "aborted"
    migrate()


def test_lost_success_acknowledgement_is_read_only_after_new_application_writes(saved):
    root, identity, _ = saved
    prepare(saved)
    result = upgrade.publish(root, identity)
    with closing(sqlite3.connect(root / "db/ai-station.sqlite")) as db:
        db.execute("CREATE TABLE qa_after_update(value TEXT)")
        db.execute("INSERT INTO qa_after_update VALUES ('new application data')")
        db.commit()
    before = upgrade.fingerprint(root)
    with (root / "runtime/launcher.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        assert upgrade.status(root, identity) == result
        assert upgrade.publish(root, identity) == result
    assert upgrade.fingerprint(root) == before


@pytest.mark.parametrize("action,phase", [("abort", "aborted"), ("publish", "applied")])
def test_completion_resumes_if_process_exits_after_receipt_before_fence_removal(
    saved, monkeypatch, action, phase
):
    root, identity, _ = saved
    prepare(saved)
    before = rows(root / "db/ai-station.sqlite")
    operation = {"abort": upgrade.abort, "publish": upgrade.publish}[action]
    original = Path.unlink

    def interrupted(path, *args, **kwargs):
        if path == root / "runtime" / upgrade.MARKER:
            raise SystemExit("synthetic exit after completion receipt")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupted)
        with pytest.raises(SystemExit):
            operation(root, identity)
    assert (root / "runtime" / upgrade.MARKER).exists()
    assert operation(root, identity)["phase"] == phase
    assert rows(root / "db/ai-station.sqlite") == before
    assert not (root / "runtime" / upgrade.MARKER).exists()


def test_unicode_spaces_and_uri_characters_use_only_explicit_staging_connection(saved):
    root, identity, _ = saved
    moved = root.with_name("Application Support Łódź, 100% #?")
    before = rows(root / "db/ai-station.sqlite")
    root.rename(moved)
    upgrade.prepare(moved, identity, PREVIOUS, TARGET)
    upgrade.publish(moved, identity)
    assert rows(moved / "db/ai-station.sqlite") == before
    assert not root.exists()  # Config still names old root; Alembic must not use it.


@pytest.mark.parametrize(
    "url",
    ["sqlite:///:memory:", "sqlite:////unrelated/database.sqlite", "postgresql://neutral.invalid/station"],
)
def test_installer_cli_refuses_external_database_override_before_any_upgrade_write(saved, monkeypatch, url):
    import app.config

    root, identity, _ = saved
    with monkeypatch.context() as patch:
        patch.setattr(
            app.config, "get_settings", lambda: SimpleNamespace(data_dir=root, sqlite_url=lambda: url)
        )
        patch.setattr(
            sys,
            "argv",
            [
                "desktop_upgrade",
                "prepare",
                "--operation-id",
                identity,
                "--previous-bundle",
                PREVIOUS,
                "--target-bundle",
                TARGET,
            ],
        )
        patch.setattr(upgrade.signal, "signal", lambda *args: None)
        previous_mask = os.umask(0o077)
        try:
            with pytest.raises(ValueError, match="standard app-owned SQLite"):
                upgrade.main()
        finally:
            os.umask(previous_mask)
    assert not (root / "desktop-upgrades").exists()


def test_migration_failure_preserves_original_and_allows_safe_abort(saved, monkeypatch):
    root, identity, _ = saved
    before = upgrade.fingerprint(root)

    def failure(*args, **kwargs):
        raise RuntimeError("neutral staged migration failure")

    monkeypatch.setattr(upgrade.command, "upgrade", failure)
    with pytest.raises(RuntimeError, match="staged migration failure"):
        prepare(saved)
    assert upgrade.fingerprint(root) == before
    assert (root / "desktop-upgrades" / identity / "original.sqlite").exists()
    assert upgrade.abort(root, identity)["phase"] == "aborted"


def test_failed_copy_removes_only_its_incomplete_file_and_keeps_source(saved, monkeypatch):
    root, identity, _ = saved
    before = upgrade.fingerprint(root)
    original_connect = sqlite3.connect

    class ReadOnlySource:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def backup(self, target):
            target.execute("CREATE TABLE qa_partial(value TEXT)")
            target.commit()
            raise OSError("synthetic disk-full copy failure")

    def connect(path, *args, **kwargs):
        connection = original_connect(path, *args, **kwargs)
        return ReadOnlySource(connection) if isinstance(path, str) and "?mode=ro" in path else connection

    with monkeypatch.context() as patch:
        patch.setattr(upgrade.sqlite3, "connect", connect)
        with pytest.raises(OSError, match="disk-full"):
            prepare(saved)
    assert not (root / "desktop-upgrades" / identity / "original.sqlite").exists()
    assert upgrade.fingerprint(root) == before
    result = upgrade.abort(root, identity)
    assert result["phase"] == "aborted" and result["backup_verified"] is False


@pytest.mark.parametrize("after_replace", [False, True])
def test_interrupted_publication_resumes_same_operation_without_recopied_backup(
    legacy_saved, monkeypatch, after_replace
):
    root, identity, _ = legacy_saved
    before = rows(root / "db/ai-station.sqlite")
    result = prepare(legacy_saved)
    backup = root / result["backup_relative"]
    backup_identity = (backup.read_bytes(), backup.stat().st_mtime_ns)
    original = upgrade.os.replace

    def crash(source, destination):
        if Path(destination) == root / "db/ai-station.sqlite":
            if after_replace:
                original(source, destination)
            raise SystemExit("synthetic process exit during publication")
        return original(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(upgrade.os, "replace", crash)
        with pytest.raises(SystemExit):
            upgrade.publish(root, identity)
    assert (root / "runtime" / upgrade.MARKER).exists()
    with pytest.raises(ValueError, match="Publication began"):
        upgrade.abort(root, identity)
    assert upgrade.publish(root, identity)["phase"] == "applied"
    after = rows(root / "db/ai-station.sqlite")
    assert before.pop("alembic_version") == [("0041",)]
    assert after.pop("alembic_version") == [(HEAD,)]
    assert after == {**before, **NEW_INFERENCE_TABLES}
    assert (backup.read_bytes(), backup.stat().st_mtime_ns) == backup_identity


@pytest.mark.parametrize("change", ["original", "stage", "backup", "target"])
def test_changed_inputs_cannot_be_adopted_or_published(saved, change):
    root, identity, _ = saved
    prepare(saved)
    folder = root / "desktop-upgrades" / identity
    if change == "target":
        with pytest.raises(ValueError, match="input changed"):
            upgrade.prepare(root, identity, PREVIOUS, "c" * 64)
    else:
        path = (
            root / "db/ai-station.sqlite"
            if change == "original"
            else folder / ("staged.sqlite" if change == "stage" else "original.sqlite")
        )
        with path.open("ab") as target:
            target.write(b"changed bytes")
        with pytest.raises(ValueError, match="changed"):
            upgrade.publish(root, identity)
    assert (root / "runtime" / upgrade.MARKER).exists()
    if change == "stage":
        assert upgrade.abort(root, identity)["phase"] == "aborted"


def test_hot_wal_is_backed_up_and_publication_resumes_after_sidecar_removal(saved, monkeypatch):
    root, identity, _ = saved
    path = root / "db/ai-station.sqlite"
    subprocess.run(
        [
            sys.executable,
            "-IB",
            "-c",
            "import sqlite3,sys,os;db=sqlite3.connect(sys.argv[1]);db.execute('PRAGMA journal_mode=WAL');"
            "db.execute('CREATE TABLE qa_hot(value TEXT)');db.execute(\"INSERT INTO qa_hot VALUES ('retained WAL data')\");"
            "db.commit();os._exit(0)",
            str(path),
        ],
        check=True,
        timeout=10,
    )
    assert upgrade.fingerprint(root)["-wal"] is not None
    before = rows(path)
    result = prepare(saved)
    assert rows(root / result["backup_relative"]) == before
    original = upgrade.os.replace

    def crash(source, destination):
        if Path(destination) == path:
            assert not path.with_name(path.name + "-wal").exists()
            raise SystemExit("synthetic exit after sidecar removal")
        return original(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(upgrade.os, "replace", crash)
        with pytest.raises(SystemExit):
            upgrade.publish(root, identity)
    assert (root / "runtime" / upgrade.MARKER).exists()
    assert upgrade.publish(root, identity)["phase"] == "applied"
    assert rows(path) == before


@pytest.mark.parametrize("name", ["launcher.lock", "migrations.lock"])
def test_live_owner_or_migration_prevents_creating_upgrade_state(saved, name):
    root, _, _ = saved
    with (root / "runtime" / name).open("a") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="Stop the owned station"):
            prepare(saved)
    assert not (root / "runtime" / upgrade.MARKER).exists()


@pytest.mark.parametrize("kind", ["database-link", "sidecar-link", "backup-directory-link", "hardlink"])
def test_file_boundaries_refuse_links_without_mutating_external_data(saved, tmp_path, kind):
    root, _, _ = saved
    outside = tmp_path / "outside"
    outside.write_text("unrelated original bytes")
    database = root / "db/ai-station.sqlite"
    if kind == "database-link":
        database.unlink()
        database.symlink_to(outside)
    elif kind == "sidecar-link":
        database.with_name(database.name + "-wal").symlink_to(outside)
    elif kind == "backup-directory-link":
        (root / "desktop-upgrades").symlink_to(root / "artifacts", target_is_directory=True)
    else:
        os.link(database, tmp_path / "linked-database")
    with pytest.raises(ValueError):
        prepare(saved)
    assert outside.read_text() == "unrelated original bytes"
