# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A retired pool label is never drawn and never probed, and only the retire verb takes it back (OMN-23895 AC6).

A login the operator has canceled stays revoked, and the revoke recheck probes every revoked label
on its interval forever. The ``retire`` verb marks such a label out of use: the draw skips it, the
tick swaps off it and probes it for nothing, the mark sync keeps and carries it, and the same verb
with ``retired=False`` removes it. Every token is fake.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.models.model_claude_pool_limit_recheck import ModelLimitProbeAnswer
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_rotation_ports import (
    FileTokenFile,
    MirrorMarksSource,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    ClaudeTokenPoolRefusedError,
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_rotation_tick import (
    HandlerClaudeTokenAssign,
    HandlerClaudeTokenRotation,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelClaudeTokenAssignRequest,
    ModelClaudeTokenRotationRequest,
    ModelRotationMark,
    ModelRotationMarksRead,
    ModelRotationOverlay,
)
from omnimarket.nodes.node_claude_token_pool_effect.runtime_claude_token_pool import (
    main,
)
from tests.nodes.node_claude_token_pool_effect.test_claude_token_exclusive_login import (
    FIRST,
    LATER,
    SHARED,
    FakeBoard,
    on,
    rig_for,
)
from tests.nodes.node_claude_token_pool_effect.test_claude_token_spread import (
    setup_spreadable,
    spread_rig,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 11, 23, 0, tzinfo=UTC)
LABEL = "acct-a"
OTHER = "acct-b"
HOST = "worker-host"
SOURCE = "source-host"


def fake_token(label: str) -> str:
    return "sk-ant-" + "oat01-" + (label.replace("-", "x") * 40)[:96]


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


class Source:
    def __init__(self, clock: Clock, *marks: ModelRotationMark) -> None:
        self.clock = clock
        self.marks = marks

    def read(self) -> ModelRotationMarksRead:
        return ModelRotationMarksRead(state="read", at=self.clock.at, marks=self.marks)


class Probe:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.asked: list[str] = []

    def probe(self, label: str) -> ModelLimitProbeAnswer:
        self.asked.append(label)
        return ModelLimitProbeAnswer(verdict="ok", probed_at=self.clock.at)


def make_pool(tmp: Path, clock: Clock, host: str = SOURCE) -> HandlerClaudeTokenPool:
    pool = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp / "store" / "e.sqlite"),
        status_path=tmp / "cache" / "claude-token-pool.json",
        host=host,
        now=clock,
    )
    for label in (LABEL, OTHER):
        body = {"operation": "add", "label": label}
        body["setup_" + "token_output"] = SecretStr(fake_token(label))
        pool.handle(ModelClaudeTokenPoolRequest.model_validate(body))
    return pool


def op(
    pool: HandlerClaudeTokenPool, operation: str, **fields: Any
) -> ModelClaudeTokenPoolResult:
    return pool.handle(ModelClaudeTokenPoolRequest(operation=operation, **fields))


def entry(pool: HandlerClaudeTokenPool) -> Any:
    return next(t for t in op(pool, "status").tokens if t.label == LABEL)


def overlay() -> ModelRotationOverlay:
    return ModelRotationOverlay.model_validate(
        {
            "hosts": [
                {
                    "name": name,
                    "scheduler": "systemd-user",
                    "venv": "omnimarket/.venv",
                    "token_file": ".config/omni/claude-oauth-token",
                }
                for name in (SOURCE, HOST)
            ],
            "marks_source": {
                "host": SOURCE,
                "ssh_target": None,
                "mirror_path": ".cache/omni/claude-token-pool.json",
                "max_age_seconds": 600,
            },
            "events_file": "token-rotations.jsonl",
            "unit_environment": {},
            "schedule": {"interval_seconds": 300},
            "limit_recheck": {
                "policy": {"interval_seconds": 3600},
                "probe": {
                    "model": "sonnet",
                    "prompt": "Reply with the single word ok",
                    "timeout_seconds": 90,
                    "limited_patterns": ["hit your weekly limit"],
                    "reset_pattern": r"resets (?P<month>[A-Za-z]{3}) (?P<day>\d{1,2}), (?P<hour>\d{1,2})(?P<ampm>am|pm)",
                    "reset_margin_seconds": 7,
                },
            },
            "revoke_recheck": {"policy": {"interval_seconds": 1800}},
        }
    )


def tick(
    tmp: Path, pool: HandlerClaudeTokenPool, clock: Clock, probe: Probe, host: str
) -> Any:
    return HandlerClaudeTokenRotation(
        login_board=None,
        pool=pool,
        token_file=FileTokenFile(tmp / "home" / "login"),
        marks_source=Source(clock),
        overlay=overlay(),
        host=host,
        events_path=tmp / "state" / "events.jsonl",
        now=clock,
        limit_probe=probe,
    ).handle(ModelClaudeTokenRotationRequest(host=host))


@pytest.mark.parametrize("mark", ["mark_revoked", "mark_limited"])
def test_a_retired_label_is_never_probed_by_the_tick(tmp_path: Path, mark: str) -> None:
    clock = Clock()
    pool = make_pool(tmp_path, clock)
    op(pool, mark, label=LABEL, **({"seconds": 864000} if "limited" in mark else {}))
    op(pool, "retire", label=LABEL)
    probe = Probe(clock)

    for _ in range(3):
        clock.at += timedelta(hours=2)
        tick(tmp_path, pool, clock, probe, SOURCE)

    assert probe.asked == []
    assert entry(pool).retired


def test_a_retired_label_is_never_drawn_and_the_tick_swaps_off_it(
    tmp_path: Path,
) -> None:
    clock = Clock()
    pool = make_pool(tmp_path, clock)
    login = FileTokenFile(tmp_path / "home" / "login")
    login.write(SecretStr(fake_token(LABEL)))
    op(pool, "pin", label=LABEL)

    result = op(pool, "retire", label=LABEL)

    assert result.retired == (LABEL,)
    assert result.pinned is None
    assert f"retired={LABEL}" in result.status_line
    assert op(pool, "resolve").chosen == OTHER
    ticked = tick(tmp_path, pool, clock, Probe(clock), SOURCE)
    assert (ticked.in_use_state, ticked.outcome, ticked.to_label) == (
        "retired",
        "swapped",
        OTHER,
    )
    with pytest.raises(ClaudeTokenPoolRefusedError, match="retired"):
        op(pool, "pin", label=LABEL)
    assigned = HandlerClaudeTokenAssign(
        pool=pool,
        token_file=login,
        host=SOURCE,
        events_path=tmp_path / "state" / "events.jsonl",
        now=clock,
    ).handle(ModelClaudeTokenAssignRequest(host=SOURCE, label=LABEL))
    assert (assigned.outcome, assigned.refusal) == ("refused", "retired")


def test_the_retired_mark_survives_the_sync_and_the_same_verb_takes_it_off(
    tmp_path: Path,
) -> None:
    clock = Clock()
    pool = make_pool(tmp_path, clock, HOST)
    op(pool, "retire", label=LABEL)

    for _ in range(3):
        clock.at += timedelta(minutes=5)
        op(
            pool,
            "sync_marks",
            marks=(ModelRotationMark(label=LABEL),),
            marks_at=clock.at,
        )
    assert entry(pool).retired

    taken_off = op(pool, "retire", label=LABEL, retired=False)

    assert taken_off.retired == ()
    assert not entry(pool).retired
    assert op(pool, "resolve").chosen == LABEL


def test_a_retired_mark_travels_from_the_marks_source_and_its_removal_follows(
    tmp_path: Path,
) -> None:
    clock = Clock()
    source = make_pool(tmp_path / "source", clock)
    worker = make_pool(tmp_path / "worker", clock, HOST)
    mirror = MirrorMarksSource(
        home=tmp_path / "source",
        mirror_path="cache/claude-token-pool.json",
        ssh_target=None,
    )

    for wanted in (True, False):
        op(source, "retire", label=LABEL, retired=wanted)
        clock.at += timedelta(minutes=5)
        read = mirror.read()
        synced = op(worker, "sync_marks", marks=read.marks, marks_at=read.at)

        assert synced.synced == (LABEL,)
        assert entry(worker).retired is wanted


def test_the_retire_verb_records_who_retired_and_unretired_the_label(
    tmp_path: Path,
) -> None:
    pool = make_pool(tmp_path, Clock())

    on = op(pool, "retire", label=LABEL, actor="lane-x")
    off = op(pool, "retire", label=LABEL, retired=False, actor="lane-x")

    assert [(e.who, e.change) for e in (*on.mark_events, *off.mark_events)] == [
        ("lane-x", "retired"),
        ("lane-x", "retire_cleared"),
    ]


def test_the_command_line_retired_verb_sets_and_removes_the_mark(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = make_pool(tmp_path, Clock())

    assert main(["retire", "--label", LABEL], handler=pool) == 0
    assert f"retired={LABEL}" in capsys.readouterr().out
    assert main(["retire", "--label", LABEL, "--off"], handler=pool) == 0
    assert "retired=" not in capsys.readouterr().out


@pytest.mark.parametrize("move", ["swap", "spread", "shared"])
def test_the_tick_never_moves_a_login_onto_a_retired_label(
    tmp_path: Path, move: str
) -> None:
    """Each of the tick's three moves has only retired labels to move to, so the login stays."""
    if move == "shared":
        rig = rig_for(tmp_path, LATER, FakeBoard(on(FIRST, SHARED)))
        rig.login(SHARED)
    elif move == "spread":
        rig = spread_rig(tmp_path)
        setup_spreadable(rig)
    else:
        rig = spread_rig(tmp_path, enabled=False)
        rig.login(SHARED)
        rig.revoke(SHARED)
    for label in ("acct-b", "caia", "onexbot"):
        rig.pool.handle(ModelClaudeTokenPoolRequest(operation="retire", label=label))

    result = rig.tick()

    assert result.outcome == ("no_usable" if move == "swap" else "kept")
    assert result.to_label is None
    assert rig.in_use() == SHARED
