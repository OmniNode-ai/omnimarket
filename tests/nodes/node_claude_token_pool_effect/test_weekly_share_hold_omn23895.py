# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A login marked from its weekly share stays marked until the reset that mark names (OMN-23895).

The lane runner marks a login before it is exhausted, so the login still answers and an ``ok`` re-test says
nothing about the mark. Controls: a mark that names no reset is still re-tested, and the hold ends at its reset.
The pool, the tick and the account-limit handler are the real ones; every token is fake.
"""

from __future__ import annotations

import json
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.models.model_claude_pool_limit_recheck import (
    ModelLimitRecheckCommand,
    ModelLimitRecheckPolicy,
    ModelLimitRecheckRequest,
)
from omnimarket.models.model_claude_pool_revoke_recheck import (
    ModelRevokeRecheckCommand,
)
from omnimarket.nodes.node_claude_pool_limit_recheck_compute.handlers.handler_limit_recheck import (
    HandlerLimitRecheck,
)
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as cli,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_pool_mark_events import (
    InMemoryPoolMarkEventSink,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.adapter_rotation_ports import (
    MirrorMarksSource,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    HandlerClaudeTokenPool,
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


def pool_json_entry(rig: Rig, label: str = "onexbot") -> dict[str, Any]:
    body = json.loads((rig.tmp / "store" / "claude_token_pool.json").read_text())
    return next(e for e in body["tokens"] if e["label"] == label)


def sync_from_mirror(source: Rig, reader: Rig) -> None:
    """What the tick of a host without the marks does: read the source's mirror, then sync it."""
    mirror = source.tmp / "cache" / "claude-token-pool.json"
    read = MirrorMarksSource(
        home=mirror.parent, mirror_path=mirror.name, ssh_target=None
    ).read()
    assert read.state == "read"
    reader.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="sync_marks", marks=read.marks, marks_at=read.at
        )
    )


def test_weekly_share_hold_reaches_a_host_that_reads_the_mirror(
    tmp_path: Path,
) -> None:
    source = Rig(tmp_path, SOURCE, FakeProbe({}))
    reader = Rig(tmp_path, OTHER, None)
    weekly_mark(source)
    sync_from_mirror(source, reader)
    assert reader.entry("onexbot").held_until == WEEKLY_RESET
    # the hold is what keeps a nearer notice seen on this host from shortening the mark
    reader.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="mark_limited", label="onexbot", seconds=3600, exact=True
        )
    )
    assert reader.entry("onexbot").until == WEEKLY_RESET


def test_weekly_share_mirror_row_without_the_newer_keys_is_still_read(
    tmp_path: Path,
) -> None:
    (tmp_path / "mirror.json").write_text(
        json.dumps(
            {
                "at": "2026-11-11T23:00:00Z",
                "tokens": [{"label": "onexbot", "until": WEEKLY_RESET}],
            }
        )
    )
    read = MirrorMarksSource(
        home=tmp_path, mirror_path="mirror.json", ssh_target=None
    ).read()
    assert read.state == "read"
    assert [(m.label, m.revoked, m.held_until) for m in read.marks] == [
        ("onexbot", False, None)
    ]


def test_weekly_share_a_login_added_again_does_not_keep_the_old_hold(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, OTHER, None)
    weekly_mark(rig)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="add",
            label="onexbot",
            setup_token_output=SecretStr(fake_token("renewed")),
            force=True,
        )
    )
    assert pool_json_entry(rig)["held_until"] is None
    rig.now = NOW + timedelta(seconds=60)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="sync_marks",
            marks=(ModelRotationMark(label="onexbot"),),
            marks_at=rig.now,
        )
    )
    entry = rig.entry("onexbot")
    assert not entry.limited
    assert entry.held_until is None


@pytest.mark.parametrize(
    ("answered_reset", "until"),
    [
        (NOW + timedelta(hours=1), WEEKLY_RESET),
        (NOW + timedelta(days=5), "2026-11-16T23:00:00Z"),
    ],
)
def test_weekly_share_a_revoke_recheck_answering_limited_does_not_shorten_the_mark(
    tmp_path: Path, answered_reset: datetime, until: str
) -> None:
    rig = Rig(tmp_path, SOURCE, FakeProbe({}))
    weekly_mark(rig)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(operation="mark_revoked", label="onexbot")
    )
    done = rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="apply_revoke_rechecks",
            revoke_commands=(
                ModelRevokeRecheckCommand(
                    label="onexbot",
                    fingerprint=fingerprint(fake_token("onexbot")),
                    expected_revoked_at=NOW,
                    action="clear",
                    new_until=answered_reset,
                    probed_at=NOW,
                ),
            ),
        )
    )
    assert done.revoke_rechecks_cleared == ("onexbot",)
    entry = rig.entry("onexbot")
    assert not entry.revoked
    assert entry.until == until


@pytest.mark.parametrize(
    ("hold", "cause"),
    [(True, "held_until_named_reset"), (False, "limit_estimate")],
)
def test_weekly_share_the_mark_event_says_why(
    tmp_path: Path, hold: bool, cause: str
) -> None:
    sink = InMemoryPoolMarkEventSink()
    pool = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp_path / "store" / "e.sqlite"),
        status_path=tmp_path / "cache" / "claude-token-pool.json",
        host=OTHER,
        now=lambda: NOW,
        mark_event_sink=sink,
    )
    pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="add",
            label="onexbot",
            setup_token_output=SecretStr(fake_token("onexbot")),
        )
    )
    pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="mark_limited", label="onexbot", seconds=3600, hold=hold
        )
    )
    assert [event.cause for event in sink.events] == [cause]


def test_weekly_share_the_recheck_compute_probes_again_once_the_hold_is_past() -> None:
    def decide(held_until: datetime) -> str:
        return (
            HandlerLimitRecheck()
            .handle(
                ModelLimitRecheckRequest(
                    label="onexbot",
                    fingerprint=fingerprint(fake_token("onexbot")),
                    until=NOW + timedelta(days=1),
                    held_until=held_until,
                    now=NOW,
                    policy=ModelLimitRecheckPolicy(interval_seconds=3600),
                )
            )
            .action
        )

    assert decide(NOW + timedelta(seconds=1)) == "not_due"
    assert decide(NOW) == "probe"


def test_weekly_share_a_hold_with_no_time_zone_is_refused() -> None:
    with pytest.raises(ValidationError, match="held_until"):
        ModelLimitRecheckRequest(
            label="onexbot",
            fingerprint="0" * 8,
            now=NOW,
            held_until=NOW.replace(tzinfo=None),
        )
    with pytest.raises(ValidationError, match="held_until"):
        ModelRotationMark(label="onexbot", held_until="2026-11-15T04:00:00")


def test_weekly_share_a_past_hold_at_the_source_does_not_replace_a_live_one(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, OTHER, None)
    weekly_mark(rig)
    rig.pool.handle(
        ModelClaudeTokenPoolRequest(
            operation="sync_marks",
            marks=(
                ModelRotationMark(label="onexbot", held_until="2026-11-11T22:00:00Z"),
            ),
            marks_at=NOW,
        )
    )
    assert rig.entry("onexbot").held_until == WEEKLY_RESET
    assert rig.entry("onexbot").until == WEEKLY_RESET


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


@pytest.mark.parametrize(
    ("notice", "seconds", "flags"),
    [
        ("", SECONDS_TO_RESET, " --hold"),
        ("limit reached", 100, " --exact"),
    ],
)
def test_weekly_share_a_held_mark_keeps_the_seconds_its_caller_named(
    tmp_path: Path, notice: str, seconds: int, flags: str
) -> None:
    scripts: list[str] = []
    runtime = _account_limit_runtime(tmp_path, scripts)
    runtime["_reset_in_s"] = lambda *_: 100.0
    HandlerClaudeAccountLimit(runtime).mark_claude_limited(
        tmp_path,
        OTHER,
        f"claude-pool host={OTHER} tokens=3 label=onexbot\n{notice}",
        SECONDS_TO_RESET,
        now=NOW,
        decisions={},
    )
    marks = [s for s in scripts if "mark-limited" in s]
    assert marks
    assert all(s.endswith(f"--seconds {seconds + 1}{flags}") for s in marks)
