# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The SessionStart recovery route of the hook adapter (OMN-27486, plan task RC.8).

The bus is stood in by a client that answers with the block the real
``node_session_recovery_orchestrator`` renderer builds from the fixture ledger, so the
stamps asserted are the renderer's, not a string the test wrote.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers import session_opt_in
from omnimarket.nodes.node_claude_code_binding_render_compute.handlers.handler_binding_render import (
    HandlerClaudeCodeBindingRender,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.handlers.handler_client_bindings_loader import (
    load_client_section,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.models import (
    ModelReceiptEvent,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.runtime_claude_code_hook_cli import (
    main,
)
from omnimarket.nodes.node_operator_access_mode_effect import (
    runtime_operator_hook_cli as operator_hook,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
    HandlerSessionRecovery,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelSessionRecoveryRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolCaptureReader,
    ProtocolPromiseReader,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue

from omnimarket.models.claude_code_binding import (
    EnumClientMaxMode,
    ModelBindingRenderRequest,
)

ROW = "session_recovery"
SESSION_ID = "session-recovery-1"
REPO = Path(__file__).resolve().parents[3]
LEDGER = REPO / "tests/fixtures/session_recovery/RECOVERY_WINDOW_LEDGER.md"
ORCHESTRATOR_CONTRACT = (
    REPO / "src/omnimarket/nodes/node_session_recovery_orchestrator/contract.yaml"
)
IN_FORCE_HOLD_AND_RULING = (
    "2026-12-01T08:00:00Z",
    "2026-12-18T14:00:00Z",
    "2026-12-18T12:00:00Z",
)


class _Empty:
    def captures(self, since: datetime) -> tuple[()]:
        return ()

    def promises(self, lane: str, now: datetime) -> tuple[()]:
        return ()


class _Container:
    def get_service(self, protocol: object) -> object:
        assert protocol in (ProtocolCaptureReader, ProtocolPromiseReader)
        return _Empty()


def _rendered_block() -> str:
    handler = HandlerSessionRecovery(cast(ModelONEXContainer, _Container()))
    return handler.handle(
        ModelSessionRecoveryRequest(
            ledger_text=LEDGER.read_text(encoding="utf-8"),
            session_lane="lane-s",
            window_from=datetime(2026, 12, 18, 8, tzinfo=UTC),
            now=datetime(2026, 12, 19, 8, tzinfo=UTC),
        )
    ).block


class BrokerRefusedError(Exception):
    """A bus error outside the OSError and RuntimeError families, as the live client raises."""


class RecoveryClient:
    """Answers block-ready after ``delay_s``; like the bus client it stops at deadline_ms."""

    def __init__(
        self,
        *,
        delay_s: float = 0.0,
        reply: str = "ready",
        raises: type[Exception] | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._delay_s = delay_s
        self._reply = reply
        self._raises = raises

    def publish_and_await(
        self,
        *,
        topic: str,
        command_type: str,
        payload: dict[str, JsonValue],
        awaited_events: tuple[str, ...],
        deadline_ms: int,
    ) -> tuple[ModelReceiptEvent, ...]:
        self.calls.append(
            {"topic": topic, "payload": payload, "deadline_ms": deadline_ms}
        )
        if self._raises is not None:
            raise self._raises("bus")
        if self._delay_s * 1000 > deadline_ms:
            threading.Event().wait(deadline_ms / 1000)
            return ()
        threading.Event().wait(self._delay_s)
        block = _rendered_block()
        digest = hashlib.sha256(block.encode()).hexdigest()
        if self._reply == "failed":
            return (
                ModelReceiptEvent(topic=awaited_events[1], payload={"failure": "x"}),
            )
        if self._reply == "tampered":
            digest = "0" * 64
        return (
            ModelReceiptEvent(
                topic=awaited_events[0],
                payload={"block_text": block, "block_sha256": digest},
            ),
        )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A registry home, a directory outside it, an empty opt-in directory and overlay root."""
    paths = {
        name: tmp_path / name for name in ("registry", "elsewhere", "optin", "journal")
    }
    for path in paths.values():
        path.mkdir()
    monkeypatch.setenv("OMNI_HOME", str(paths["registry"]))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_SESSION_OPTIN_DIR", str(paths["optin"]))
    monkeypatch.delenv("ONEX_SESSION_OPTIN", raising=False)
    monkeypatch.setenv("ONEX_HOOK_EMIT_JOURNAL_DIR", str(paths["journal"]))
    for name in ("OMNIBASE_PATH", "ONEX_SETTINGS_STORE_KIND"):
        monkeypatch.delenv(name, raising=False)
    return paths


def _mark(world: dict[str, Path]) -> None:
    (world["optin"] / SESSION_ID).write_text("", encoding="utf-8")


class SettingsStore:
    """The injected settings store: the adapter's record, holding one deadline or none."""

    def __init__(self, deadline_ms: int | None = None, read_s: float = 0.0) -> None:
        self._deadline_ms = deadline_ms
        self._read_s = read_s

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "claude_code_hook_adapter"
        threading.Event().wait(self._read_s)
        if self._deadline_ms is None:
            return None
        return {"document": {"session_recovery": {"deadline_ms": self._deadline_ms}}}


def _run(
    world: dict[str, Path],
    client: RecoveryClient,
    *,
    source: str = "compact",
    deadline_ms: int | None = None,
    read_s: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--binding", ROW],
        client=client,
        stdin=io.StringIO(
            json.dumps(
                {
                    "session_id": SESSION_ID,
                    "hook_event_name": "SessionStart",
                    "source": source,
                    "cwd": str(world["elsewhere"]),
                }
            )
        ),
        stdout=out,
        stderr=err,
        settings_store=cast("Any", SettingsStore(deadline_ms, read_s)),
        clock=clock,
    )
    assert code == 0, err.getvalue()
    return out.getvalue()


def _context(output: str) -> str:
    specific = json.loads(output)["hookSpecificOutput"]
    assert specific["hookEventName"] == "SessionStart"
    return str(specific["additionalContext"])


def test_recovery_route_injects_outside_registry_home(world: dict[str, Path]) -> None:
    _mark(world)
    context = _context(_run(world, RecoveryClient()))
    assert context.startswith("[recovery] source=compact")
    for stamp in IN_FORCE_HOLD_AND_RULING:
        assert stamp in context


def test_recovery_route_silent_without_marker(world: dict[str, Path]) -> None:
    client = RecoveryClient()
    assert _run(world, client) == ""
    assert client.calls == []


@pytest.mark.parametrize("source", ["startup", "resume", "clear"])
def test_recovery_route_ignores_other_sources(
    world: dict[str, Path], source: str
) -> None:
    _mark(world)
    client = RecoveryClient()
    assert _run(world, client, source=source) == ""
    assert client.calls == []


@pytest.mark.parametrize(
    ("client", "reason"),
    [
        (RecoveryClient(delay_s=0.2), "timeout"),
        (RecoveryClient(raises=OSError), "never_started"),
        (RecoveryClient(raises=BrokerRefusedError), "never_started"),
        (RecoveryClient(reply="failed"), "orchestrator_failed"),
        (RecoveryClient(reply="tampered"), "hash_mismatch"),
    ],
)
def test_recovery_route_failure_names_manual_process(
    world: dict[str, Path], client: RecoveryClient, reason: str
) -> None:
    _mark(world)
    # Only the slow client is meant to miss the deadline.
    deadline_ms = 50 if reason == "timeout" else 5000
    context = _context(_run(world, client, deadline_ms=deadline_ms))
    assert context.startswith(f"[recovery] unavailable ({reason})")
    assert "manual recovery process" in context
    assert "HOLD" not in context


@pytest.mark.parametrize(("deadline_ms", "injected"), [(50, False), (5000, True)])
def test_overlay_changes_deadline(
    world: dict[str, Path], deadline_ms: int, injected: bool
) -> None:
    _mark(world)
    client = RecoveryClient(delay_s=0.2)
    # The process deadline counts the startup work before the wait. A frozen process
    # clock keeps that runner-dependent time out, so the client gets the overlay's
    # value exactly; the slow settings read holds the test to that.
    context = _context(
        _run(world, client, deadline_ms=deadline_ms, read_s=0.9, clock=lambda: 0.0)
    )
    assert [call["deadline_ms"] for call in client.calls] == [deadline_ms]
    assert context.startswith(
        "[recovery] source=compact" if injected else "[recovery] unavailable (timeout)"
    )


def test_row_deadline_not_below_orchestrator_deadline() -> None:
    row = next(b for b in load_client_section().bindings if b.name == ROW)
    orchestrator = yaml.safe_load(ORCHESTRATOR_CONTRACT.read_text(encoding="utf-8"))
    assert row.deadline_ms >= orchestrator["deadline_ms"]


def test_row_renders_as_additive_command_hook() -> None:
    row = next(b for b in load_client_section().bindings if b.name == ROW)
    out = HandlerClaudeCodeBindingRender().handle(
        ModelBindingRenderRequest(bindings=(row,), max_mode=EnumClientMaxMode.OBSERVE)
    )
    assert [(r.event, r.matcher, r.command) for r in out.registrations] == [
        ("SessionStart", "compact", f"onex-claude-code-hook --binding {ROW}")
    ]


@pytest.mark.parametrize("flag", [None, "0", "1"])
@pytest.mark.parametrize("marked", [False, True])
def test_opt_in_matches_the_operator_hook(
    tmp_path: Path, flag: str | None, marked: bool
) -> None:
    """The route and the operator hook answer "did this session opt in" the same way."""
    if marked:
        (tmp_path / SESSION_ID).write_text("", encoding="utf-8")
    environ = {"ONEX_SESSION_OPTIN_DIR": str(tmp_path)}
    if flag is not None:
        environ["ONEX_SESSION_OPTIN"] = flag
    for session_id in (SESSION_ID, "other", "../bad"):
        assert session_opt_in.session_opted_in(
            session_id, environ
        ) == operator_hook.session_opted_in(session_id, environ)
