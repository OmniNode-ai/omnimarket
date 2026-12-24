# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review prompt lists who calls each name a diff changes (OMN-21054 AC4).

The end-to-end case reads the recorded Enola example through node_enola_graph_effect and
passes that result, as data, to the prompt builder handler.
"""

from __future__ import annotations

import asyncio
import difflib
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.model_enola_graph_result import (
    ModelEnolaCallers,
    ModelEnolaCallSite,
    ModelEnolaGraphResult,
)
from omnimarket.nodes.node_review_prompt_builder_compute.handlers.handler_prompt_builder_compute import (
    HandlerPromptBuilderCompute,
    caller_listing_limits,
)
from omnimarket.nodes.node_review_prompt_builder_compute.models.model_review_prompt_builder import (
    ModelReviewPromptBuilderRequest,
)
from tests.test_node_enola_graph_effect import FIXTURES, _read, settings

__all__ = ["settings"]

pytestmark = pytest.mark.unit

HEADING = "## Callers outside this diff"


def _prompt(
    diff: str,
    reading: ModelEnolaGraphResult | None,
    window: int = 100_000,
    template: str = "adversarial_reviewer_pr",
) -> str:
    request = ModelReviewPromptBuilderRequest(
        correlation_id=uuid4(),
        prompt_template_id=template,
        context_content=diff,
        model_context_window=window,
        changed_name_reading=reading,
    )
    output = asyncio.run(HandlerPromptBuilderCompute().handle(request))
    assert output.result is not None
    return str(output.result.user_prompt)


def _section(prompt: str) -> str:
    assert HEADING in prompt
    return prompt.split(HEADING, 1)[1]


def _diff(path: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        f"a/{path}",
        f"b/{path}",
        lineterm="",
    )
    return "\n".join(lines) + "\n"


def _example_diff() -> str:
    shop = yaml.safe_load((FIXTURES / "shop.yaml").read_text(encoding="utf-8"))
    return "".join(
        _diff(path, text, shop["head"][path]) for path, text in shop["base"].items()
    )


def _reading(*callers: ModelEnolaCallers, **fields: object) -> ModelEnolaGraphResult:
    return ModelEnolaGraphResult.model_validate(
        {
            "correlation_id": "c-1",
            "status": "completed",
            "repo": "shop",
            "sha": "a" * 40,
            "base_sha": "b" * 40,
            "callers": callers,
            **fields,
        }
    )


def _entry(
    name: str, path: str = "src/shop/a.py", sites: int = 1, **fields: object
) -> ModelEnolaCallers:
    found = tuple(
        ModelEnolaCallSite(path="src/shop/b.py", line=n + 1, caller=f"shop.b.f{n}")
        for n in range(sites)
    )
    return ModelEnolaCallers.model_validate(
        {
            "symbol": f"shop.a.{name}",
            "path": path,
            "line": 1,
            "end_line": 2,
            "change": "changed",
            "sites": found,
            "total": sites,
            **fields,
        }
    )


ONE_CHANGE = _diff(
    "src/shop/a.py", "def f():\n    return 1\n", "def f():\n    return 2\n"
)


def test_callers_outside_the_diff_come_from_a_graph_reading(
    settings: object,
) -> None:
    reading = _read(settings, base="base")  # type: ignore[arg-type]
    assert reading.status == "completed", reading.reason
    section = _section(_prompt(_example_diff(), reading))
    assert "`src/shop/prices.Price.total` (src/shop/prices.py, changed)" in section
    assert "src/shop/bill.py:5 in src/shop/bill.bill" in section
    assert "src/shop/bill.py:9 in src/shop/bill.receipt" in section
    # This caller is inside the diff, so the reviewer already sees it.
    assert "handler_price.py:6 in" not in section


@pytest.mark.parametrize(
    ("reading", "said"),
    [
        (None, "no code graph reading was passed in"),
        (_reading(status="failed", reason="timed out"), "failed: timed out"),
        (_reading(base_sha=None), "had no base commit"),
    ],
)
def test_a_missing_reading_is_said(
    reading: ModelEnolaGraphResult | None, said: str
) -> None:
    section = _section(_prompt(ONE_CHANGE, reading))
    assert "No reading is available" in section
    assert said in section


def test_a_name_the_reading_does_not_hold_is_unknown() -> None:
    section = _section(_prompt(ONE_CHANGE, _reading()))
    assert "`f` (src/shop/a.py): unknown" in section


def test_a_name_with_no_caller_is_not_called_unknown() -> None:
    section = _section(_prompt(ONE_CHANGE, _reading(_entry("f", sites=0))))
    assert "shows no caller outside the diff" in section
    assert "unknown" not in section


def test_a_change_deep_in_a_method_names_the_method_not_its_class() -> None:
    before = (
        "class C:\n    def m(self):\n" + "        x = 1\n" * 8 + "        return 1\n"
    )
    diff = _diff("src/shop/a.py", before, before.replace("return 1", "return 2"))
    reading = _reading(
        _entry("C", end_line=11),
        _entry("C.m", line=2, end_line=11),
    )
    section = _section(_prompt(diff, reading))
    assert "`shop.a.C.m`" in section
    assert "`shop.a.C`" not in section


def test_a_removed_name_lists_its_callers() -> None:
    diff = _diff("src/shop/a.py", "def gone():\n    return 1\n", "")
    reading = _reading(_entry("gone", change="removed"))
    section = _section(_prompt(diff, reading))
    assert "`shop.a.gone` (src/shop/a.py, removed)" in section
    assert "src/shop/b.py:1 in shop.b.f0" in section


def test_the_list_is_capped_and_says_how_many_were_left_out() -> None:
    limits = caller_listing_limits()
    over = limits.max_callers_per_name + 3
    section = _section(
        _prompt(ONE_CHANGE, _reading(_entry("f", sites=over, total=over + 5)))
    )
    assert section.count("  - src/shop/b.py:") == limits.max_callers_per_name
    assert "3 more not shown here" in section
    assert "5 more call sites were cut from the reading" in section

    many = limits.max_names + 2
    before = "".join(f"def f{n}():\n    return 1\n" for n in range(many))
    diff = _diff("src/shop/a.py", before, before.replace("return 1", "return 2"))
    section = _section(_prompt(diff, _reading()))
    assert section.count("unknown, the reading") == limits.max_names
    assert "2 more changed names not listed" in section


def test_a_small_window_cuts_the_list_and_keeps_the_diff() -> None:
    reading = _reading(_entry("f", sites=10))
    prompt = _prompt(ONE_CHANGE, reading, window=2900)
    assert "+    return 2" in prompt
    assert "list cut to fit" in prompt


def test_a_plan_review_has_no_caller_section() -> None:
    prompt = _prompt("a plan", None, template="adversarial_reviewer_plan")
    assert HEADING not in prompt
