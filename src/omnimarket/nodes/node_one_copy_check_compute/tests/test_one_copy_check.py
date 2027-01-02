# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure one-copy check (OMN-24558). Each failing example has its corrected control beside it."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from omnimarket.handlers.handler_one_copy_check import HandlerOneCopyCheck
from omnimarket.models.model_one_copy_check import (
    ModelBehaviour,
    ModelOneCopyCheckRequest,
    ModelOneCopyCheckResult,
    ModelReferrer,
)

pytestmark = pytest.mark.unit

AS_OF = datetime(2026, 11, 15, 12, 0, 0, tzinfo=UTC)
FIELDS: dict[str, object] = {
    "behaviours": [
        {
            "name": "lab_fill",
            "fix_landed_in": "market_copy",
            "implementations": [
                {"id": "tick_copy", "markers": ["pkg_a.nodes.node_fill"]},
                {"id": "market_copy", "markers": ["pkg_b.nodes.node_fill"]},
                {"id": "idle_copy", "markers": ["pkg_c.nodes.node_fill"]},
            ],
        }
    ],
    "resources": [
        {
            "name": "host_venv",
            "write_markers": ["uv pip install"],
            "lock_markers": ["staging-lock-acquire"],
        }
    ],
}
UNIT_REFERRER = ModelReferrer(
    id="unit:fill-tick", kind="unit", text="python -m pkg_b.nodes.node_fill.tick"
)
TICK_REFERRER = ModelReferrer(
    id="tick:throughput",
    kind="tick",
    text='importlib.import_module("pkg_a.nodes.node_fill.handler")',
)


def _decide(referrers: list[ModelReferrer]) -> ModelOneCopyCheckResult:
    return HandlerOneCopyCheck().handle(
        ModelOneCopyCheckRequest.model_validate(
            {**FIELDS, "as_of": AS_OF, "referrers": referrers}
        )
    )


# ---------------------------------------------------------------------------------------------------- behaviour
def test_unit_and_tick_running_two_copies_is_a_violation() -> None:
    # The failing control every later test corrects: both copies are run and idle_copy runs for nobody.
    result = _decide([UNIT_REFERRER, TICK_REFERRER])

    assert result.ok is False
    assert [finding.code for finding in result.findings] == ["multiple_live"]
    finding = result.findings[0]
    assert "tick_copy" in finding.detail
    assert "market_copy" in finding.detail
    assert result.behaviours[0].unreferenced == ("idle_copy",)


def test_the_tick_that_runs_no_copy_leaves_market_copy_the_only_live_one() -> None:
    # Control for the multiple_live test above: the same read with the tick's import corrected.
    quiet_tick = ModelReferrer(
        id="tick:throughput", kind="tick", text='print("throughput")'
    )

    result = _decide([UNIT_REFERRER, quiet_tick])

    assert result.ok is True
    assert result.findings == ()
    assert tuple(live.id for live in result.behaviours[0].live) == ("market_copy",)
    assert result.behaviours[0].unreferenced == ("idle_copy", "tick_copy")


def test_only_the_tick_running_the_copy_the_fix_is_not_in_is_fix_not_live() -> None:
    result = _decide([TICK_REFERRER])

    assert {finding.code for finding in result.findings} == {"fix_not_live"}
    assert tuple(live.id for live in result.behaviours[0].live) == ("tick_copy",)


def test_referrers_that_name_no_copy_are_none_live() -> None:
    quiet_unit = ModelReferrer(
        id="unit:fill-tick", kind="unit", text="python -m pkg_b.cli"
    )
    quiet_tick = ModelReferrer(
        id="tick:throughput", kind="tick", text='print("throughput")'
    )

    result = _decide([quiet_unit, quiet_tick])

    assert result.ok is False
    assert {"none_live"} <= {finding.code for finding in result.findings}
    assert result.behaviours[0].live == ()


def test_a_source_referrer_is_not_a_running_kind_so_it_makes_nothing_live() -> None:
    source = ModelReferrer(
        id="source:reconcile", kind="source", text="run pkg_a.nodes.node_fill.handler"
    )

    result = _decide([source])

    assert result.behaviours[0].live == ()
    assert {"none_live"} <= {finding.code for finding in result.findings}


# ---------------------------------------------------------------------------------------------------- resource
def test_a_writer_that_takes_no_lock_marker_is_a_finding() -> None:
    writer = ModelReferrer(
        id="writer:x", kind="source", text="uv pip install --python x"
    )

    result = _decide([UNIT_REFERRER, writer])

    assert result.ok is False
    assert "writer_without_lock" in {finding.code for finding in result.findings}
    assert result.resources[0].writers == ("writer:x",)
    assert result.resources[0].writers_without_lock == ("writer:x",)


def test_the_same_writer_holding_the_lock_marker_is_clean() -> None:
    # Only the resource part varies: the behaviour is decided by the corrected unit referrer alone.
    writer = ModelReferrer(
        id="writer:x",
        kind="source",
        text="uv pip install --python x\nstaging-lock-acquire\n",
    )

    result = _decide([UNIT_REFERRER, writer])

    assert result.ok is True
    assert result.findings == ()
    assert result.resources[0].writers == ("writer:x",)
    assert result.resources[0].writers_without_lock == ()


def test_a_write_marker_on_a_comment_line_is_not_a_writer() -> None:
    writer = ModelReferrer(
        id="writer:x",
        kind="source",
        text="# uv pip install --python x",
        comment_prefixes=("#",),
    )

    result = _decide([UNIT_REFERRER, writer])

    assert result.ok is True
    assert result.resources[0].writers == ()
    assert result.resources[0].writers_without_lock == ()


# ------------------------------------------------------------------------------------------------------ pure
def test_decide_one_copy_is_deterministic_in_referrer_order() -> None:
    forward = _decide([UNIT_REFERRER, TICK_REFERRER])
    backward = _decide([TICK_REFERRER, UNIT_REFERRER])

    assert forward == backward
    assert [finding.code for finding in forward.findings] == [
        finding.code for finding in backward.findings
    ]


def test_a_lock_marker_on_a_comment_line_takes_no_lock() -> None:
    writer = ModelReferrer(
        id="writer:x",
        kind="source",
        text="# staging-lock-acquire\nuv pip install --python x\n",
        comment_prefixes=("#",),
    )

    result = _decide([UNIT_REFERRER, writer])

    assert [finding.code for finding in result.findings] == ["writer_without_lock"]


def test_an_import_named_only_in_a_comment_makes_no_copy_live() -> None:
    note = "# moved off pkg_a.nodes.node_fill\n"
    commented = ModelReferrer(
        id="tick:throughput", kind="tick", text=note, comment_prefixes=("#",)
    )

    assert _decide([UNIT_REFERRER, commented]).ok is True
    # Control: the same line where no prefix marks it a comment is a live reference.
    bare = commented.model_copy(update={"comment_prefixes": ()})
    assert _decide([UNIT_REFERRER, bare]).ok is False


def test_a_fix_landed_in_that_is_not_an_implementation_id_refuses() -> None:
    with pytest.raises(ValidationError, match="fix_landed_in"):
        ModelBehaviour.model_validate(
            {
                "name": "lab_fill",
                "fix_landed_in": "ghost_copy",
                "implementations": [{"id": "tick_copy", "markers": ["a.b"]}],
            }
        )
