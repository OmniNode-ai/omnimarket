# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Placement refuses a unit that declares the gh-login need (OMN-20266, reversed by OMN-27153).

the binary on the PATH is not a login: a host with an invalid token was admitted and the unit failed at push or PR time.
The reader advertises ``gh-login`` only when the GitHub CLI login check succeeds, and a unit that needs it is refused on a host
that lacks it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_lab_pool_place import EnumRefusalReason
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import local_host_reader

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

NOW = datetime(2026, 12, 10, 3, 0, 0, tzinfo=UTC)


def _ad(tools: tuple[str, ...]) -> ModelHostCapacityAdvertisement:
    return ModelHostCapacityAdvertisement(
        host_name="pool-a",
        advertised_at=NOW - timedelta(seconds=1),
        cadence_seconds=10,
        cores=8,
        load1=0.8,
        mem_available_bytes=40 * 1024**3,
        running_units=0,
        max_units=2,
        tools=list(tools),
    )


def _place(ad: ModelHostCapacityAdvertisement, need: tuple[str, ...]) -> Any:
    table = ModelLabHostsTable(hosts=(ModelLabHostRow(name="pool-a", target="pool-a"),))
    return HandlerLabPoolPlace(environ={}, down_hosts=lambda: ()).handle(
        ModelLabPoolPlaceRequest(
            advertisements=(ad,),
            evaluated_at=NOW,
            table=table,
            need_tools=list(need),
        )
    )


def test_gh_login_is_a_cached_login_check_not_a_binary_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    answers = iter([False, True])

    def fake_gh(path: str) -> bool:
        calls.append(path)
        return next(answers)

    monkeypatch.setattr(local_host_reader, "_gh_logged_in", fake_gh)
    clock = [0.0]
    reader = local_host_reader.LocalHostReader(now=lambda: clock[0])
    assert "gh-login" not in reader.read(["gh-login"]).tools
    clock[0] += 10
    assert "gh-login" not in reader.read(["gh-login"]).tools
    assert len(calls) == 1
    clock[0] += 301
    assert "gh-login" in reader.read(["gh-login"]).tools


_GITHUB_EFFECT_NODES = (
    "node_github_repo_gateway_effect",
    "node_github_repo_write_effect",
    "node_github_diff_effect",
    "node_github_job_log_probe_effect",
)


def test_a_unit_declaring_gh_login_is_refused_even_on_a_logged_in_host() -> None:
    """OMN-27153 AC1: the need is a defect, so a host that holds a login does not place it."""
    placement = _place(_ad(("git", "gh-login")), ("gh-login",))
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert not placement.host_name


def test_the_gh_login_refusal_names_every_github_effect_node() -> None:
    placement = _place(_ad(("git", "gh-login")), ("gh-login",))
    assert placement.refusal is EnumRefusalReason.GH_LOGIN_DEFECT
    for node in _GITHUB_EFFECT_NODES:
        assert node in placement.detail


def test_the_gh_login_refusal_holds_on_a_host_without_a_login_too() -> None:
    placement = _place(_ad(("git",)), ("gh-login",))
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert placement.refusal is EnumRefusalReason.GH_LOGIN_DEFECT


def test_a_unit_that_does_not_need_gh_login_is_not_refused() -> None:
    assert _place(_ad(("git", "gh-login")), ()).decision is EnumPlacementDecision.PLACED
    assert _place(_ad(("git",)), ("git",)).decision is EnumPlacementDecision.PLACED
