# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pool placement skips a host whose gh is not logged in when the unit needs it (OMN-20266).

the binary on the PATH is not a login: a host with an invalid token was admitted and the unit failed at push or PR time.
The reader advertises ``gh-login`` only when the GitHub CLI login check succeeds, and a unit that needs it is refused on a host
that lacks it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable
from omnimarket.nodes.node_lab_placement_compute.handlers import HandlerLabPoolPlace
from omnimarket.nodes.node_lab_placement_compute.models import (
    EnumPlacementDecision,
    ModelLabPoolPlaceRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import local_host_reader

pytestmark = pytest.mark.unit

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


def _place(ad: ModelHostCapacityAdvertisement, need: tuple[str, ...]):  # type: ignore[no-untyped-def]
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


def test_placement_skips_parity_failed_host_without_gh_login() -> None:
    placement = _place(_ad(("git",)), ("gh-login",))
    assert placement.decision is EnumPlacementDecision.REFUSED
    assert "gh-login" in placement.verdicts[0].reason


def test_placement_places_a_host_with_gh_login() -> None:
    placement = _place(_ad(("git", "gh-login")), ("gh-login",))
    assert placement.decision is EnumPlacementDecision.PLACED


def test_a_unit_that_does_not_need_gh_login_is_not_refused() -> None:
    assert _place(_ad(("git",)), ()).decision is EnumPlacementDecision.PLACED
