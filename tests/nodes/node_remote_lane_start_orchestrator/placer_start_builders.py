# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builders for the checks of a start that belongs to an assignment (OMN-28588).

Expected values are computed here by hand, never by the code under test.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from omnibase_spi.contracts.services import (
    ModelLanePrepareWorktreeRequest,
    ModelLanePrepareWorktreeResult,
)

from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
    ModelScriptedTransportScript,
    ScriptedLaneHostTransport,
    ScriptedLoginDraw,
)
from omnimarket.nodes.node_remote_lane_start_effect.handlers.handler_remote_lane_start_effect import (
    HandlerRemoteLaneStartEffect,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.adapter_host_pool import (
    InMemoryLaneHostPool,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
    HandlerRemoteLaneStart,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.core import (
    InMemoryReceiptSink,
    RemoteLaneStartOrchestrator,
    claim_request_id,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    T0,
    FixtureLedgerExecutor,
    ledger_effect,
    settings,
    snapshot,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    LocalLedgerFile,
)
from tests.helpers.file_rows_reader import FileRowsReader

LANE = "floor-alpha-a1"
TICKET = "OMN-22848"
HOST = "host-a"
OWNER = "example-org"
REPO = "omnimarket"
SHA = "a" * 40
LEASE_END = T0 + timedelta(minutes=10)
MICRO = timedelta(microseconds=1)
BRIEF = (
    "Do one thing.\n"
    f"2026-11-07T08:00:00Z | CLAIM | lane={LANE} | ticket={TICKET} | arm=rsd | text\n"
    "proves: AC2\n"
)
REFUSED_WORDS = "REMOTE-LANE-ASSIGNMENT-REFUSED"
CONFLICT_WORDS = "claimed by another assignment or not readable"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def facts(brief: str = BRIEF, **changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "repository": f"{OWNER}/{REPO}",
        "commit": SHA,
        "brief_digest": sha256(brief),
        "ticket": TICKET,
        "arm": "rsd",
        "criteria": ["AC2"],
        "host": HOST,
    }
    return values | changes


def run_identity(brief: str = BRIEF, **changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "line_key": "line-1",
        "grant_id": "grant-1",
        "send_number": 1,
        "attempt": 1,
        "revision": 1,
        "lease_number": 1,
        "text_digest": "b" * 64,
        "assignment_digest": "c" * 64,
        "facts": facts(brief),
    }
    return values | changes


def identity_digest(run: dict[str, Any]) -> str:
    """The one assignment= cell: SHA-256 of the canonical JSON of the whole run identity."""
    whole = dict(run)
    if whole.get("facts") is not None:
        names = (
            "repository",
            "commit",
            "brief_digest",
            "ticket",
            "arm",
            "criteria",
            "host",
        )
        whole["facts"] = {name: whole["facts"].get(name) for name in names}
    return sha256(
        json.dumps(whole, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    )


def run_id(run: dict[str, Any], lane: str = LANE) -> str:
    return f"asn-{lane}-{identity_digest(run)}"


def assignment(
    run: dict[str, Any], lease_ends_at: datetime | None = LEASE_END
) -> dict[str, Any]:
    value: dict[str, Any] = {"run": run}
    if lease_ends_at is not None:
        value["lease_ends_at"] = lease_ends_at.isoformat()
    return value


def request_values(
    *,
    run: dict[str, Any] | None = None,
    lease_ends_at: datetime | None = LEASE_END,
    brief: str = BRIEF,
    **changes: Any,
) -> dict[str, Any]:
    run = run_identity(brief) if run is None else run
    values: dict[str, Any] = {
        "lane": LANE,
        "ticket": TICKET,
        "engine": "claude",
        "placement": "lab",
        "model": "sonnet",
        "ledger_path": "/fixture/ledger.md",
        "brief": brief,
        "run_id": run_id(run),
        "attempt": 1,
        "repo": REPO,
        "owner": OWNER,
        "sha": SHA,
        "assignment": assignment(run, lease_ends_at),
    }
    return values | changes


def request(**kwargs: Any) -> ModelRemoteLaneStartRequest:
    return ModelRemoteLaneStartRequest.model_validate(request_values(**kwargs))


def unassigned(**changes: Any) -> ModelRemoteLaneStartRequest:
    values = request_values()
    del values["assignment"]
    values["run_id"] = "rlane-floor-alpha-a1-000001"
    return ModelRemoteLaneStartRequest.model_validate(values | changes)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Transport(ScriptedLaneHostTransport):
    """The scripted host; its preparation answers the run's own folder unless a test says otherwise."""

    def __init__(self, script: ModelScriptedTransportScript, calls: list[str]) -> None:
        super().__init__(script, calls)
        self.answer: Callable[[str, str], str] = lambda run, repo: f"/runs/{run}/{repo}"
        self.argvs: list[tuple[str, ...]] = []
        self.on_prepare: Callable[[], None] = lambda: None

    def prepare_worktree(
        self, request: ModelLanePrepareWorktreeRequest
    ) -> ModelLanePrepareWorktreeResult:
        self.on_prepare()
        made = super().prepare_worktree(request)
        return made.model_copy(
            update={"workdir": self.answer(request.run_id, request.repo)}
        )

    def start_engine_detached(self, request: Any) -> Any:
        self.argvs.append(tuple(request.engine_argv))
        return super().start_engine_detached(request)


class Executor(FixtureLedgerExecutor):
    """The fixture ledger writer with a hook before each append and kinds it refuses."""

    def __init__(self, path: Path, calls: list[str]) -> None:
        super().__init__(path, calls)
        self.path = path
        self.before: Callable[[str], None] = lambda _kind: None
        self.refuse_kinds: set[str] = set()

    def append(self, rows: str) -> Any:
        kind = rows.split(" | ")[1]
        self.before(kind)
        self._refuse = kind in self.refuse_kinds
        return super().append(rows)


class DuplicateLedger:
    """Answer DUPLICATE for one kind of row, having stored what a test put there."""

    def __init__(
        self, inner: Any, path: Path, kind: str, stored: Callable[[str], str]
    ) -> None:
        self.inner, self.path, self.kind, self.stored = inner, path, kind, stored

    def handle(self, request: Any, **kwargs: Any) -> Any:
        if request.rows.split(" | ")[1] != self.kind:
            return self.inner.handle(request, **kwargs)
        row = self.stored(request.rows.rstrip("\n"))
        if row:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(row + "\n")
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.DUPLICATE,
            exit_code=0,
            message="duplicate",
            ledger_lines=[],
            ledger_host="leader",
            duration_ms=0,
        )


class Start:
    """One orchestrator over scripted parts, reached through the node's handler."""

    def __init__(
        self,
        tmp: Path,
        *,
        cfg: dict[str, Any] | None = None,
        script: ModelScriptedTransportScript | None = None,
        clock: Clock | None = None,
        sink: Any = None,
        labels: tuple[str | None, ...] = ("pool-a", "pool-b", "pool-c"),
        wrap_ledger: Callable[[Any, Path], Any] = lambda inner, _path: inner,
        reader: Any = None,
        settings_object: Any = None,
    ) -> None:
        self.calls: list[str] = []
        self.clock = clock or Clock()
        self.ledger_path = tmp / "ledger.md"
        self.transport = Transport(script or ModelScriptedTransportScript(), self.calls)
        self.executor = Executor(self.ledger_path, self.calls)
        self.sink = sink if sink is not None else InMemoryReceiptSink()
        self.pool = InMemoryLaneHostPool(snapshot(name=HOST))
        self.on_pool: Callable[[], None] = lambda: None
        self.on_draw: Callable[[], None] = lambda: None
        self.printed: list[str] = []
        read_pool = self.pool.read_pool

        def pool_read(wanted: Any) -> Any:
            self.on_pool()
            return read_pool(wanted)

        self.pool.read_pool = pool_read  # read through the hook
        login = ScriptedLoginDraw(labels, self.calls)
        draw = login.draw_login

        def drawn(host: Any) -> Any:
            self.on_draw()
            return draw(host)

        login.draw_login = drawn
        self.login = login
        ledger = wrap_ledger(
            ledger_effect(self.ledger_path, self.calls, executor=self.executor),
            self.ledger_path,
        )
        read_back = reader or LocalLedgerFile(self.ledger_path)

        def make() -> RemoteLaneStartOrchestrator:
            """One orchestrator per start, as the real wiring builds them."""
            return RemoteLaneStartOrchestrator(
                settings=settings_object or settings(**(cfg or {})),
                host_pool=self.pool,
                ledger=ledger,
                ledger_reader=read_back,
                snapshot_rows_reader=FileRowsReader(self.ledger_path),
                host=HandlerRemoteLaneStartEffect(self.transport),
                login=self.login,
                receipts=self.sink,
                echo=self.printed.append,
                clock=self.clock,
            )

        self.handler = HandlerRemoteLaneStart(lambda _request: make())

    def __call__(
        self, wanted: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        return self.handler.handle(wanted)

    def rows(self, kind: str | None = None) -> list[str]:
        lines = self.ledger_path.read_text(encoding="utf-8").splitlines()
        rows = [line for line in lines if " | " in line]
        return [r for r in rows if kind is None or r.split(" | ")[1] == kind]

    def engines(self) -> int:
        return len([c for c in self.calls if c.startswith("host:start_engine")])

    def host_calls(self) -> list[str]:
        return [c for c in self.calls if c.startswith("host:")]

    def draws(self) -> int:
        return len([c for c in self.calls if c.startswith("host:draw_login")])

    def append_line(self, line: str) -> None:
        with self.ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def cell_values(row: str, key: str) -> list[str]:
    return [
        c.strip()[len(key) + 1 :]
        for c in row.split("|")
        if c.strip().startswith(f"{key}=")
    ]


def claim_line(
    digest_cells: list[str], *, attempt: int = 1, kind: str = "CLAIM"
) -> str:
    """A stored row under this start's request id, as another start would have left it."""
    cells = "".join(f" | assignment={digest}" for digest in digest_cells)
    return (
        f"2026-11-07T08:00:00Z | {kind} | lane={LANE} | ticket={TICKET}{cells}"
        f" | req={claim_request_id(LANE, attempt)} | other"
    )


def assert_refused(
    start: Start, result: ModelRemoteLaneStartResult, field: str
) -> None:
    assert getattr(result, "refused_field", None) == field, (
        result.outcome,
        result.lines,
    )
    assert result.outcome.value == "assignment-refused"
    assert result.exit_code != 0
    assert any(
        REFUSED_WORDS in line and f"field={field}" in line for line in result.lines
    )
    assert start.rows("CLAIM") == []
    assert start.engines() == 0
    assert getattr(start.sink, "written", []) == []
