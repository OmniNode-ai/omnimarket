# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25728: exactly one open pin update per consumer; older ones close as superseded.

The recorded case: omnimarket#7148 (a hand repin) and omnimarket#7277 (a hand
repin to omnibase-infra 0.38.91) were open at once beside the cascade's update.
#7148 is superseded by the cascade update; #7277 only once the cascade update
carries infra 0.38.91 or newer. Every refusal has a positive control.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_dev_tag_pin_mover_compute.handlers.handler_dev_tag_pin_supersede import (
    HandlerDevTagPinSupersede,
    version_key,
)
from omnimarket.nodes.node_dev_tag_pin_mover_compute.models import (
    EnumPinSupersedeVerdict,
    ModelOpenPinPr,
    ModelPinSupersedeRequest,
    ModelPinSupersedeResult,
)

pytestmark = pytest.mark.unit

HAND_7148 = ModelOpenPinPr(
    number=7148, head_ref="chore/repin-core", packages={"omnibase-core": "0.47.10"}
)
HAND_7277 = ModelOpenPinPr(
    number=7277,
    head_ref="chore/repin-infra",
    packages={"omnibase-infra": "0.38.91", "omnibase-core": "0.47.10"},
)


def _cascade(infra: str, core: str = "0.47.12") -> ModelOpenPinPr:
    return ModelOpenPinPr(
        number=7300,
        head_ref="bot/omn-21895-sibling-pin-train",
        packages={"omnibase-infra": infra, "omnibase-core": core},
    )


def _run(successor: ModelOpenPinPr, age: int | None = None) -> ModelPinSupersedeResult:
    return HandlerDevTagPinSupersede().handle(
        ModelPinSupersedeRequest(
            consumer="omnimarket",
            successor=successor,
            open_prs=(HAND_7148, HAND_7277, successor),
            newest_producer_tag_age_seconds=age,
        )
    )


def test_recorded_case_7148_closes_and_7277_waits_for_infra_0_38_91() -> None:
    result = _run(_cascade(infra="0.38.80"))
    assert [c.number for c in result.closes] == [7148]
    assert [(k.number, "0.38.91" in k.reason) for k in result.kept] == [(7277, True)]


def test_positive_control_7277_closes_once_the_cascade_carries_infra_0_38_91() -> None:
    result = _run(_cascade(infra="0.38.91"))
    assert [c.number for c in result.closes] == [7148, 7277]
    assert result.kept == ()


def test_newer_infra_than_0_38_91_also_closes_7277() -> None:
    result = _run(_cascade(infra="0.38.100"))
    assert {c.number for c in result.closes} == {7148, 7277}


def test_close_comment_names_the_successor() -> None:
    result = _run(_cascade(infra="0.38.91"))
    for close in result.closes:
        assert "#7300" in close.comment
        assert "Superseded by" in close.comment


def test_the_successor_is_never_closed() -> None:
    result = _run(_cascade(infra="0.38.91"))
    assert 7300 not in {c.number for c in result.closes}
    assert 7300 not in {k.number for k in result.kept}


def test_a_pin_update_that_pins_a_package_the_successor_lacks_stays_open() -> None:
    successor = ModelOpenPinPr(
        number=7300, head_ref="bot/x", packages={"omnibase-core": "0.47.12"}
    )
    result = _run(successor)
    assert [c.number for c in result.closes] == [7148]
    assert [k.number for k in result.kept] == [7277]


def test_held_while_a_producer_stack_is_still_landing() -> None:
    result = _run(_cascade(infra="0.38.91"), age=60)
    assert result.verdict is EnumPinSupersedeVerdict.HELD
    assert result.closes == ()


def test_positive_control_settled_stack_supersedes() -> None:
    result = _run(_cascade(infra="0.38.91"), age=3600)
    assert result.verdict is EnumPinSupersedeVerdict.SUPERSEDE
    assert len(result.closes) == 2


def test_nothing_open_besides_the_successor() -> None:
    successor = _cascade(infra="0.38.91")
    result = HandlerDevTagPinSupersede().handle(
        ModelPinSupersedeRequest(
            consumer="omnimarket", successor=successor, open_prs=(successor,)
        )
    )
    assert result.verdict is EnumPinSupersedeVerdict.NOTHING_OPEN


def test_version_key_orders_numerically_not_lexically() -> None:
    assert version_key("0.38.100") > version_key("0.38.91")
    assert "0.38.100" < "0.38.91"  # the lexical order a string compare would give
