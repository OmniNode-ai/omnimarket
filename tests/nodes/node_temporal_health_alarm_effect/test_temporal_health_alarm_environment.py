# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm is raised when the watched host's shared worker environment does not import, and recovers when it does.

The fault is planted in a throwaway environment built under the test's own directory; no live environment is touched.
The Temporal server and worker answers are stubs that read healthy, so the import reading is the only failing fact.
"""

from __future__ import annotations

import json
import sys
import venv
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    HandlerTemporalHealthAlarm,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.temporal_cli_reader import (
    read_facts,
    run_cli,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
    ModelTemporalHealthSettings,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_health_alarm import (
    load_settings,
)

NOW = datetime(2026, 12, 26, 11, 0, 0, tzinfo=UTC)
PACKAGE = "planted_shared_package"


def _environment(root: Path) -> tuple[Path, Path]:
    """A throwaway environment holding one package: its interpreter and the package's module file."""
    home = root / "environment"
    venv.create(home, with_pip=False)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    package = home / "lib" / version / "site-packages" / PACKAGE
    package.mkdir(parents=True)
    module = package / "__init__.py"
    module.write_text("", encoding="utf-8")
    return home / "bin" / "python", module


def _settings(command: tuple[str, ...]) -> ModelTemporalHealthSettings:
    return ModelTemporalHealthSettings(
        task_queue="run-engine", environment_import_command=command
    )


def _tick(
    settings: ModelTemporalHealthSettings,
    handler: HandlerTemporalHealthAlarm,
    state: Path,
    minute: int,
) -> ModelTemporalHealthAlarmResult:
    at = NOW + timedelta(minutes=minute)

    def runner(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
        if argv[0] != settings.temporal_cli:
            return run_cli(argv, timeout_s)
        if "health" in argv:
            return 0, "SERVING", ""
        poller = {"pollers": [{"lastAccessTime": at.isoformat()}]}
        return 0, json.dumps(poller), ""

    facts = read_facts(settings, now=at, runner=runner)
    return handler.handle(
        ModelTemporalHealthAlarmRequest(facts=facts, host="lab-a", state_dir=state)
    )


def test_environment_does_not_import_raises_the_alarm_and_recovers(
    tmp_path: Path,
) -> None:
    python, module = _environment(tmp_path)
    settings = _settings((str(python), "-I", "-c", f"import {PACKAGE}"))
    rows: list[str] = []
    sent: list[ModelLabAlarmDeliveryRequest] = []

    def append(row: str) -> str:
        rows.append(row)
        return ""

    def notify(request: ModelLabAlarmDeliveryRequest) -> str:
        sent.append(request)
        return ""

    handler = HandlerTemporalHealthAlarm(
        settings=settings, append=append, notify=notify
    )
    state = tmp_path / "state"

    assert _tick(settings, handler, state, 0).verdict == "healthy"
    assert rows == []

    module.write_text("raise ImportError('planted')\n", encoding="utf-8")
    broken = _tick(settings, handler, state, 1)
    _tick(settings, handler, state, 2)

    assert broken.reasons == ("environment-does-not-import",)
    assert len(rows) == 1
    assert "reasons=environment-does-not-import" in rows[0]
    assert "ImportError" in rows[0]
    assert [r.outcome for r in sent] == [EnumDeliveryCondition.ALARM]

    module.write_text("", encoding="utf-8")
    assert _tick(settings, handler, state, 3).row_kind == "recovery"
    assert [r.outcome for r in sent] == [
        EnumDeliveryCondition.ALARM,
        EnumDeliveryCondition.OK,
    ]


@pytest.mark.parametrize("exit_code", [124, 255])
def test_an_environment_does_not_import_episode_is_kept_while_unread(
    tmp_path: Path, exit_code: int
) -> None:
    settings = _settings(("remote-shell", "watched"))
    codes = iter([1, exit_code, 0])
    rows: list[str] = []

    def append(row: str) -> str:
        rows.append(row)
        return ""

    handler = HandlerTemporalHealthAlarm(settings=settings, append=append)

    def tick(minute: int) -> ModelTemporalHealthAlarmResult:
        at = NOW + timedelta(minutes=minute)

        def runner(argv: list[str], timeout_s: float) -> tuple[int, str, str]:
            if argv[0] == "remote-shell":
                return next(codes), "", ""
            if "health" in argv:
                return 0, "SERVING", ""
            return 0, json.dumps({"lastAccessTime": at.isoformat()}), ""

        return handler.handle(
            ModelTemporalHealthAlarmRequest(
                facts=read_facts(settings, now=at, runner=runner),
                host="lab-a",
                state_dir=tmp_path,
            )
        )

    tick(0)
    assert tick(1).verdict == "unhealthy"
    assert len(rows) == 1
    assert tick(2).row_kind == "recovery"


def test_an_unread_environment_does_not_import_nothing_and_opens_nothing(
    tmp_path: Path,
) -> None:
    settings = _settings(("remote-shell",))
    facts = read_facts(
        settings,
        now=NOW,
        runner=lambda argv, _t: (
            (255, "", "")
            if argv[0] == "remote-shell"
            else (0, "SERVING", "")
            if "health" in argv
            else (0, json.dumps({"lastAccessTime": NOW.isoformat()}), "")
        ),
    )
    assert facts.environment_imports is None
    result = HandlerTemporalHealthAlarm(settings=settings).handle(
        ModelTemporalHealthAlarmRequest(facts=facts, host="lab-a", state_dir=tmp_path)
    )
    assert result.verdict == "healthy"


def test_environment_does_not_import_command_is_read_from_the_unit_environment() -> (
    None
):
    assert load_settings({}).environment_import_command == ()
    declared = load_settings(
        {
            "ONEX_TEMPORAL_ENVIRONMENT_IMPORT_COMMAND": "/env/bin/python -c 'import omnimarket'"
        }
    )
    assert declared.environment_import_command == (
        "/env/bin/python",
        "-c",
        "import omnimarket",
    )
