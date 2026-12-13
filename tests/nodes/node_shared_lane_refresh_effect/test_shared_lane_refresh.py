# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared lab lane refresh: apply on an announced dev build, alarm on a stale lane (OMN-17541)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_shared_lane_refresh_effect.handlers.handler_shared_lane_refresh import (
    HandlerLabLaneRefresh,
)
from omnimarket.nodes.node_shared_lane_refresh_effect.handlers.handler_shared_lane_staleness import (
    HandlerLabLaneStaleness,
)
from omnimarket.nodes.node_shared_lane_refresh_effect.models.model_lab_lane_refresh import (
    EnumLabLaneRefreshOutcome,
    ModelDevCandidateAnnouncement,
    ModelLabLaneDeployment,
    ModelLabLaneRefreshRequest,
    ModelLabLaneStalenessRequest,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
RUNTIME = "registry.example/runtime@sha256:" + "1" * 64
API = "registry.example/api@sha256:" + "2" * 64
INFRA_MIG = "registry.example/infra-migrate@sha256:" + "3" * 64
CLOUD_MIG = "registry.example/cloud-migrate@sha256:" + "4" * 64


def announcement(**over: object) -> ModelDevCandidateAnnouncement:
    base: dict[str, object] = {
        "source_sha": "a" * 40,
        "runtime_image_ref": RUNTIME,
        "api_image_ref": API,
        "infra_migrate_image_ref": INFRA_MIG,
        "cloud_migrate_image_ref": CLOUD_MIG,
        "announced_at": NOW,
    }
    base.update(over)
    return ModelDevCandidateAnnouncement.model_validate(base)


class FakeRunner:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[list[str]] = []

    def run(self, argv: list[str]) -> int:
        self.calls.append(argv)
        return self.code


class FakeReader:
    def __init__(self, deployments: list[ModelLabLaneDeployment]) -> None:
        self.deployments = deployments

    def read_deployments(self) -> list[ModelLabLaneDeployment]:
        return self.deployments


def handler(
    runner: FakeRunner, live: list[ModelLabLaneDeployment] | None = None
) -> HandlerLabLaneRefresh:
    return HandlerLabLaneRefresh(
        runner=runner,
        reader=FakeReader(live or []),
        apply_script=Path("apply_lab_lane.sh"),
        secret_store_env_file=Path("store.env"),
    )


@pytest.mark.unit
def test_announced_build_applies_through_apply_script_with_announced_images() -> None:
    runner = FakeRunner()
    result = handler(runner).handle(
        ModelLabLaneRefreshRequest(announcement=announcement())
    )
    assert result.outcome is EnumLabLaneRefreshOutcome.APPLIED
    argv = runner.calls[0]
    assert argv[0] == "apply_lab_lane.sh"
    pairs = dict(zip(argv[1::2], argv[2::2], strict=False))
    assert pairs["--tier"] == "shared"
    assert pairs["--runtime-image"] == RUNTIME
    assert pairs["--api-image"] == API
    assert pairs["--infra-migrate-image"] == INFRA_MIG
    assert pairs["--cloud-migrate-image"] == CLOUD_MIG
    assert pairs["--lab-secret-store-env"] == "store.env"
    assert pairs["--lab-secret-store-environment"] == "dev"


@pytest.mark.unit
def test_apply_never_resets_the_database() -> None:
    runner = FakeRunner()
    handler(runner).handle(ModelLabLaneRefreshRequest(announcement=announcement()))
    assert "--reset-lab-database" not in runner.calls[0]


@pytest.mark.unit
@pytest.mark.parametrize(
    "field",
    [
        "runtime_image_ref",
        "api_image_ref",
        "infra_migrate_image_ref",
        "cloud_migrate_image_ref",
    ],
)
def test_a_tag_is_refused_digest_only(field: str) -> None:
    with pytest.raises(ValidationError):
        announcement(**{field: "registry.example/x:latest"})


@pytest.mark.unit
def test_lane_already_on_announced_images_is_a_noop() -> None:
    live = [
        ModelLabLaneDeployment(name="onex-runtime", image=RUNTIME, image_built_at=NOW),
        ModelLabLaneDeployment(name="onex-api", image=API, image_built_at=NOW),
    ]
    runner = FakeRunner()
    result = handler(runner, live).handle(
        ModelLabLaneRefreshRequest(announcement=announcement())
    )
    assert result.outcome is EnumLabLaneRefreshOutcome.ALREADY_CURRENT
    assert runner.calls == []


@pytest.mark.unit
def test_failed_apply_is_reported_not_swallowed() -> None:
    result = handler(FakeRunner(code=1)).handle(
        ModelLabLaneRefreshRequest(announcement=announcement())
    )
    assert result.outcome is EnumLabLaneRefreshOutcome.FAILED
    assert result.exit_code == 1


def live_at(built: datetime) -> list[ModelLabLaneDeployment]:
    return [
        ModelLabLaneDeployment(
            name="onex-runtime", image="r@sha256:" + "9" * 64, image_built_at=built
        ),
        ModelLabLaneDeployment(
            name="onex-api", image="a@sha256:" + "8" * 64, image_built_at=built
        ),
    ]


@pytest.mark.unit
def test_lane_forty_days_old_alarms_naming_each_stale_deployment() -> None:
    result = HandlerLabLaneStaleness().handle(
        ModelLabLaneStalenessRequest(
            newest_announced_build_at=NOW,
            deployments=live_at(NOW - timedelta(days=40)),
            read_at=NOW,
        )
    )
    assert result.stale is True
    assert sorted(result.stale_deployments) == ["onex-api", "onex-runtime"]


@pytest.mark.unit
def test_lane_within_one_day_of_newest_build_does_not_alarm() -> None:
    result = HandlerLabLaneStaleness().handle(
        ModelLabLaneStalenessRequest(
            newest_announced_build_at=NOW,
            deployments=live_at(NOW - timedelta(hours=23)),
            read_at=NOW,
        )
    )
    assert result.stale is False


@pytest.mark.unit
def test_exactly_one_day_does_not_alarm_just_over_does() -> None:
    at_limit = HandlerLabLaneStaleness().handle(
        ModelLabLaneStalenessRequest(
            newest_announced_build_at=NOW,
            deployments=live_at(NOW - timedelta(days=1)),
            read_at=NOW,
        )
    )
    over = HandlerLabLaneStaleness().handle(
        ModelLabLaneStalenessRequest(
            newest_announced_build_at=NOW,
            deployments=live_at(NOW - timedelta(days=1, seconds=1)),
            read_at=NOW,
        )
    )
    assert at_limit.stale is False
    assert over.stale is True


@pytest.mark.unit
def test_no_live_deployments_read_is_unreadable_and_alarms() -> None:
    result = HandlerLabLaneStaleness().handle(
        ModelLabLaneStalenessRequest(
            newest_announced_build_at=NOW, deployments=[], read_at=NOW
        )
    )
    assert result.stale is True
    assert result.unreadable is True


@pytest.mark.unit
def test_contract_declares_topics_and_no_overlay() -> None:
    raw = yaml.safe_load(
        files("omnimarket.nodes.node_shared_lane_refresh_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    assert (
        "onex.evt.omnimarket.dev-candidate-announced.v1"
        in raw["event_bus"]["subscribe_topics"]
    )
    assert "overlay" not in raw
