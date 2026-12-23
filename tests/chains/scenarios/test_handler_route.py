# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runner takes the handler the contract routes the input's topic to (OMN-28227 AC3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.models.errors.model_onex_error import ModelOnexError

from tests.chains.scenarios.fixture_contracts import (
    CLOSED,
    IN,
    OPENED,
    OTHER_IN,
    UNCLAIMED_IN,
    case,
    event,
    node,
    route,
    verdict,
)

pytestmark = pytest.mark.unit

_ROUTES = [route("HandlerOpened", IN), route("HandlerClosed", OTHER_IN)]


async def test_each_input_topic_runs_the_handler_routed_to_it(tmp_path: Path) -> None:
    cases = (
        case(event(OPENED), name="open"),
        case(event(CLOSED, number=7), name="close", topic=OTHER_IN),
    )
    subject = node(
        tmp_path,
        [_ROUTES[0], _ROUTES[1]],
        cases,
    )
    assert await verdict(subject, name="open") is None
    run = await subject.run(cases[1])
    assert [e.payload for e in run.events] == [{"number": 7}]


async def test_a_topic_no_handler_claims_is_refused(tmp_path: Path) -> None:
    subject = node(tmp_path, _ROUTES, (case(event(OPENED), topic=UNCLAIMED_IN),))
    with pytest.raises(ModelOnexError, match="no handler"):
        await verdict(subject)


async def test_a_topic_two_handlers_claim_is_refused(tmp_path: Path) -> None:
    routes = [route("HandlerOpened", IN), route("HandlerClosed", IN)]
    subject = node(tmp_path, routes, (case(event(OPENED)),))
    with pytest.raises(ModelOnexError, match="more than one handler"):
        await verdict(subject)


async def test_one_handler_listed_twice_for_a_topic_is_one_claim(
    tmp_path: Path,
) -> None:
    routes = [route("HandlerOpened", IN), route("HandlerOpened", IN)]
    subject = node(tmp_path, routes, (case(event(OPENED)),))
    assert await verdict(subject) is None


async def test_a_sole_handler_with_no_topic_claims_the_subscribed_topics(
    tmp_path: Path,
) -> None:
    subject = node(tmp_path, [route("HandlerOpened", None)], (case(event(OPENED)),))
    assert await verdict(subject) is None


async def test_two_handlers_with_no_topic_both_claim_and_are_refused(
    tmp_path: Path,
) -> None:
    routes = [route("HandlerOpened", None), route("HandlerClosed", None)]
    subject = node(tmp_path, routes, (case(event(OPENED)),))
    with pytest.raises(ModelOnexError, match="more than one handler"):
        await verdict(subject)
