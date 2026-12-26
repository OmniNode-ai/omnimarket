# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A revoke this host saw survives the mark sync until the source knows better (OMN-23895 AC5).

A host that is not the marks source marks a label out after its own refusal. The source never saw
it, and rewrites its snapshot on every pool operation, so a newer snapshot time says nothing about
the label. The mark stays until the source holds its own revoke, a later probe or a later limit of
the same token, and the host re-tests it itself, since no other host will. Every token is fake.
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
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_pool import (
    HandlerClaudeTokenPool,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_claude_token_rotation_tick import (
    HandlerClaudeTokenRotation,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelClaudeTokenRotationRequest,
    ModelRotationMark,
    ModelRotationMarksRead,
    ModelRotationOverlay,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 11, 23, 0, tzinfo=UTC)
LABEL = "acct-a"
OTHER = "acct-b"
HOST = "worker-host"
SOURCE = "source-host"


def fake_token(label: str) -> str:
    return "sk-ant-" + "oat01-" + (label.replace("-", "x") * 40)[:96]


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


class Source:
    """The marks source's snapshot: always newer than the local mark."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.marks: tuple[ModelRotationMark, ...] = (
            ModelRotationMark(label=LABEL),
            ModelRotationMark(label=OTHER),
        )

    def read(self) -> ModelRotationMarksRead:
        return ModelRotationMarksRead(state="read", at=self.clock.at, marks=self.marks)


class Probe:
    def __init__(self, clock: Clock, verdict: str) -> None:
        self.clock = clock
        self.verdict = verdict
        self.asked: list[str] = []

    def probe(self, label: str) -> ModelLimitProbeAnswer:
        self.asked.append(label)
        return ModelLimitProbeAnswer(verdict=self.verdict, probed_at=self.clock.at)


def make_pool(tmp: Path, clock: Clock) -> HandlerClaudeTokenPool:
    pool = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp / "store" / "e.sqlite"),
        status_path=tmp / "cache" / "claude-token-pool.json",
        host=HOST,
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


def sync(
    pool: HandlerClaudeTokenPool, at: datetime, *marks: ModelRotationMark
) -> ModelClaudeTokenPoolResult:
    return op(pool, "sync_marks", marks=marks, marks_at=at)


def revoked(pool: HandlerClaudeTokenPool) -> bool:
    return LABEL in op(pool, "status").revoked


def revoked_here(tmp: Path) -> tuple[HandlerClaudeTokenPool, Clock]:
    """A pool whose label this host marked out, the clock then moved past the mark."""
    clock = Clock()
    pool = make_pool(tmp, clock)
    op(pool, "mark_revoked", label=LABEL)
    clock.at = NOW + timedelta(minutes=5)
    return pool, clock


def test_a_local_revoke_stays_through_a_newer_snapshot_with_no_evidence(
    tmp_path: Path,
) -> None:
    pool, clock = revoked_here(tmp_path)

    for _ in range(3):
        sync(pool, clock.at, ModelRotationMark(label=LABEL))
        clock.at += timedelta(minutes=5)

    assert revoked(pool)
    assert op(pool, "resolve").chosen == OTHER


@pytest.mark.parametrize("field", ["probed_at", "limited_at"])
def test_a_later_source_probe_or_limit_of_the_same_token_clears_it(
    tmp_path: Path, field: str
) -> None:
    pool, clock = revoked_here(tmp_path)
    fingerprint = next(
        t.fingerprint for t in op(pool, "status").tokens if t.label == LABEL
    )

    sync(
        pool,
        clock.at,
        ModelRotationMark(
            label=LABEL,
            fingerprint=fingerprint,
            **{field: stamp(NOW + timedelta(minutes=1))},
        ),
    )

    assert not revoked(pool)


@pytest.mark.parametrize(
    ("offset_minutes", "fingerprint"),
    [(-1, None), (1, "another-token")],
    ids=["older-than-the-revoke", "another-token"],
)
def test_control_evidence_that_is_not_about_this_revoke_keeps_it(
    tmp_path: Path, offset_minutes: int, fingerprint: str | None
) -> None:
    pool, clock = revoked_here(tmp_path)

    sync(
        pool,
        clock.at,
        ModelRotationMark(
            label=LABEL,
            fingerprint=fingerprint,
            probed_at=stamp(NOW + timedelta(minutes=offset_minutes)),
        ),
    )

    assert revoked(pool)


def test_once_the_source_holds_the_revoke_its_clear_is_followed(
    tmp_path: Path,
) -> None:
    pool, clock = revoked_here(tmp_path)

    sync(pool, clock.at, ModelRotationMark(label=LABEL, revoked=True))
    sync(pool, clock.at, ModelRotationMark(label=LABEL))

    assert not revoked(pool)


def test_the_alert_of_a_revoke_names_the_subscription_and_payment(
    tmp_path: Path,
) -> None:
    pool = make_pool(tmp_path, Clock())

    alert = op(pool, "mark_revoked", label=LABEL).alert

    assert alert is not None
    assert f"revoked={LABEL}:" in alert
    assert "plan ended or a payment is past due" in alert
    assert "claude.ai/settings/billing" in alert
    assert "add --label" in alert


class DeclaredStore:
    """A host whose overlay names a secret store: it reads tokens there and refuses add."""

    def declared(self) -> bool:
        return True

    def reference(self, label: str) -> str:
        return f"ref/{label}"


def test_the_alert_on_a_store_reading_host_names_the_store_not_add(
    tmp_path: Path,
) -> None:
    make_pool(tmp_path, Clock())
    pool = HandlerClaudeTokenPool(
        store=LocalByokCredentialStore(db_path=tmp_path / "store" / "e.sqlite"),
        token_reader=DeclaredStore(),
        status_path=tmp_path / "cache" / "claude-token-pool.json",
        host=HOST,
        now=Clock(),
    )

    alert = op(pool, "mark_revoked", label=LABEL).alert

    assert alert is not None
    assert f"ref/{LABEL}" in alert
    assert "add --label" not in alert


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


@pytest.mark.parametrize(("verdict", "stays_out"), [("refused", True), ("ok", False)])
def test_the_tick_of_another_host_re_tests_the_revoke_it_saw_itself(
    tmp_path: Path, verdict: str, stays_out: bool
) -> None:
    pool, clock = revoked_here(tmp_path)
    probe = Probe(clock, verdict)
    tick = HandlerClaudeTokenRotation(
        login_board=None,
        pool=pool,
        token_file=FileTokenFile(tmp_path / "home" / "login"),
        marks_source=Source(clock),
        overlay=overlay(),
        host=HOST,
        events_path=tmp_path / "state" / "events.jsonl",
        now=clock,
        limit_probe=probe,
    )

    result = tick.handle(ModelClaudeTokenRotationRequest(host=HOST))
    clock.at += timedelta(minutes=5)
    tick.handle(ModelClaudeTokenRotationRequest(host=HOST))

    assert result.revoke_recheck == "evaluated"
    assert probe.asked == [LABEL], "asked once, then spaced by the interval"
    assert revoked(pool) is stays_out
