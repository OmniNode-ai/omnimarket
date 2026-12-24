# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28225 -- a request that needs a current test environment refuses a stale reading and a missing one.

The host readings are those of the recorded items refusal-01, refusal-06 and refusal-09, where the picked host's test
environment read out of date.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_host_capacity_probe_request import (
    ModelHostCapacityProbeRequest,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumRefusalReason,
    ModelLabPoolPlaceRequest,
    ModelPlacement,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers import (
    HandlerHostCapacityAdvertiseEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_host_reader import (
    LocalHostReader,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 23, 10, 17, 58, tzinfo=UTC)
GIB = 1024**3
RECORDED = {
    "refusal-01": {"load1": 28.0, "free_gb": 329.4, "cpu": 21.36, "io": 4.48},
    "refusal-06": {"load1": 41.7, "free_gb": 327.6, "cpu": 9.34, "io": 3.55},
    "refusal-09": {"load1": 63.3, "free_gb": 320.5, "cpu": 16.95, "io": 5.81},
}
STALE = "test-env:widget:stale"
CURRENT = "test-env:widget:current"


def _ad(
    item: str, *tools: str, host: str = "worker-b", at: datetime = NOW
) -> ModelHostCapacityAdvertisement:
    reading = RECORDED[item]
    return ModelHostCapacityAdvertisement(
        host_name=host,
        cores=56,
        load1=reading["load1"],
        mem_available_bytes=int(reading["free_gb"] * GIB),
        tools=["git", "uv", *tools],
        advertised_at=at,
        cadence_seconds=10,
        cpu_psi_avg60=reading["cpu"],
        io_psi_avg60=reading["io"],
    )


def _place(*ads: ModelHostCapacityAdvertisement, need: str = "") -> ModelPlacement:
    table = ModelLabHostsTable(
        hosts=tuple(
            ModelLabHostRow(name=ad.host_name, target=ad.host_name) for ad in ads
        )
    )
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=ads,
            evaluated_at=ads[0].advertised_at,
            table=table,
            test_environment_repo=need,
        )
    )


@pytest.mark.parametrize("item", sorted(RECORDED))
def test_environment_drift_refuses_a_host_that_reads_out_of_date(item: str) -> None:
    result = _place(_ad(item, STALE), need="OmniNode-ai/widget")
    assert result.refusal is EnumRefusalReason.TEST_ENVIRONMENT_STALE
    assert result.verdicts[0].cause is EnumRefusalReason.TEST_ENVIRONMENT_STALE
    assert result.verdicts[0].reason.startswith("test environment stale:")


@pytest.mark.parametrize("item", sorted(RECORDED))
def test_environment_drift_refuses_a_missing_reading_as_unknown(item: str) -> None:
    result = _place(_ad(item, "test-env:other:current"), need="OmniNode-ai/widget")
    assert result.refusal is EnumRefusalReason.TEST_ENVIRONMENT_UNKNOWN
    assert result.verdicts[0].cause is EnumRefusalReason.TEST_ENVIRONMENT_UNKNOWN
    assert result.verdicts[0].reason.startswith("test environment unknown:")


@pytest.mark.parametrize("tools", [(), (STALE,), (CURRENT,)])
def test_environment_drift_is_not_judged_without_the_need(
    tools: tuple[str, ...],
) -> None:
    assert _place(_ad("refusal-01", *tools)).host_name == "worker-b"


def test_environment_drift_places_on_the_host_that_reads_current() -> None:
    result = _place(
        _ad("refusal-01", STALE),
        _ad("refusal-06", CURRENT, host="worker-a"),
        need="widget",
    )
    assert result.host_name == "worker-a"


@pytest.mark.parametrize(
    ("state", "refusal"),
    [
        ("current", None),
        ("changed_requirements", EnumRefusalReason.TEST_ENVIRONMENT_STALE),
        ("no_interpreter", EnumRefusalReason.TEST_ENVIRONMENT_STALE),
        ("no_requirements", EnumRefusalReason.TEST_ENVIRONMENT_UNKNOWN),
    ],
)
def test_environment_drift_from_a_real_capacity_reading_to_the_placement(
    tmp_path: Path, state: str, refusal: EnumRefusalReason | None
) -> None:
    """The advertising effect reads this host and a clone on disk; the placer answers from that advertisement alone."""
    clone = tmp_path / "registry" / "widget"
    (clone / ".git").mkdir(parents=True)
    (clone / "tests").mkdir()
    (clone / ".venv" / "bin").mkdir(parents=True)
    requirements = clone / "tests" / "skill_suites_requirements.txt"
    requirements.write_text("pytest==8.0.0\n", encoding="utf-8")
    (clone / ".venv" / ".onex-proof-env.sha256").write_text(
        hashlib.sha256(requirements.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )
    interpreter = clone / ".venv" / "bin" / "python"
    interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
    interpreter.chmod(0o755)
    if state == "changed_requirements":
        requirements.write_text("pytest==8.1.0\n", encoding="utf-8")
    elif state == "no_interpreter":
        interpreter.unlink()
    elif state == "no_requirements":
        requirements.unlink()

    ad = HandlerHostCapacityAdvertiseEffect(
        LocalHostReader(),
        run_root=lambda: tmp_path / "runs",
        registry_root=lambda: tmp_path / "registry",
        watermark=lambda _: (),
    ).handle(ModelHostCapacityProbeRequest(host_name="probe"))
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="probe", target="probe"),))
    result = HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(ad.model_copy(update={"capacity_refusal": ""}),),
            evaluated_at=ad.advertised_at,
            table=table,
            test_environment_repo="OmniNode-ai/widget",
            # this test reads the environment; the running host's load is not its subject
            max_load_per_core=1_000_000.0,
            min_free_bytes=0,
        )
    )

    assert result.refusal is refusal, result.describe()
    assert result.placed is (refusal is None)
