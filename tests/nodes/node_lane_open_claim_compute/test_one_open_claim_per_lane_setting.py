# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whatever fails while ``lane_open_claims`` is read, the CLAIM is written and the receipt says unread (OMN-28694)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_second import (
    _accepted,
    _file_serve,
    _memory_serve,
    _send,
    _stamp,
)

pytestmark = pytest.mark.integration

_UNREAD = "setting-unread"
_SECRET = "private-deployment-fact"
_HANDLER = "omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect"
_RUNNER_ACTOR = "script:onex-remote-lane"
_MANUAL_ACTOR = "claude:sonnet:subagent"


def _serve(storage: str) -> tuple[Any, Callable[[], str]]:
    """A serve on one storage, and the text it has stored."""
    if storage == "database":
        handler, store = _memory_serve()
        return handler, store.text
    handler, ledger = _file_serve()
    return handler, ledger.read_text


def _bind(handler: Any, read: Callable[[], str | None]) -> None:
    handler_module = __import__(_HANDLER, fromlist=["_lane_open_claim_container"])
    handler.bind_lane_open_claim(handler_module._lane_open_claim_container(), read)


def _raising(error: BaseException) -> Callable[[], str | None]:
    def read() -> str | None:
        raise error

    return read


def _roots(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """A settings root with a readable record that says ``refuse``."""
    record = root / "work_ledger_serve_mode" / "overlay.yaml"
    record.parent.mkdir(parents=True)
    record.write_text("lane_open_claims: refuse\n", "utf-8")
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    # The suite's shared fixture stands a stub in for the declared source; these cases need the real one.
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        vars(declared_source.resolve_declared_overlay_store)["__wrapped__"],
    )
    return root


def _folder_closed(root: Path) -> Path:
    return root / "work_ledger_serve_mode"


def _root_closed(root: Path) -> Path:
    return root


def _bootstrap_closed(root: Path) -> Path:
    declared = root / "bootstrap.env"
    declared.write_text(f"{_SECRET}\n", "utf-8")
    provision = root / "node_settings_store_provision_effect" / "overlay.yaml"
    provision.parent.mkdir()
    provision.write_text(f"bootstrap_file: {declared}\n", "utf-8")
    return declared


@pytest.fixture
def closed() -> Iterator[list[Path]]:
    """Paths whose mode was taken away; given back so the folder can be removed."""
    paths: list[Path] = []
    yield paths
    for path in paths:
        path.chmod(0o700)


def _send_claim(handler: Any, actor: str, run: str, minute: int) -> Any:
    row = claim_row(new_lane(), run, _stamp(minute), actor=actor)
    try:
        return _send(handler, row)
    except Exception as error:
        raise AssertionError(
            f"an unread setting stopped the append: {type(error).__name__}"
        ) from error


def _merge_base_answer(storage: str, actor: str) -> Any:
    """What the step answers for this CLAIM when the rule is off, which is what it did before the rule."""
    handler, _ = _serve(storage)
    apply_setting(handler, "off")
    return _send_claim(handler, actor, "rlane-a-1", 0)


def _assert_unread_answer(
    storage: str,
    actor: str,
    handler: Any,
    text: Callable[[], str],
    error_class: str,
    caplog: pytest.LogCaptureFixture,
    hidden: str,
) -> None:
    before = _merge_base_answer(storage, actor)
    with caplog.at_level(logging.WARNING, logger=_HANDLER):
        answer = _send_claim(handler, actor, "rlane-a-2", 0)
    _accepted(answer)
    assert "rlane-a-2" in text(), "the CLAIM row was not appended"
    # A manual CLAIM is never judged, so the setting is not read and the receipt has no note.
    asked = actor == _RUNNER_ACTOR
    note = [_UNREAD] if asked else []
    assert answer.message == "\n".join(
        part for part in (before.message, *note) if part
    ), answer.message
    assert (answer.status, answer.exit_code, len(answer.ledger_lines)) == (
        before.status,
        before.exit_code,
        len(before.ledger_lines),
    )
    lines = [r for r in caplog.records if "lane_open_claims" in r.getMessage()]
    if not asked:
        assert not lines, "the setting of a manual CLAIM was read"
        return
    assert [r.getMessage().rsplit(" ", 1)[-1] for r in lines] == [error_class]
    assert all(r.exc_info is None for r in lines), "the log carries the traceback"
    assert hidden not in caplog.text, "the log carries the error's text"


@pytest.mark.parametrize("actor", [_RUNNER_ACTOR, _MANUAL_ACTOR])
@pytest.mark.parametrize("storage", ["database", "file"])
@pytest.mark.parametrize("close", [_folder_closed, _root_closed, _bootstrap_closed])
def test_one_open_claim_per_lane_setting_a_settings_path_that_cannot_be_opened(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    closed: list[Path],
    close: Callable[[Path], Path],
    storage: str,
    actor: str,
) -> None:
    handler, text = _serve(storage)
    root = _roots(monkeypatch, tmp_path / "root")
    path = close(root)
    path.chmod(0o000)
    closed.append(path)
    if os.access(path, os.R_OK):
        # A run as root opens what chmod closed, so the reader raises what the closed path would.
        _bind(handler, _raising(PermissionError(str(path))))
    _assert_unread_answer(
        storage, actor, handler, text, "PermissionError", caplog, str(root)
    )


@pytest.mark.parametrize("actor", [_RUNNER_ACTOR, _MANUAL_ACTOR])
@pytest.mark.parametrize("storage", ["database", "file"])
@pytest.mark.parametrize("error_type", [OSError, ValueError, RuntimeError])
def test_one_open_claim_per_lane_setting_a_reader_that_raises(
    caplog: pytest.LogCaptureFixture,
    error_type: type[Exception],
    storage: str,
    actor: str,
) -> None:
    handler, text = _serve(storage)
    _bind(handler, _raising(error_type(_SECRET)))
    _assert_unread_answer(
        storage, actor, handler, text, error_type.__name__, caplog, _SECRET
    )


@pytest.mark.parametrize("actor", [_RUNNER_ACTOR, _MANUAL_ACTOR])
@pytest.mark.parametrize("storage", ["database", "file"])
def test_one_open_claim_per_lane_setting_a_word_the_setting_does_not_know(
    caplog: pytest.LogCaptureFixture, storage: str, actor: str
) -> None:
    handler, text = _serve(storage)
    _bind(handler, lambda: _SECRET)
    _assert_unread_answer(storage, actor, handler, text, "ValueError", caplog, _SECRET)


@pytest.mark.parametrize("storage", ["database", "file"])
@pytest.mark.parametrize(
    "signal", [KeyboardInterrupt, SystemExit, asyncio.CancelledError]
)
def test_one_open_claim_per_lane_setting_an_interrupt_goes_up(
    signal: type[BaseException], storage: str
) -> None:
    handler, text = _serve(storage)
    _bind(handler, _raising(signal()))
    with pytest.raises(signal):
        _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert "rlane-a-1" not in text()


def test_one_open_claim_per_lane_setting_manual_file_never_reads() -> None:
    handler, text = _serve("file")
    reads: list[str] = []

    def read() -> str:
        reads.append("read")
        return "refuse"

    _bind(handler, read)
    _accepted(_send_claim(handler, _MANUAL_ACTOR, "rlane-a-1", 0))
    assert "rlane-a-1" in text()
    assert reads == []


def test_one_open_claim_per_lane_setting_warning_has_only_error_class(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler, _ = _serve("database")
    _bind(handler, _raising(RuntimeError(_SECRET)))
    with caplog.at_level(logging.WARNING, logger=_HANDLER):
        _accepted(_send_claim(handler, _RUNNER_ACTOR, "rlane-a-1", 0))
    assert [r.getMessage() for r in caplog.records if r.name == _HANDLER] == [
        "work-ledger: lane_open_claims could not be read: RuntimeError"
    ]
