# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Counts agree in number (OMN-26620): seen "1 providers" and "1 models".

Failure modes:
  CA1  Config says "1 providers" or "1 models".
  CA2  another counted sentence says "1 <plural>".
  CA3  a new counted sentence is added with no singular form.
  CA4  two or more of a thing is said as one.
"""

from __future__ import annotations

import re

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_shell, cli_tui
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    LOCAL_URL,
    QWEN,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    selection,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: A count of one followed by a plural noun, however it is separated.
ONE_PLURAL = re.compile(
    r"(?<![\d.,$])1 (?:of 1 )?(providers|models|tasks|runs|checks|problems)\b"
)

#: Every sentence of the words table that is filled with one count.
COUNTED = (
    "nav_providers",
    "nav_models",
    "config_models",
    "deleg_tasks_handled",
    "dash_tasks",
    "dash_tasks_short",
    "models_available",
    "title_models",
    "models_found",
    "summary_models",
)


def _one_model() -> object:
    only = model_entry(QWEN, provider="local", url=LOCAL_URL)
    return selection().model_copy(update={"entries": (only,)})


async def test_config_says_one_provider_and_one_model() -> None:
    """CA1: where the counts are read now there is no sidebar."""
    the_app = app(chosen=_one_model)  # type: ignore[arg-type]
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        shown = screen_text(the_app)
        assert "1 model" in shown, shown
        assert not ONE_PLURAL.search(shown), ONE_PLURAL.search(shown)


@pytest.mark.parametrize("page", ["config", "model", "delegation", "dashboard"])
async def test_no_page_says_one_of_a_plural(page: str) -> None:
    """CA2."""
    the_app = app(chosen=_one_model)  # type: ignore[arg-type]
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, page)
        found = ONE_PLURAL.search(screen_text(the_app))
        assert found is None, found


@pytest.mark.parametrize("name", COUNTED)
def test_each_counted_sentence_agrees(name: str) -> None:
    """CA2, CA4."""
    for say in (cli_tui._say, cli_shell.say):
        single = say(name, count=1)
        several = say(name, count=3)
        assert not ONE_PLURAL.search(single), single
        assert re.search(r"\b1 (provider|model|task)\b", single), single
        assert re.search(r"\b3 (providers|models|tasks)\b", several), several


def test_no_counted_sentence_lacks_a_singular() -> None:
    """CA3."""
    words = tui_design().words
    plural = re.compile(r"\{count\} (providers|models|tasks|runs|checks)\b")
    missing = [
        name
        for name, sentence in words.items()
        if plural.search(sentence) and f"{name}_one" not in words
    ]
    assert not missing, missing


def test_doctor_says_one_needs_attention() -> None:
    """CA2: and "need" for more than one."""
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 25): the page counts its
    # rows, and only the checks delegation needs (Docker is listed apart).
    check = {"name": "Python version", "status": "unhealthy", "message": "too old"}
    for failed, words in ((1, "1 needs attention"), (2, "2 need attention")):
        report = {"total": 2, "passed": 0, "failed": failed, "checks": [check] * failed}
        shown = render_doctor_page(report)[0]
        assert words in shown, shown


def test_the_model_table_line_agrees() -> None:
    """CA2: "1 of 1 model"."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import bar_line

    one_of_one = bar_line(shown=1, total=1, filter="All", sort="Name")
    assert "1 of 1 model " in one_of_one, one_of_one
    several = bar_line(shown=1, total=4, filter="All", sort="Name")
    assert "1 of 4 models " in several, several


@pytest.mark.parametrize(("total", "words"), [(1, "of 1 run"), (2, "of 2 runs")])
def test_metering_text_agrees(total: int, words: str) -> None:
    """CA2: the CLI report."""
    from omnimarket.cli.cli_metering import _runs

    assert f"of {_runs(total)}" == words
