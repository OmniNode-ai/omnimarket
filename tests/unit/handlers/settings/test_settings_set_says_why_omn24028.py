# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex settings set` says in one sentence why nothing changed, and `get` shows a whole-document setting (OMN-24028).

Measured on the dev store 2026-12-22: the broker refused a set because the login held no write grant on the topic the
set had moved to, and the command said only "The setting was not changed". `get --with-revision`, the command a refused
set points to, answered "holds no value" for every setting whose value is the whole document.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from omnibase_infra.errors import EventTopicAuthorizationError

from omnimarket.handlers.overlay_store.store_bus_to_end import (
    OverlayStoreEndNotReachedError,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
from omnimarket.nodes.node_overlay_setting_set_effect import runtime_overlay_setting_set
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    LiveRecordStaleError,
    SettingBaseRevisionStaleError,
    SettingReplyTimeoutError,
    SettingValueInvalidError,
    SettingWriteConflictError,
)

pytestmark = pytest.mark.unit

OVERLAY = "delegation_check_responders"
KEY = "responders"
WHOLE_OVERLAY = "write_guard_allowed_roots"
WRITE_TOPIC = "onex.cmd.omnimarket.overlay-store-write-requested.v1"
RAW = "broker-host-7:9092"
ALL_SENTENCES = (
    "may not write to",
    "No settings writer answered",
    "another change came first",
    "could not read its newest value",
    "Run onex doctor to check the bus and the store",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _set_that_raises(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> Result:
    """The real command and the real setter command line, with the run inside it ending in ``exc``."""

    async def failing(*_args: Any, **_kwargs: Any) -> None:
        raise exc

    monkeypatch.setattr(
        runtime_overlay_setting_set,
        "load_structured_overlay",
        lambda *_a, **_k: ModelOverlayStoreLoadOverlay(
            bus="inmemory", loaded_by="test"
        ),
    )
    monkeypatch.setattr(runtime_overlay_setting_set, "_run", failing)
    return CliRunner().invoke(
        settings_group, ["set", OVERLAY, KEY, "[]", "--actor", "a"], obj={}
    )


@pytest.mark.parametrize(
    ("exc", "code", "reason", "next_step"),
    [
        (
            EventTopicAuthorizationError(f"refused at {RAW}"),
            77,
            f"this computer's login may not write to {WRITE_TOPIC}",
            "Ask for write access to that topic",
        ),
        (
            SettingReplyTimeoutError(f"no reply from {RAW}"),
            70,
            "No settings writer answered within 150 seconds",
            f"Run onex settings get {OVERLAY} {KEY}",
        ),
        (
            SettingBaseRevisionStaleError(f"stale at {RAW}"),
            75,
            "another change came first",
            f"Run onex settings get {OVERLAY} {KEY} --with-revision",
        ),
        (
            SettingWriteConflictError(f"conflict at {RAW}"),
            75,
            "another change came first",
            f"Run onex settings get {OVERLAY} {KEY} --with-revision",
        ),
        (
            OverlayStoreEndNotReachedError(f"unread at {RAW}"),
            69,
            "could not read its newest value in time",
            "Run onex doctor",
        ),
        (
            LiveRecordStaleError(f"old at {RAW}"),
            69,
            "could not read its newest value in time",
            "Run onex doctor",
        ),
    ],
)
def test_a_refused_set_says_why_and_what_to_do_next(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    code: int,
    reason: str,
    next_step: str,
) -> None:
    result = _set_that_raises(monkeypatch, exc)
    assert result.exit_code == code, result.output
    assert reason in result.output
    assert next_step in result.output
    # OMN-27741 AC5: the sentence is one line, and the typed refusal follows it on a second.
    sentence, typed = result.output.strip().splitlines()
    assert reason in sentence
    assert RAW not in sentence
    assert typed.startswith(f"{type(exc).__name__}: ")
    assert "Traceback" not in result.output
    assert RAW in (home / ".onex" / "logs" / "onex.log").read_text(encoding="utf-8")


def test_an_unnamed_refusal_keeps_the_general_sentence_and_exit_65(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _set_that_raises(monkeypatch, SettingValueInvalidError("no"))
    assert result.exit_code == 65
    assert "The setting was not changed. Run onex doctor" in result.output
    assert not any(sentence in result.output for sentence in ALL_SENTENCES[:4])


def _whole_document_store(document: dict[str, Any]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    asyncio.run(
        store.write_version(
            {
                "overlay_id": WHOLE_OVERLAY,
                "digest": "d" * 64,
                "document": document,
                "source_ref": "test",
                "loaded_by": "test",
                "loaded_at": "2026-12-22T14:55:24+00:00",
            }
        )
    )
    return store


def test_get_and_list_show_a_whole_document_setting() -> None:
    document = {"registry_roots": ["omni_worktrees"], "home_roots": []}
    table = _whole_document_store(document)
    got = CliRunner().invoke(
        settings_group,
        ["get", WHOLE_OVERLAY, "roots", "--with-revision"],
        obj={"table": table},
    )
    assert got.exit_code == 0, got.output
    assert json.loads(got.output)["value"] == document
    listed = CliRunner().invoke(
        settings_group, ["list", "--overlay", WHOLE_OVERLAY], obj={"table": table}
    )
    assert "<unset>" not in listed.output
    assert "omni_worktrees" in listed.output


def test_get_of_a_whole_document_setting_the_store_lacks_still_says_so() -> None:
    got = CliRunner().invoke(
        settings_group,
        ["get", WHOLE_OVERLAY, "roots"],
        obj={"table": InMemoryOverlayStore()},
    )
    assert got.exit_code != 0
    assert "holds no value" in got.output
