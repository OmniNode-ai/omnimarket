# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A login marked from its weekly share stays marked until the reset that mark names (OMN-23895).

The lane runner marks a login before it is exhausted, so the login still answers and an ``ok`` re-test says
nothing about the mark. Controls: a mark that names no reset is still re-tested, and the hold ends at its reset.
The pool, the tick and the account-limit handler are the real ones; every token is fake.
"""

from __future__ import annotations

import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_claude_pool_limit_recheck import (
    ModelLimitRecheckCommand,
)
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as cli,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    fingerprint,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelRotationMark,
)
from omnimarket.nodes.node_lane_placement_recovery_effect.handlers.handler_claude_account_limit import (
    HandlerClaudeAccountLimit,
)

from .test_limit_recheck import NOW, FakeProbe, Rig, answer, fake_token, overlay

pytestmark = pytest.mark.unit

WEEKLY_RESET = "2026-11-15T04:00:00Z"
SECONDS_TO_RESET = 3 * 86400 + 5 * 3600
# the overlay's marks-source host, and a declared host that holds no marks
SOURCE = overlay().marks_source.host
OTHER = overlay().hosts[1].name


def weekly_mark(rig: Rig, label: str = "onexbot") -> None:
    assert (
        cli.main(
            [
                "mark-limited",
                "--label",
                label,
                "--seconds",
                str(SECONDS_TO_RESET),
                "--hold",
            ],
            rig.pool,
        )
        == 0
    )


def test_weekly_share_mark_is_not_lifted_by_an_ok_retest(tmp_path: Path) -> None:
    probe = FakeProbe({"onexbot": answer("ok")})
    rig = Rig(tmp_path, SOURCE, probe)
    weekly_mark(rig)
    result = rig.tick()
    assert probe.asked == []
    assert result.limits_cleared == ()
    assert rig.entry("onexbot").limited
    assert rig.entry("onexbot").until == WEEKLY_RESET
    assert rig.entry("onexbot").held_until == WEEKLY_RESET


def test_weekly_share_control_a_mark_naming_no_reset_is_still_retested(
    tmp_path: Path,
) -> None:
    probe = FakeProbe({"onexbot": answer("ok")})
    rig = Rig(tmp_path, SOURCE, probe)
    rig.limit("onexbot", WEEKLY_RESET)
    assert rig.tick().limits_cleared == ("onexbot",)
    assert probe.asked == ["onexbot"]


def test_weekly_share_hold_ends_at_its_reset(tmp_path: Path) -> None:
    rig = Rig(tmp_path, SOURCE, FakeProbe({}))
    weekly_mark(rig)
    rig.now = NOW + timedelta(seconds=SECONDS_TO_RESET + 1)
    entry = rig.entry("onexbot")
    assert not entry.limited
    assert entry.held_until is None


@pytest.mark.parametrize("exact", [True, False])
def test_weekly_share_a_later_earlier_notice_does_not_shorten_the_mark(
    tmp_path: Path, exact: bool
) -> None:
    probe = FakeProbe({"onexbot": answer("ok")})
    rig = Rig(tmp_path, SOURCE, probe)
    weekly_mark(rig)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="mark_limited", label="onexbot", seconds=3600, exact=exact
        )
    )
    rig.tick()
    assert rig.entry("onexbot").until == WEEKLY_RESET
    assert probe.asked == []


def test_weekly_share_a_probe_decided_before_the_mark_does_not_lift_it(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, SOURCE, FakeProbe({}))
    weekly_mark(rig)
    done = rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="apply_limit_rechecks",
            limit_commands=(
                ModelLimitRecheckCommand(
                    label="onexbot",
                    fingerprint=fingerprint(fake_token("onexbot")),
                    expected_until=NOW + timedelta(seconds=SECONDS_TO_RESET),
                    action="clear",
                    probed_at=NOW,
                ),
            ),
        )
    )
    assert done.limits_cleared == ()
    assert rig.entry("onexbot").limited


def test_weekly_share_hold_survives_the_mark_sync(tmp_path: Path) -> None:
    rig = Rig(tmp_path, OTHER, None)
    weekly_mark(rig)
    rig.now = NOW + timedelta(seconds=60)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="sync_marks",
            marks=(ModelRotationMark(label="onexbot"),),
            marks_at=rig.now,
        )
    )
    assert rig.entry("onexbot").until == WEEKLY_RESET


def test_weekly_share_hold_is_copied_from_the_source(tmp_path: Path) -> None:
    rig = Rig(tmp_path, OTHER, None)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="sync_marks",
            marks=(
                ModelRotationMark(
                    label="onexbot", until=WEEKLY_RESET, held_until=WEEKLY_RESET
                ),
            ),
            marks_at=NOW,
        )
    )
    assert rig.entry("onexbot").held_until == WEEKLY_RESET


@dataclass(frozen=True)
class _Host:
    name: str


def _account_limit_runtime(
    tmp: Path, scripts: list[str], *, refuses_hold: bool = False
) -> dict[str, Any]:
    @contextmanager
    def lock(_: Path, host: str) -> Any:
        state = tmp / host
        state.mkdir(exist_ok=True)
        yield state

    def capture(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        scripts.append(argv[-1])
        rc = 2 if refuses_hold and "--hold" in argv[-1] else 0
        return subprocess.CompletedProcess(argv, rc, stdout="", stderr="")

    return {
        "_reset_in_s": lambda *_: None,
        "limit_backoff_s": lambda text: 3600.0 if "limit reached" in text else None,
        "load_pool": lambda: [_Host(OTHER)],
        "_limit_lock": lock,
        "_limit_json": lambda _: {},
        "_write_limit_json": lambda *_: None,
        "_marker_time": lambda _: None,
        "_utc_stamp": lambda when: when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mark_limited": lambda *_, **__: None,
        "exec_argv": lambda *args: [args[-1]],
        "limit_reprobe_script": lambda: "probe",
        "limit_probe_answered": lambda *_: False,
        "auth_failure": lambda _: False,
        "CLAUDE_POOL_SH": "CPY=python",
        "CLAUDE_POOL_MODULE": "pool",
        "PROBE_TIMEOUT_S": 1,
        "LIMIT_REPROBE_TIMEOUT_S": 1,
        "LIMITED_PREFIX": ".limited-",
        "RESET_MARGIN_S": 0,
        "_capture": capture,
    }


@pytest.mark.parametrize(
    ("notice", "lease_id", "held"),
    [("", None, True), ("limit reached", None, False), ("", 7, False)],
)
def test_weekly_share_only_a_mark_with_no_notice_and_no_lease_is_held(
    tmp_path: Path, notice: str, lease_id: int | None, held: bool
) -> None:
    scripts: list[str] = []
    HandlerClaudeAccountLimit(
        _account_limit_runtime(tmp_path, scripts)
    ).mark_claude_limited(
        tmp_path,
        OTHER,
        f"claude-pool host={OTHER} tokens=3 label=onexbot\n{notice}",
        SECONDS_TO_RESET,
        now=NOW,
        lease_id=lease_id,
        decisions={},
    )
    marks = [s for s in scripts if "mark-limited" in s]
    assert marks
    assert all(("--hold" in s) is held for s in marks)


def test_weekly_share_a_pool_that_does_not_know_hold_still_gets_the_mark(
    tmp_path: Path,
) -> None:
    scripts: list[str] = []
    HandlerClaudeAccountLimit(
        _account_limit_runtime(tmp_path, scripts, refuses_hold=True)
    ).mark_claude_limited(
        tmp_path,
        OTHER,
        f"claude-pool host={OTHER} tokens=3 label=onexbot",
        SECONDS_TO_RESET,
        now=NOW,
        decisions={},
    )
    marks = [s for s in scripts if "mark-limited" in s]
    assert ["--hold" in s for s in marks][:2] == [True, False]
