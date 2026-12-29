# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool reads the usage notices its host's workers received before it draws the next login (OMN-23607).

A running worker's stream opens with the pool's status line, which names the label it drew, and carries
the ``rate_limit_event`` lines the engine received. With steering on, ``resolve`` hands the newest ones to
the usage verdict node and stays off a label judged drain or limited while another label is usable.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore
from omnimarket.nodes.node_claude_token_pool_effect import (
    runtime_claude_token_pool as runtime,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)

pytestmark = pytest.mark.unit


def _event(
    *,
    used: float | None = 0.99,
    status: str = "allowed_warning",
    window: str = "seven_day",
    written: timedelta = timedelta(seconds=30),
    resets: timedelta = timedelta(days=2),
) -> str:
    now = datetime.now(UTC)
    reset_epoch = int((now + resets).timestamp())
    reading: dict[str, Any] = {"status": status, "resetsAt": reset_epoch}
    if used is not None:
        reading["utilization"] = used
    return json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": status,
                "resetsAt": reset_epoch,
                "rateLimitType": window,
                "unifiedWindows": {window: reading},
            },
            "written_at": (now - written).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        },
        separators=(",", ":"),
    )


def _stream(root: Path, lane: str, label: str, *events: str) -> None:
    run = root / f"{lane}.ctx"
    run.mkdir(parents=True)
    head = f"claude-pool host=h-test tokens=2 limited=0 label={label}"
    (run / "run.out").write_text("\n".join([head, *events, ""]), encoding="utf-8")


def _overlays(
    tmp: Path, *, enabled: bool = True, globs: bool = True, policy: bool = True
) -> None:
    root = tmp / "settings"
    steering: dict[str, Any] = {
        "enabled": enabled,
        "verdict_argv": ["example-verdict"],
        "verdict_timeout_seconds": 5,
        "open_claim_max_age_seconds": 3600,
    }
    if globs:
        steering["notice_stream_globs"] = [str(tmp / "runs" / "*.ctx" / "run.out")]
    bodies: dict[str, dict[str, Any]] = {
        "node_claude_token_pool_effect": {
            "hosts": [
                {
                    "name": "h-test",
                    "scheduler": "systemd-user",
                    "venv": "example/.venv",
                    "token_file": ".config/example/oauth",
                }
            ],
            "marks_source": {
                "host": "h-test",
                "ssh_target": "h-test",
                "max_age_seconds": 1800,
                "mirror_path": ".cache/example/claude-token-pool.json",
            },
            "events_file": "rotations.jsonl",
            "unit_environment": {},
            "schedule": {"interval_seconds": 300},
            "steering": steering,
        }
    }
    if policy:
        bodies["node_pool_usage_verdict_compute"] = {
            "five_hour": {"drain_at": 0.9, "limited_at": 1.0},
            "weekly": {"drain_at": 0.85, "limited_at": 1.0},
            "max_reading_age_seconds": 900,
        }
    for node, body in bodies.items():
        (root / node).mkdir(parents=True, exist_ok=True)
        (root / node / "overlay.yaml").write_text(yaml.safe_dump(body), "utf-8")


@pytest.fixture(autouse=True)
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pool with two labels, ``acct-a`` first in draw order, under the ``resolve`` verb."""
    built = partial(
        HandlerClaudeTokenPool,
        store=LocalByokCredentialStore(db_path=tmp_path / "store" / "evidence.sqlite"),
        status_path=tmp_path / "cache" / "claude-token-pool.json",
        host="h-test",
    )
    for label in ("acct-a", "acct-b"):
        pasted = SecretStr("sk-ant-" + "oat01-" + label[-1] * 64)
        fields = {"operation": "add", "label": label, "setup_" + "token_output": pasted}
        built().handle(ModelClaudeTokenPoolRequest.model_validate(fields))
    monkeypatch.setattr(runtime, "HandlerClaudeTokenPool", built)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "settings"))


def _drawn(capsys: pytest.CaptureFixture[str], *extra: str) -> str:
    """Run the ``resolve`` verb a lane start runs and read the label off its status line."""
    capsys.readouterr()
    assert runtime.main(["resolve", *extra]) == 0
    return capsys.readouterr().err.split("label=")[-1].split()[0]


@pytest.mark.parametrize(
    "event",
    [
        {"used": 0.99},
        {"used": None, "status": "rejected"},
        {"used": 0.95, "window": "five_hour", "resets": timedelta(hours=2)},
    ],
    ids=["weekly-drain", "rejected-limited", "five-hour-drain"],
)
def test_the_next_start_takes_another_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], event: dict[str, Any]
) -> None:
    _overlays(tmp_path)
    _stream(tmp_path / "runs", "lane-1", "acct-a", _event(**event))
    assert _drawn(capsys) == "acct-b"


@pytest.mark.parametrize(
    "events",
    [
        [{"used": 0.2, "status": "allowed"}],
        [{"written": timedelta(hours=1)}],
        [{"resets": -timedelta(minutes=1)}],
        [
            {"written": timedelta(minutes=5)},
            {"used": 0.1, "status": "allowed", "written": timedelta(seconds=5)},
        ],
    ],
    ids=["within-thresholds", "stale", "window-reset", "newest-wins"],
)
def test_a_notice_that_does_not_count_leaves_the_draw_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    events: list[dict[str, Any]],
) -> None:
    _overlays(tmp_path)
    _stream(tmp_path / "runs", "lane-1", "acct-a", *(_event(**e) for e in events))
    assert _drawn(capsys) == "acct-a"


@pytest.mark.parametrize(
    "line",
    [
        json.dumps({"type": "user", "message": {"content": _event()}}),
        '{"type":"rate_limit_event","rate_limit_info":{"cut off',
    ],
    ids=["quoted-in-tool-output", "torn-line"],
)
def test_only_a_notice_the_worker_received_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], line: str
) -> None:
    _overlays(tmp_path)
    _stream(tmp_path / "runs", "lane-1", "acct-a", line)
    assert _drawn(capsys) == "acct-a"


@pytest.mark.parametrize(
    "switches",
    [{"enabled": False}, {"globs": False}, {"policy": False}],
    ids=["steering-off", "no-streams-declared", "no-thresholds"],
)
def test_without_its_settings_the_draw_is_what_it_was(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    switches: dict[str, bool],
) -> None:
    _overlays(tmp_path, **switches)
    _stream(tmp_path / "runs", "lane-1", "acct-a", _event())
    assert _drawn(capsys) == "acct-a"


def test_every_label_draining_still_draws_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(tmp_path)
    _stream(tmp_path / "runs", "lane-1", "acct-a", _event())
    _stream(tmp_path / "runs", "lane-2", "acct-b", _event())
    assert _drawn(capsys) == "acct-a"


def test_an_old_stream_file_is_not_opened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(tmp_path)
    _stream(tmp_path / "runs", "lane-1", "acct-a", _event())
    old = (datetime.now(UTC) - timedelta(hours=2)).timestamp()
    os.utime(tmp_path / "runs" / "lane-1.ctx" / "run.out", (old, old))
    assert _drawn(capsys) == "acct-a"


def test_the_callers_drain_labels_are_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(tmp_path)
    assert _drawn(capsys, "--drain-labels", "acct-a") == "acct-b"


def test_an_old_notice_does_not_count_beside_a_fresh_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An old window must not be judged as fresh."""
    _overlays(tmp_path)
    _stream(
        tmp_path / "runs",
        "lane-1",
        "acct-a",
        _event(written=timedelta(hours=1)),
        _event(
            used=0.1, status="allowed", window="five_hour", resets=timedelta(hours=2)
        ),
    )
    assert _drawn(capsys) == "acct-a"
