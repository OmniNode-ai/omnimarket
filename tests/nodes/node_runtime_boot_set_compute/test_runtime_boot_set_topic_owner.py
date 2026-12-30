# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A command topic boots with one named owner (OMN-27660).

Two attached contracts that both own a command topic read FAIL and name both owners. A contract that only records the
topic (a passive recorder, declared in the catalog entry's ``passive_topics``) is not an owner: the verdict names the
one owner and the boot log line says so.
"""

from __future__ import annotations

import pytest

from omnimarket.models.model_runtime_boot_set import (
    ModelBootCatalogEntry,
    ModelBootObservation,
    ModelBootSetDeclaration,
    ModelRuntimeBootSetRequest,
)
from omnimarket.nodes.node_runtime_boot_set_compute.handlers.handler_runtime_boot_set import (
    HandlerRuntimeBootSet,
)

pytestmark = pytest.mark.unit

TOPIC = "fixture.cmd.shared-command.v1"
OWNER = "node_fixture_owner"
OTHER = "node_fixture_other"


def _request(
    other: ModelBootCatalogEntry,
) -> ModelRuntimeBootSetRequest:
    names = (OWNER, OTHER)
    return ModelRuntimeBootSetRequest(
        correlation_id="owner-chain",
        deployment="dev",
        declaration=ModelBootSetDeclaration(deployment="dev", contracts=names),
        catalog=(
            ModelBootCatalogEntry(contract=OWNER, subscribe_topics=(TOPIC,)),
            other,
        ),
        observation=ModelBootObservation(
            attached_contracts=names, subscribed_topics=(TOPIC,)
        ),
    )


def test_two_owners_of_one_command_topic_read_fail_and_name_both() -> None:
    verdict = HandlerRuntimeBootSet().handle(
        _request(ModelBootCatalogEntry(contract=OTHER, subscribe_topics=(TOPIC,)))
    )
    assert verdict.status == "FAIL"
    assert verdict.rules == ("TOPIC_HAS_MANY_OWNERS",)
    assert OWNER in verdict.detail
    assert OTHER in verdict.detail
    assert TOPIC in verdict.detail


def test_a_passive_recorder_is_not_an_owner_and_the_boot_names_one_owner() -> None:
    verdict = HandlerRuntimeBootSet().handle(
        _request(ModelBootCatalogEntry(contract=OTHER, passive_topics=(TOPIC,)))
    )
    assert verdict.status == "PASS"
    assert verdict.topic_owners == {TOPIC: OWNER}
    assert f"{TOPIC}={OWNER}" in verdict.detail
