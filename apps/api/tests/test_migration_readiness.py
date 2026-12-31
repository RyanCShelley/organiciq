from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize(
    ("boot_state", "file_contents", "expected_status", "expected_state"),
    [
        ("ok", b"ok", 200, "ok"),
        ("failed", b"failed", 503, "failed"),
        ("failed", b"ok", 503, "failed"),
        ("ok", b"failed", 503, "failed"),
        ("ok", None, 503, "unknown"),
        ("ok", b"", 503, "unknown"),
        ("ok", b"invalid", 503, "unknown"),
        ("ok", b"\xff", 503, "unknown"),
        ("unknown", b"ok", 503, "unknown"),
        (None, b"ok", 503, "unknown"),
    ],
)
def test_ready_requires_success_for_this_boot(
    tmp_path, monkeypatch, boot_state, file_contents, expected_status, expected_state
):
    state_file = tmp_path / "migration-state"
    if file_contents is not None:
        state_file.write_bytes(file_contents)
    monkeypatch.setenv("MIGRATION_STATE_FILE", str(state_file))
    if boot_state is None:
        monkeypatch.delenv("MIGRATION_BOOT_STATE", raising=False)
    else:
        monkeypatch.setenv("MIGRATION_BOOT_STATE", boot_state)
    log_file = tmp_path / "migration-log"
    log_file.write_text("Database failure with private SQL", encoding="utf-8")
    monkeypatch.setenv("MIGRATION_LOG", str(log_file))

    with TestClient(app) as client:
        response = client.get("/ready")
        assert client.get("/health").status_code == 200

    assert response.status_code == expected_status
    assert response.json() == {
        "status": "ready" if expected_status == 200 else "not_ready",
        "migrations": expected_state,
    }


@pytest.mark.parametrize(
    ("migration_result", "expected_boot_state", "worker_started"),
    [
        ("success", "ok", True),
        ("failure", "failed", False),
        ("recording_error", "unknown", False),
        ("reset_error", "unknown", False),
    ],
)
def test_start_api_ignores_stale_state_and_gates_embedded_worker(
    tmp_path, migration_result, expected_boot_state, worker_started
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    commands = {
        "alembic": """
            test ! -e "$MIGRATION_STATE_FILE" || exit 14
            echo migrated > "$TEST_MARKERS/alembic"
            case "$TEST_MIGRATION_RESULT" in
                failure) exit 1 ;;
                recording_error) mkdir "$MIGRATION_STATE_FILE" ;;
            esac
        """,
        "python": 'echo started > "$TEST_MARKERS/worker"',
        "uvicorn": 'echo "$MIGRATION_BOOT_STATE" > "$TEST_MARKERS/api"',
    }
    for name, body in commands.items():
        command = bin_dir / name
        command.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        command.chmod(0o755)

    state_file = tmp_path / "migration-state"
    if migration_result == "reset_error":
        state_file.mkdir()
    else:
        state_file.write_text("ok", encoding="utf-8")

    script = Path(__file__).resolve().parents[1] / "scripts" / "start-api.sh"
    subprocess.run(
        ["sh", str(script)],
        cwd=script.parent.parent,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "EMBEDDED_WORKER": "true",
            "MIGRATION_BOOT_STATE": "ok",
            "MIGRATION_STATE_FILE": str(state_file),
            "MIGRATION_LOG": str(tmp_path / "migration-log"),
            "TEST_MARKERS": str(tmp_path),
            "TEST_MIGRATION_RESULT": migration_result,
        },
        capture_output=True,
        check=True,
        timeout=5,
    )

    assert (tmp_path / "api").read_text(encoding="utf-8").strip() == expected_boot_state
    assert (tmp_path / "worker").exists() == worker_started
    assert (tmp_path / "alembic").exists() == (migration_result != "reset_error")
    if expected_boot_state in {"ok", "failed"}:
        assert state_file.read_text(encoding="utf-8") == expected_boot_state
