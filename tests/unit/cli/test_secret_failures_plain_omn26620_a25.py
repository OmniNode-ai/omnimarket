# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25 (AC167, AC168, AC170): ``onex secret`` and the model keys fail plainly.

One test per place that showed raw text. Each plants the failure (an OS error with a path, a
SQLite error, a bus error, a validation error) and fails if any of that text is shown. The raw
text must be in ~/.onex/logs/onex.log instead, and the shown sentence must be the one in
tui_design.yaml.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner

from omnimarket.cli import cli_secret
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.cli_failure import LOG_NAME
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_RAW_PLANTS = (
    "OperationalError",
    "SQLiteError",
    "disk I/O error",
    "Errno",
    "broker-x.example.test:9092",
    "ValidationError",
    "validation error",
    "reader_client_id",
    "Traceback",
    "BYOK_CODING_PLAN_NOT_PERMITTED",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path


def _log(home: Path) -> str:
    path = home / ".onex" / "logs" / LOG_NAME
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _assert_plain(shown: str, home: Path) -> None:
    assert str(home) not in shown, shown
    assert "/tmp" not in shown, shown
    for raw in _RAW_PLANTS:
        assert raw not in shown, (raw, shown)


def _word(name: str, **values: object) -> str:
    return str(tui_design().words[name]).format(**values)


def test_bus_lane_failure_shows_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.delegated_test_loop import lane_bus

    class _Refused:
        async def __aenter__(self) -> Any:
            raise lane_bus.LabRunBusError(
                "broker broker-x.example.test:9092 refused: Errno 111"
            )

        async def __aexit__(self, *_: object) -> None:
            return None

    def opener(bus: str, lane: str, kafka_bootstrap: str | None, workspace: Any) -> Any:
        return _Refused()

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    monkeypatch.setattr(cli_secret, "_tenant_key_event_bus", lambda: None)
    monkeypatch.setattr(cli_secret, "_environment_names_broker", lambda: False)

    async def register(_bus: Any) -> None:
        return None

    with pytest.raises(click.ClickException) as raised:
        asyncio.run(cli_secret._register_on_declared_bus(register, lane="lane-a"))
    assert raised.value.message == _word("secret_bus_lane_failed", lane="lane-a")
    _assert_plain(raised.value.message, home)
    assert "broker-x.example.test:9092" in _log(home)


def test_check_captured_not_configured_shows_one_sentence(home: Path) -> None:
    result = CliRunner().invoke(cli_secret.secret_group, ["check-captured", "ref.one"])
    assert result.exit_code != 0
    assert _word("secret_reader_not_configured") in result.output
    _assert_plain(result.output, home)
    assert "config.yaml" in _log(home)


def test_check_captured_invalid_request_shows_one_sentence(home: Path) -> None:
    result = CliRunner().invoke(
        cli_secret.secret_group, ["check-captured", "", "--accessor", ""]
    )
    assert result.exit_code != 0
    assert _word("secret_captured_request_invalid") in result.output
    _assert_plain(result.output, home)
    assert "String should have at least" in _log(home) or "validation" in _log(home)


def test_review_gateway_refused_options_show_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = home / "overlay.yaml"
    overlay.write_text("cloud_review_refused_repositories: [r1]\n", encoding="utf-8")
    monkeypatch.setattr(cli_secret, "_resolve_bound_host", lambda _host: "host-a")
    result = CliRunner().invoke(
        cli_secret.models_group,
        [
            "review-gateway",
            "--tenant",
            "t1",
            "--model",
            "claude-sonnet-5-5",
            "--bind",
            "127.0.0.1:99999",
            "--privacy-overlay",
            str(overlay),
            "--dry-run",
        ],
    )
    assert result.exit_code != 0
    assert _word("secret_review_gateway_options") in result.output
    _assert_plain(result.output, home)
    assert "bind_port" in _log(home)


def test_pending_file_unreadable_names_only_the_onex_path(home: Path) -> None:
    pending = home / ".onex" / model_keys.PENDING_CREDENTIAL_EVENTS_NAME
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"\xff\xfe not json")
    with pytest.raises(model_keys.ModelKeyRefusedError) as raised:
        model_keys._read_pending(pending)
    assert str(raised.value) == _word(
        "model_key_pending_unreadable",
        file="~/.onex/" + model_keys.PENDING_CREDENTIAL_EVENTS_NAME,
    )
    assert str(home) not in str(raised.value)


def test_pending_apply_failure_hides_the_sqlite_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = home / ".onex" / "store.db"
    pending = model_keys._pending_events_path(db)
    pending.parent.mkdir(parents=True)
    pending.write_text('{"kind": "registered", "payload": {}}\n', encoding="utf-8")

    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error at /srv/db/x.db")

    monkeypatch.setattr(model_keys, "_read_pending", lambda _path: [{}])
    monkeypatch.setattr(model_keys, "_apply_events", broken)
    with pytest.raises(model_keys.ModelKeyRefusedError) as raised:
        model_keys.drain_pending_credential_events(db)
    _assert_plain(str(raised.value), home)
    assert "/srv/db/x.db" not in str(raised.value)
    assert "disk I/O error at /srv/db/x.db" in _log(home)
    assert pending.exists()  # kept, as the sentence says


class _Event:
    def model_dump(self, mode: str = "json") -> dict[str, str]:
        return {}


class _Result:
    events = (_Event(),)
    operation = "set"
    secret_ref = "llm.openrouter.api_key"


@pytest.mark.parametrize("saved", [True, False])
def test_credentials_page_fold_failure_hides_the_sqlite_text(
    home: Path, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    db = home / ".onex" / "store.db"
    db.parent.mkdir(parents=True)

    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error at /srv/db/x.db")

    def cannot_save(*_: object) -> None:
        raise OSError(28, "No space left on device", "/srv/db/pending")

    monkeypatch.setattr(model_keys, "_apply_events", broken)
    if not saved:
        monkeypatch.setattr(model_keys, "_write_pending", cannot_save)
    monkeypatch.setattr(model_keys, "ModelCredentialRegisteredEvent", _Event)
    with pytest.raises(model_keys.ModelKeyRefusedError) as raised:
        model_keys.fold_credential_events(_Result(), db)  # type: ignore[arg-type]
    shown = str(raised.value)
    _assert_plain(shown, home)
    assert "/srv/db" not in shown
    assert "No space left" not in shown
    assert ("saved in" in shown) is saved
    assert "disk I/O error at /srv/db/x.db" in _log(home)


def test_plan_not_permitted_hides_the_typed_code(home: Path) -> None:
    with pytest.raises(model_keys.ModelKeyRefusedError) as raised:
        model_keys.resolve_plan("glm", "k", "coding_plan")
    shown = str(raised.value)
    _assert_plain(shown, home)
    assert shown.startswith("Nothing was stored.")
    assert "BYOK_CODING_PLAN_NOT_PERMITTED" in _log(home)


def test_revoke_store_failure_shows_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.cli import cli_secret as module

    async def broken(*_: object, **__: object) -> str:
        raise module.CredentialStoreError("sqlite OperationalError: disk I/O error")

    monkeypatch.setattr(module, "revoke_tenant_key_handler", broken)
    monkeypatch.setattr(module, "_resolve_bound_host", lambda _host: None)
    monkeypatch.setattr(module, "_lab_host_bus_lane", lambda _host: None)
    result = CliRunner().invoke(
        module.secret_group,
        ["revoke-tenant-key", "ref.one", "--tenant", "t1"],
    )
    assert result.exit_code != 0
    assert _word("cli_failed_try_doctor") in result.output
    _assert_plain(result.output, home)
    assert "disk I/O error" in _log(home)
