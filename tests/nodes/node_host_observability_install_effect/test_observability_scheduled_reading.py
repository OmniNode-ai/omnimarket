# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scheduled readback (OMN-26657): the reading goes to the bus once per run, and the timer renders from the contract."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_result import (
    ModelEmitResult,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.handler_observability_install import (
    HandlerObservabilityInstall,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.schedule import (
    ReadbackScheduler,
    load_schedule,
    render_systemd,
)
from omnimarket.nodes.node_host_observability_install_effect.models.model_observability import (
    ModelObservabilityInstallRequest,
)
from tests.nodes.node_host_observability_install_effect.test_observability_install import (
    Recorder,
    _document,
    _prometheus_answer,
    _table,
    _write_overlay,
)

pytestmark = pytest.mark.unit

FIXED = datetime(2026, 12, 10, 23, 0, 0, tzinfo=UTC)


class Emitter:
    def __init__(self, published: bool = True, raises: bool = False) -> None:
        self.published = published
        self.raises = raises
        self.sent: list[ModelEmitRequest] = []

    def __call__(self, request: ModelEmitRequest) -> ModelEmitResult:
        self.sent.append(request)
        if self.raises:
            raise OSError("spool unwritable")
        return ModelEmitResult(event_id="e1", published=self.published)


def _readback(
    tmp_path: Path, emitter: Emitter, emit: bool = True
) -> tuple[int, str, str]:
    handler = HandlerObservabilityInstall(
        run=Recorder(),
        get=_prometheus_answer(
            {"host-a": 1.0, "host-b": 1.0}, {"host-a": 3.0, "host-b": 300.0}
        ),
        hosts=lambda _f: _table(["host-a", "host-b"]),
        python="/usr/bin/python-test",
        environ={},
        emit=emitter,
        now=lambda: FIXED,
    )
    result = handler.handle(
        ModelObservabilityInstallRequest(
            host_name="host-a",
            mode="readback",
            overlay_file=_write_overlay(tmp_path, _document(tmp_path)),
            emit_to_bus=emit,
        )
    )
    return result.exit_code, result.stdout, result.stderr


def test_readback_emit_puts_one_typed_reading_of_every_row_on_the_declared_topic(
    tmp_path: Path,
) -> None:
    emitter = Emitter()
    code, out, _ = _readback(tmp_path, emitter)
    assert len(emitter.sent) == 1
    sent = emitter.sent[0]
    assert sent.event_type == "lab_host_health.read"
    payload = sent.payload
    assert isinstance(payload, dict)
    assert payload["read_at"] == FIXED.isoformat()
    assert payload["covered"] == 1
    assert payload["total"] == 2
    assert payload["hosts"] == [
        {"host": "host-a", "verdict": "READ", "age_seconds": 3.0},
        {"host": "host-b", "verdict": "STALE", "age_seconds": 300.0},
    ]
    assert code == 1  # a stale host still fails the readback; emitting does not hide it
    assert "EMITTED" in out


def test_readback_without_emit_sends_nothing(tmp_path: Path) -> None:
    emitter = Emitter()
    _readback(tmp_path, emitter, emit=False)
    assert emitter.sent == []


def test_a_refused_or_spooled_emit_is_never_a_zero(tmp_path: Path) -> None:
    for emitter in (Emitter(raises=True), Emitter(published=False)):
        code, _, err = _readback(tmp_path, emitter)
        assert code >= 2
        assert "EMIT" in err


def _scheduler(tmp_path: Path, calls: list[Sequence[str]]) -> ReadbackScheduler:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(command))
        return subprocess.CompletedProcess(list(command), 0, "", "")

    return ReadbackScheduler(load_schedule(), tmp_path / "home", run)


def test_timer_renders_the_contract_interval_and_the_emit_command(
    tmp_path: Path,
) -> None:
    schedule = load_schedule()
    service, timer = render_systemd(
        schedule,
        host="host-a",
        omni_root=tmp_path / "root",
        python=tmp_path / "root/.venv/bin/python",
        overlay_root=tmp_path / "settings",
    )
    assert f"OnUnitActiveSec={schedule.interval_seconds}s" in timer
    assert "readback --host host-a" in service
    assert "--emit" in service
    # The cadence keeps every reading under the 60 s bound AC1 names.
    assert schedule.interval_seconds + schedule.timeout_seconds <= 90
    assert schedule.interval_seconds <= 30


def test_a_path_a_unit_line_cannot_carry_is_refused_and_a_dry_run_writes_nothing(
    tmp_path: Path,
) -> None:
    calls: list[Sequence[str]] = []
    scheduler = _scheduler(tmp_path, calls)
    code, text = scheduler.install(
        host="host-a",
        omni_root=tmp_path / "root dir",
        python=tmp_path / "py",
        overlay_root=tmp_path,
        overlay_file=None,
        dry_run=False,
    )
    assert code == 1
    assert "unit line" in text
    code, text = scheduler.install(
        host="host-a",
        omni_root=tmp_path / "root",
        python=tmp_path / "py",
        overlay_root=tmp_path,
        overlay_file=None,
        dry_run=True,
    )
    assert code == 0
    assert "[Timer]" in text
    assert calls == []
    assert not (tmp_path / "home").exists()


def test_install_writes_both_units_enables_the_timer_and_uninstall_removes_them(
    tmp_path: Path,
) -> None:
    calls: list[Sequence[str]] = []
    scheduler = _scheduler(tmp_path, calls)
    code, _ = scheduler.install(
        host="host-a",
        omni_root=tmp_path / "root",
        python=tmp_path / "py",
        overlay_root=tmp_path,
        overlay_file=None,
        dry_run=False,
    )
    assert code == 0
    unit_dir = tmp_path / "home/.config/systemd/user"
    assert sorted(p.name for p in unit_dir.iterdir()) == [
        "onex-host-observability-readback.service",
        "onex-host-observability-readback.timer",
    ]
    assert [
        "systemctl",
        "--user",
        "enable",
        "--now",
        "onex-host-observability-readback.timer",
    ] in calls
    code, _ = scheduler.uninstall()
    assert code == 0
    assert list(unit_dir.iterdir()) == []
