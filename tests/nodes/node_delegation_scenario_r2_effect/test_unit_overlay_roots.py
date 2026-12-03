# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R2 hourly unit carries the overlay roots its routing ladder is read from (OMN-23172).

Recorded failure, every hourly slot 17:28Z 2 Dec to 04:28Z 3 Dec: the unit was installed with no
``ONEX_SKILL_OVERLAY_ROOTS``, the ladder loaded with an empty ``local`` tier, and placing the
backend ``local-omnipc2-chat`` refused with ``fallback rung 'local-coder' is not declared in tier
'local' (rungs: [])``. R5 and R9 never place a local backend, so they stayed green.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.delegation_scenario_runtime import render_systemd
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    NODE_MODULE,
    load_schedule,
)

pytestmark = pytest.mark.unit

ROOTS_VARIABLE = "ONEX_SKILL_OVERLAY_ROOTS"


def test_schedule_declares_the_overlay_roots() -> None:
    assert ROOTS_VARIABLE in load_schedule().unit_environment


def test_rendered_service_carries_the_overlay_roots() -> None:
    service, _ = render_systemd(
        load_schedule(),
        node_module=NODE_MODULE,
        omni_root=Path("/srv/registry"),
        home=Path("/srv/user"),
        python=Path("/usr/bin/python3"),
        environment={ROOTS_VARIABLE: "/srv/roots/a:/srv/roots/b"},
    )
    assert f'Environment="{ROOTS_VARIABLE}=/srv/roots/a:/srv/roots/b"\n' in service


def test_a_ladder_loaded_with_no_roots_has_an_empty_local_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive control: the recorded failure state (no roots) is the empty local tier the placement refuses on."""
    monkeypatch.delenv(ROOTS_VARIABLE, raising=False)
    monkeypatch.setattr(routing, "_config", None)
    monkeypatch.setattr(routing, "_config_binding", None)
    empty = {t.name: len(t.models) for t in routing._get_config().tiers}
    assert empty["local"] == 0
