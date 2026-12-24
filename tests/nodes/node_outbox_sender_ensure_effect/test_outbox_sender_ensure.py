# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_outbox_sender_ensure_effect (OMN-27481 AC3, AC4): one sender with no supervisor job, and an age row."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_ledger_row_grammar_compute.handlers.handler_ledger_row_grammar import (
    HandlerLedgerRowGrammar,
)
from omnimarket.nodes.node_ledger_row_grammar_compute.models.model_ledger_row_grammar import (
    ModelLedgerRowGrammarRequest,
)
from omnimarket.nodes.node_outbox_sender_ensure_effect.handlers.handler_outbox_sender_ensure import (
    HandlerOutboxSenderEnsure,
)
from omnimarket.nodes.node_outbox_sender_ensure_effect.models.model_outbox_sender_ensure import (
    ModelOutboxReport,
    ModelOutboxSenderEnsureCommand,
    ModelOutboxSenderEnsureResult,
)
from omnimarket.nodes.node_outbox_sender_ensure_effect.runtime_outbox_sender_ensure import (
    load_config,
)

pytestmark = pytest.mark.unit

# A stand-in for the capture sender, at the path the contract declares under the plugin root. Like the real
# drainer it takes the singleton lock and exits 0 when the lock is held; it records its argv and its session.
_FAKE_SENDER = """
import fcntl, json, os, sys, time
args = sys.argv[1:]
lock = args[args.index("--lock-path") + 1]
fd = os.open(lock, os.O_CREAT | os.O_RDWR)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    sys.exit(0)
with open(lock + ".starts", "a") as out:
    out.write(json.dumps({"argv": args, "pid": os.getpid(), "sid": os.getsid(0)}) + "\\n")
time.sleep(60)
"""


def _env(tmp_path: Path) -> dict[str, str]:
    lib = tmp_path / "plugin" / "hooks" / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "hook_emit_drainer.py").write_text(_FAKE_SENDER, encoding="utf-8")
    return {
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "CLAUDE_PLUGIN_ROOT": str(tmp_path / "plugin"),
        "ONEX_EMIT_EFFECT_SPOOL_DIR": str(tmp_path / "emit_spool"),
        "PATH": os.environ.get("PATH", ""),
    }


def _record(directory: Path, at: datetime) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{int(at.timestamp() * 1e9):020d}_{uuid.uuid4()}.json"
    path.write_text("{}", encoding="utf-8")
    return path


class _Ledger:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.rows: list[tuple[str, uuid.UUID]] = []

    def __call__(self, row: str, request_id: uuid.UUID) -> tuple[bool, str]:
        self.rows.append((row, request_id))
        return self.ok, "" if self.ok else "refused"


class _Store:
    def __init__(self, value: str | None = None, fails: bool = False) -> None:
        self.value, self.fails = value, fails
        self.asked: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.asked.append((folder, name))
        if self.fails:
            raise ConnectionError("store down")
        return None if self.value is None else SecretStr(self.value)


class _Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now


def _handler(
    env: dict[str, str],
    ledger: _Ledger,
    clock: _Clock | None = None,
    settings: _Store | None = None,
) -> HandlerOutboxSenderEnsure:
    return HandlerOutboxSenderEnsure(
        config=load_config(),
        environ=env,
        appender=ledger,
        clock=clock or _Clock(),
        settings=settings or _Store(),
    )


def _outbox(result: ModelOutboxSenderEnsureResult, name: str) -> ModelOutboxReport:
    return next(o for o in result.outboxes if o.name == name)


def _starts(env: dict[str, str], count: int) -> list[dict[str, object]]:
    path = Path(env["ONEX_STATE_DIR"]) / "hook_emit_drainer.lock.starts"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if path.exists() and len(path.read_text().splitlines()) >= count:
            break
        time.sleep(0.05)
    return [json.loads(line) for line in path.read_text().splitlines()]


def _stop(pid: int) -> None:
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)


def test_starts_one_sender_that_keeps_the_backlog(tmp_path: Path) -> None:
    env = _env(tmp_path)
    journal = Path(env["ONEX_STATE_DIR"]) / "hook_emit_journal"
    records = [_record(journal, datetime.now(UTC)) for _ in range(3)]
    handler = _handler(env, _Ledger())

    first = handler.handle(ModelOutboxSenderEnsureCommand())
    starts = _starts(env, 1)
    try:
        second = handler.handle(ModelOutboxSenderEnsureCommand())
        time.sleep(0.5)
        assert _outbox(first, "hook_journal").sender == "started"
        assert _outbox(second, "hook_journal").sender == "running"
        assert len(_starts(env, 1)) == 1
        argv = starts[0]["argv"]
        assert isinstance(argv, list)
        assert "--preserve-backlog" in argv
        assert argv[argv.index("--journal-dir") + 1] == str(journal)
        assert starts[0]["sid"] == starts[0]["pid"] != os.getsid(0)
        assert all(record.exists() for record in records)
    finally:
        _stop(int(str(starts[0]["pid"])))

    # The drainer exits when its sources change, so the next call starts it again.
    third = handler.handle(ModelOutboxSenderEnsureCommand())
    again = _starts(env, 2)
    _stop(int(str(again[1]["pid"])))
    assert _outbox(third, "hook_journal").sender == "started"


def test_no_sender_is_started_for_an_empty_outbox_or_a_held_lock(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)
    handler = _handler(env, _Ledger())
    empty = handler.handle(ModelOutboxSenderEnsureCommand())
    assert _outbox(empty, "hook_journal").sender == "not_needed"

    state = Path(env["ONEX_STATE_DIR"])
    _record(state / "hook_emit_journal", datetime.now(UTC))
    fd = os.open(state / "hook_emit_drainer.lock", os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held = handler.handle(ModelOutboxSenderEnsureCommand())
    finally:
        os.close(fd)
    assert _outbox(held, "hook_journal").sender == "running"
    assert not (state / "hook_emit_drainer.lock.starts").exists()


def test_oldest_row_over_one_hour_writes_one_ledger_row(tmp_path: Path) -> None:
    env = _env(tmp_path)
    state = Path(env["ONEX_STATE_DIR"])
    clock = _Clock()
    old = clock.now - timedelta(hours=2)
    _record(state / "hook_emit_journal", old)
    _record(state / "hook_emit_journal", clock.now)
    _record(state / "hook_cloud_spool", old)
    _record(Path(env["ONEX_EMIT_EFFECT_SPOOL_DIR"]), clock.now)  # young: no row
    ledger = _Ledger()
    handler = _handler(env, ledger, clock)
    fd = os.open(state / "hook_emit_drainer.lock", os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # a sender is running; the age still counts
        handler.handle(ModelOutboxSenderEnsureCommand())
        handler.handle(ModelOutboxSenderEnsureCommand())
        assert len(ledger.rows) == 2
        journal_rows = [r for r, _ in ledger.rows if "outbox=hook_journal" in r]
        assert len(journal_rows) == 1
        assert " | STATUS | lane=outbox-sender-ensure | " in journal_rows[0]
        assert " | rows=2 | " in journal_rows[0]
        assert " | oldest_age_s=7200 | " in journal_rows[0]
        assert any("outbox=hook_cloud_spool" in r for r, _ in ledger.rows)
        for row, _ in ledger.rows:
            judged = HandlerLedgerRowGrammar().handle(
                ModelLedgerRowGrammarRequest(operation="row_refusals", line=row)
            )
            assert judged.admitted, judged.refusals

        clock.now += timedelta(minutes=59)
        handler.handle(ModelOutboxSenderEnsureCommand())
        assert len([r for r, _ in ledger.rows if "outbox=hook_journal" in r]) == 1
        clock.now += timedelta(minutes=2)
        handler.handle(ModelOutboxSenderEnsureCommand())
        assert len([r for r, _ in ledger.rows if "outbox=hook_journal" in r]) == 2
    finally:
        os.close(fd)


def test_a_failed_append_is_retried_with_the_same_request_id(tmp_path: Path) -> None:
    env = _env(tmp_path)
    clock = _Clock()
    _record(Path(env["ONEX_EMIT_EFFECT_SPOOL_DIR"]), clock.now - timedelta(hours=2))
    ledger = _Ledger(ok=False)
    handler = _handler(env, ledger, clock)

    first = handler.handle(ModelOutboxSenderEnsureCommand())
    handler.handle(ModelOutboxSenderEnsureCommand())
    assert len(ledger.rows) == 1
    assert _outbox(first, "event_emit_spool").alarm == "failed"

    ledger.ok = True
    clock.now += timedelta(minutes=6)
    handler.handle(ModelOutboxSenderEnsureCommand())
    assert len(ledger.rows) == 2
    assert ledger.rows[0][1] == ledger.rows[1][1]


def test_the_store_overrides_an_outbox(tmp_path: Path) -> None:
    env = _env(tmp_path)
    clock = _Clock()
    _record(Path(env["ONEX_EMIT_EFFECT_SPOOL_DIR"]), clock.now - timedelta(minutes=10))
    ledger = _Ledger()
    store = _Store('{"outboxes": {"event_emit_spool": {"age_limit_seconds": 60}}}')
    _handler(env, ledger, clock, store).handle(ModelOutboxSenderEnsureCommand())
    assert len(ledger.rows) == 1
    assert store.asked == [("/outbox-sender-ensure", "overrides")]


@pytest.mark.parametrize("store", [_Store(fails=True), _Store("not json")])
def test_an_unreadable_store_never_stops_the_sender(
    tmp_path: Path, store: _Store
) -> None:
    env = _env(tmp_path)
    _record(Path(env["ONEX_STATE_DIR"]) / "hook_emit_journal", datetime.now(UTC))
    result = _handler(env, _Ledger(), settings=store).handle(
        ModelOutboxSenderEnsureCommand()
    )
    _stop(int(str(_starts(env, 1)[0]["pid"])))
    assert _outbox(result, "hook_journal").sender == "started"
    assert result.warnings
    assert "store down" not in result.warnings[0]


def test_the_command_line_entry_point_runs_on_an_empty_host(tmp_path: Path) -> None:
    env = {**_env(tmp_path), "HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-m", "omnimarket.nodes.node_outbox_sender_ensure_effect"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["outboxes"][0]["name"] == "hook_journal"


def test_the_contract_names_its_completed_event_as_terminal() -> None:
    node = "node_outbox_sender_ensure_effect"
    topics = load_packaged_contract_section(node, "topics")
    consumed = load_packaged_contract_section(node, "externally_consumed_topics")
    completed = "onex.evt.omnimarket.outbox-sender-ensure-completed.v1"
    assert isinstance(topics, dict)
    assert isinstance(consumed, list)
    assert topics["outbox_sender_ensure_completed"] == completed
    assert completed in consumed
