# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A request whose own machine is not attached says so in the answer itself (OMN-27601 AC18)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.inference import local_byok_credential_adapter
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1
from tests.nodes.node_gateway_batch_pull_effect.fakes import Bus
from tests.unit.cli.test_cli_cloud_sign_in_omn27629 import _delegate
from tests.unit.delegation.test_away_machine_answer_says_so_omn27599 import (
    GOOD,
    MACHINE,
    PROVIDER_MODEL,
    _away_bus,
    _run_chain,
    _tenant_overlays,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

__all__ = ["_tenant_overlays"]

# The class under test delivers the answer without its section marker.
ANSWER = GOOD.removeprefix("### ANSWER\n")
NOT_REACHABLE = "was not reachable"


async def test_answer_says_the_machine_was_not_reachable_and_which_model_answered() -> (
    None
):
    terminal, receipt = await _run_chain(await _away_bus(), T1)
    for answer in (terminal["content"], receipt.result_content):
        assert answer.startswith(ANSWER)
        said = answer.removeprefix(ANSWER)
        assert repr(MACHINE) in said
        assert NOT_REACHABLE in said
        assert PROVIDER_MODEL in said


async def test_an_answer_read_by_a_program_is_not_added_to() -> None:
    terminal, receipt = await _run_chain(
        await _away_bus(), T1, response_format={"type": "json_object"}
    )
    assert terminal["content"] == ANSWER
    assert receipt.own_machine_away is not None


async def test_no_machine_leaves_the_answer_as_the_model_gave_it() -> None:
    terminal, _ = await _run_chain(await Bus().start(), T1)
    assert terminal["content"] == ANSWER


def test_a_customer_who_chose_only_own_models_gets_a_named_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Held before this change: the onex client refuses, so no provider answers."""
    store = tmp_path / "state" / "delegation.sqlite"
    monkeypatch.setattr(
        local_byok_credential_adapter, "default_evidence_db_path", lambda: store
    )
    write_model_scope("local")
    result, made = _delegate(tmp_path)
    assert result.exit_code != 0
    assert not made
    assert "Only your own models may get a task" in result.output
