# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The GitHub identity the superseded-run sweep step's calls are sent as (OMN-28211).

The step starts the cancel node, so its contract names the same read identity:
reads go out on the reader App and only the cancels use the login.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.github_app_installation_token import (
    ModelGithubIdentityChoice,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.handlers.handler_superseded_run_sweep import (
    HandlerSupersededRunSweep,
)
from omnimarket.nodes.node_superseded_run_sweep_effect.models import (
    ModelSupersededRunSweepStepRequest,
)
from tests.nodes.node_superseded_run_cancel_effect.test_reader_identity import (
    APP,
    LOGIN,
    _seed_reader,
    _Sent,
    sent,
)

__all__ = ["sent"]

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
SWEEP_CONTRACT = NODES / "node_superseded_run_sweep_effect" / "contract.yaml"
CANCEL_CONTRACT = NODES / "node_superseded_run_cancel_effect" / "contract.yaml"
REPO = "OmniNode-ai/omnimarket"


def test_the_step_names_the_identity_of_the_node_it_starts() -> None:
    step = ModelGithubIdentityChoice.from_contract(SWEEP_CONTRACT)
    cancel = ModelGithubIdentityChoice.from_contract(CANCEL_CONTRACT)
    declared = yaml.safe_load(SWEEP_CONTRACT.read_text(encoding="utf-8"))["secrets"]

    assert step == cancel
    assert set(step.personal_operations) == {
        "cancel_run",
        "force_cancel_run",
        "rerun_run",
    }
    assert {
        step.app.app_id_secret,
        step.app.private_key_secret,
        step.app.installation_id_secret,
    } <= set(declared)


async def test_a_sweep_reads_on_the_reader_app_and_cancels_on_the_login(
    sent: _Sent,
) -> None:
    _seed_reader(SWEEP_CONTRACT)
    request = ModelSupersededRunSweepStepRequest(
        correlation_id=UUID("00000000-0000-4000-a000-0000000028b2"),
        tick=1,
        heads={REPO: (("omnimarket#1", "a" * 40),)},
    )

    result = await HandlerSupersededRunSweep(ModelONEXContainer()).sweep(request)

    assert {value for kind, value in sent.calls if kind == "read"} == {APP}
    assert {value for kind, value in sent.calls if kind == "cancel"} == {LOGIN}
    assert {row.outcome for row in result.outcomes} == {"cancelled"}
