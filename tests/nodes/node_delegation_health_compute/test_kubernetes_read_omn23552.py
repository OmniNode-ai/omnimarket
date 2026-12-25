# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation counts are read from Kubernetes as the overlay declares (OMN-23552)."""

from __future__ import annotations

import json
from importlib import resources
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_delegation_health_read_overlay import (
    ModelDelegationHealthReadOverlay,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthVerdict,
)
from omnimarket.nodes.node_delegation_health_read_effect import overlay as settings
from omnimarket.nodes.node_delegation_health_read_effect import (
    runtime_delegation_health_read as cli,
)
from omnimarket.nodes.node_delegation_health_read_effect.handlers import (
    handler_delegation_health_read as reader,
)
from omnimarket.nodes.node_delegation_health_read_effect.handlers.handler_delegation_health_read import (
    HandlerDelegationHealthRead,
)
from omnimarket.nodes.node_delegation_health_read_effect.models.model_delegation_health_read import (
    ModelDelegationHealthReadCommand,
)

pytestmark = pytest.mark.unit

OVERLAY = {
    "kubectl_command": ["ssh", "-o", "BatchMode=yes", "lab-host", "kubectl"],
    "namespace": "ns-x",
    "workload": "deploy/pg-x",
    "database": "db_x",
    "db_user": "user_x",
    "quiet_minutes": 120,
    "timeout_seconds": 30,
}

COUNTS = {
    "db_now": "2026-12-25 16:00:00+00",
    "total": 41,
    "newest": "2026-12-25 15:59:00+00",
    "has_cause": True,
    "models": [{"model": "model-a", "h1": 3, "window": 5, "h24": 9, "last": "t1"}],
    "backends": [
        {
            "backend_id": "backend-a",
            "h1": 3,
            "window": 5,
            "h24": 9,
            "accepted": 7,
            "last": "t1",
            "last_accept": "t0",
        }
    ],
    "runs": {"h1": 30, "window": 40, "h24": 50},
    "causes": [{"cause": "timeout", "h1": 25, "window": 30, "h24": 31}],
}


class FakeRunner:
    def __init__(self, code: int = 0, out: str = "", err: str = "") -> None:
        self.result = (code, out, err)
        self.argv: list[str] = []
        self.stdin = ""

    def __call__(
        self, argv: list[str], stdin: str, timeout: float
    ) -> tuple[int, str, str]:
        self.argv, self.stdin = argv, stdin
        return self.result


def _read(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> HandlerDelegationHealthRead:
    overlay = ModelDelegationHealthReadOverlay.model_validate(OVERLAY)
    monkeypatch.setattr(reader, "load_overlay", lambda: overlay)
    monkeypatch.setattr(reader, "run_process", runner)
    return HandlerDelegationHealthRead()


def _command() -> ModelDelegationHealthReadCommand:
    return ModelDelegationHealthReadCommand(correlation_id="c-1")


def test_the_read_runs_read_only_sql_where_the_overlay_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = FakeRunner(out=json.dumps(COUNTS) + "\n")
    _read(monkeypatch, runner).handle(_command())

    assert runner.argv[:5] == OVERLAY["kubectl_command"]
    assert runner.argv[5:] == [
        "-n",
        "ns-x",
        "exec",
        "-i",
        "deploy/pg-x",
        "--",
        "psql",
        "-X",
        "-q",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "user_x",
        "-d",
        "db_x",
        "-tA",
    ]
    assert runner.stdin.startswith("BEGIN READ ONLY;\n")
    assert "FROM delegation_events" in runner.stdin
    assert "interval '120 minutes'" in runner.stdin
    assert not any(
        verb in runner.stdin.upper().split()
        for verb in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER")
    )


def test_the_counts_reach_the_delegation_health_compute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _read(monkeypatch, FakeRunner(out=json.dumps(COUNTS))).handle(_command())

    request = result.request
    assert request.total_rows == 41
    assert request.models[0].counts.window == 5
    assert request.backends[0].accepted == 7
    assert request.outcomes is not None
    assert request.outcomes.runs.window == 40
    verdict = cli.judge(request)
    assert verdict.verdict is EnumDelegationHealthVerdict.DEGRADED
    assert "30 of 40" in verdict.summary


def test_a_table_without_the_cause_column_is_not_judged_for_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = {**COUNTS, "has_cause": False, "causes": []}
    result = _read(monkeypatch, FakeRunner(out=json.dumps(counts))).handle(_command())
    assert result.request.outcomes is None


@pytest.mark.parametrize(
    ("runner", "expected"),
    [
        (FakeRunner(code=1, err="pods is forbidden"), "pods is forbidden"),
        (FakeRunner(out="not json"), "did not print"),
        (FakeRunner(out=""), "did not print"),
    ],
)
def test_a_failed_read_is_unreadable_and_never_zero(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner, expected: str
) -> None:
    result = _read(monkeypatch, runner).handle(_command())
    assert expected in result.request.read_failure
    assert cli.judge(result.request).verdict is EnumDelegationHealthVerdict.UNREADABLE


@pytest.mark.parametrize(
    "key",
    [
        "kubectl_command",
        "namespace",
        "workload",
        "database",
        "db_user",
        "quiet_minutes",
        "timeout_seconds",
    ],
)
def test_no_overlay_setting_has_a_default(key: str) -> None:
    with pytest.raises(ValidationError):
        ModelDelegationHealthReadOverlay.model_validate(
            {k: v for k, v in OVERLAY.items() if k != key}
        )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("database", "db; rm"),
        ("namespace", "a b"),
        ("workload", "deploy/x y"),
        ("kubectl_command", ["ssh", "host", "kubectl;id"]),
    ],
)
def test_a_value_a_remote_shell_would_split_is_refused(key: str, value: object) -> None:
    with pytest.raises(ValidationError):
        ModelDelegationHealthReadOverlay.model_validate({**OVERLAY, key: value})


def _stored(monkeypatch: pytest.MonkeyPatch, documents: dict[str, object]) -> None:
    """The settings store holds ``documents``; an absent id refuses as the store read does."""

    def read(overlay_id: str) -> SimpleNamespace:
        if overlay_id not in documents:
            raise NodeOverlayError(f"{overlay_id}: no usable copy")
        return SimpleNamespace(document=documents[overlay_id])

    monkeypatch.setattr(settings, "read_overlay", read)


def test_the_queue_check_command_prints_the_counts_from_the_stored_settings(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, {settings.NODE_NAME: OVERLAY})
    runner = FakeRunner(out=json.dumps(COUNTS))
    monkeypatch.setattr(reader, "run_process", runner)

    code = cli.main([])

    out = capsys.readouterr().out
    assert code == 1
    assert runner.argv[5:7] == ["-n", "ns-x"]
    assert "rows total=41 24h=9" in out
    assert "model model-a 1h=3 window=5 24h=9" in out
    assert "backend backend-a 1h=3 window=5 24h=9 accepted=7" in out
    assert "VERDICT: DEGRADED" in out


def test_with_no_stored_settings_the_command_is_unreadable_and_reads_nothing(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(monkeypatch, {})
    runner = FakeRunner(out=json.dumps(COUNTS))
    monkeypatch.setattr(reader, "run_process", runner)

    assert cli.main([]) == 2
    assert "VERDICT: UNREADABLE settings not loaded" in capsys.readouterr().out
    assert runner.argv == []


def test_the_settings_are_declared_so_they_can_be_set() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    text = yaml.safe_dump(contract)
    assert f"overlay_id: {settings.NODE_NAME}" in text
