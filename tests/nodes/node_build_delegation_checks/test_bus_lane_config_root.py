# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The build checks reach the bus lane in a runtime that mounts the lane declaration but exports no config root.

Recorded on the dev build 87d4cb49cc at 2026-12-01T02:13:00Z: ``build-delegation-checks-recorded`` status ``ran`` with ten
records that each read ``unavailable: the probe could not measure the check: exit 3`` (the probe's exit for a result it could
not publish), and ``refused`` listing C11..C30 ``publish-failed (check): OSError`` plus ``*: publish-failed: OSError``. Both
publishes failed for one cause: the runtime exports no ONEX_WORKSPACE_CONFIG_ROOT, so the lane resolver found no
config/lab/ci_bus_lanes.yaml. The text of the OSError was dropped from the refusal, so the cause was not on the record.
"""

from __future__ import annotations

import contextlib
import functools
import os
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.overlay_documents.model_build_delegation_checks_overlay import (
    ModelBuildDelegationChecksOverlay,
)
from omnimarket.nodes.node_build_delegation_checks.adapters import bus_sink
from omnimarket.nodes.node_build_delegation_checks.adapters.bus_sink import (
    CONFIG_ROOT_ENV,
    BusRegressionSink,
)
from omnimarket.nodes.node_build_delegation_checks.adapters.command_check_executor import (
    CommandCheckExecutor,
)
from omnimarket.nodes.node_build_delegation_checks.adapters.inmemory_adapters import (
    InMemoryBuildStore,
    InMemoryMergeSource,
    RecordedResultsExecutor,
    RecordingSink,
)
from omnimarket.nodes.node_build_delegation_checks.handlers.handler_build_delegation_checks import (
    HandlerBuildDelegationChecks,
)
from omnimarket.nodes.node_build_delegation_checks.models.model_build_delegation_checks import (
    EnumCheckReading,
    ModelCheckOutcome,
    ModelCheckRecord,
    ModelRebuildCompletedObserved,
)

BUILD = "87d4cb49cc" + "0" * 30
CAUSE = "the lane declaration config/lab/ci_bus_lanes.yaml does not exist"
CONFIG_ROOT = "/etc/onex/workspace-config"

# A probe that exits 3 (result not published) unless the lane declaration's root is named, the way the real probe does.
PROBE = (
    "import os, sys\n"
    f"if not os.environ.get({CONFIG_ROOT_ENV!r}):\n"
    f"    sys.stderr.write('PUBLISH REFUSED LabRunBusError: {CAUSE}\\n')\n"
    "    sys.exit(3)\n"
)


@pytest.fixture(autouse=True)
def _no_ambient_config_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CONFIG_ROOT_ENV, raising=False)


def _executor(workspace_config_root: str | None) -> CommandCheckExecutor:
    return CommandCheckExecutor(
        {"C11": ("{python}", "-c", PROBE)}, workspace_config_root=workspace_config_root
    )


def test_known_bad_probe_with_no_config_root_reads_exit_3_and_says_why() -> None:
    outcome = _executor(None).run("C11", BUILD, 30.0)
    assert outcome.reading is EnumCheckReading.UNAVAILABLE
    assert "exit 3" in outcome.detail
    assert "ci_bus_lanes.yaml" in outcome.detail


def test_known_good_probe_passes_when_the_overlay_declares_the_config_root() -> None:
    outcome = _executor(CONFIG_ROOT).run("C11", BUILD, 30.0)
    assert outcome.reading is EnumCheckReading.PASS


def test_a_root_the_environment_names_wins_over_the_declared_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = f"import os, sys; sys.exit(0 if os.environ[{CONFIG_ROOT_ENV!r}] == 'from-env' else 1)"
    monkeypatch.setenv(CONFIG_ROOT_ENV, "from-env")
    executor = CommandCheckExecutor(
        {"C11": (sys.executable, "-c", probe)}, workspace_config_root=CONFIG_ROOT
    )
    assert executor.run("C11", BUILD, 30.0).reading is EnumCheckReading.PASS


class _LaneBus:
    def __init__(self) -> None:
        self.published: list[str] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.published.append(topic)


def _fake_opener(seen: list[str | None], bus: _LaneBus) -> object:
    # wraps() carries the real opener's signature, which the sink reads to bind its arguments.
    @functools.wraps(bus_sink.open_lab_run_bus)
    @contextlib.asynccontextmanager
    async def opener(**_: object) -> AsyncIterator[_LaneBus]:
        root = os.environ.get(CONFIG_ROOT_ENV)
        seen.append(root)
        if not root:
            raise RuntimeError(CAUSE)
        yield bus

    return opener


def _sink(root: str | None) -> BusRegressionSink:
    return BusRegressionSink(
        regression_topic="t.regression",
        alarm_topic="t.alarm",
        result_topic="t.result",
        check_topic="t.check",
        bus="kafka",
        lane="dev",
        workspace=Path("/app"),
        workspace_config_root=root,
    )


def _record() -> ModelCheckRecord:
    return ModelCheckRecord(
        build_id=BUILD,
        check_id="C11",
        reading=EnumCheckReading.PASS,
        probe="p",
        run_id="r",
        at=datetime(2026, 12, 1, 2, 13, tzinfo=UTC),
    )


@pytest.fixture
def lane_bus(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[list[str | None], _LaneBus]]:
    seen: list[str | None] = []
    bus = _LaneBus()
    monkeypatch.setattr(bus_sink, "open_lab_run_bus", _fake_opener(seen, bus))
    return seen, bus


def test_known_bad_sink_with_no_config_root_raises_the_cause(
    lane_bus: tuple[list[str | None], _LaneBus],
) -> None:
    with pytest.raises(OSError, match=r"ci_bus_lanes\.yaml"):
        _sink(None).publish_check_record(_record())


def test_known_good_sink_opens_the_bus_with_the_declared_root_and_puts_the_environment_back(
    lane_bus: tuple[list[str | None], _LaneBus],
) -> None:
    seen, bus = lane_bus
    _sink(CONFIG_ROOT).publish_check_record(_record())
    assert seen == [CONFIG_ROOT]
    assert bus.published == ["t.check"]
    assert CONFIG_ROOT_ENV not in os.environ


class _Refused(RecordingSink):
    def publish_check_record(self, record: ModelCheckRecord) -> None:
        raise OSError(f"publish t.check: RuntimeError: {CAUSE}")

    def publish_result(self, result: object) -> None:
        raise OSError(f"publish t.result: RuntimeError: {CAUSE}")


def test_a_refused_publish_names_the_cause_not_only_the_type() -> None:
    handler = HandlerBuildDelegationChecks(
        settings=ModelBuildDelegationChecksOverlay(checks=("C11",), owner="o"),
        runner=RecordedResultsExecutor(
            {BUILD: {"C11": ModelCheckOutcome(reading=EnumCheckReading.PASS)}}
        ),
        store=InMemoryBuildStore(),
        merges=InMemoryMergeSource({}),
        sink=_Refused(),
    )
    result = handler.handle(
        ModelRebuildCompletedObserved(
            git_sha=BUILD, runtime_lane="dev", status="success"
        )
    )
    reasons = {r.check_id: r.reason for r in result.refused}
    assert "ci_bus_lanes.yaml" in reasons["C11"]
    assert reasons["C11"].startswith("publish-failed (check): OSError: ")
    assert "ci_bus_lanes.yaml" in reasons["*"]


def test_the_overlay_declares_the_mounted_config_root_by_default() -> None:
    assert ModelBuildDelegationChecksOverlay().workspace_config_root == CONFIG_ROOT
