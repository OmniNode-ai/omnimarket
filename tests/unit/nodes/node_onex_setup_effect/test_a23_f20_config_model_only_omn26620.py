# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620, operator ruling 2026-12-06: "/config only everywhere" and "/model only".

In the onex TUI, /config opens the Providers page and /model opens the Models
page. /providers and /models are not commands: not in the / menu, not accepted
when typed, and not named as a command in any word onex shows (the TUI words in
tui_design.yaml, the onex CLI's failure and help words, the docs export).

Failure modes this catches:
  R1  the / menu lists /providers or /models, or no longer lists /config or /model.
  R2  typed /providers or /models opens a page (directly, through an alias, or by
      the menu completing it to another command) or runs an onex CLI command.
  R3  a customer-visible word names /providers or /models as a command (a hint
      such as "(/providers)", a tip, the changelog or the docs export).
A provider's URL path such as ``/v1/models`` is not a command and is not counted.
"""

from __future__ import annotations

import io
import json
import re
import tokenize
from pathlib import Path

import pytest
import yaml
from textual.widgets import OptionList

import omnimarket
from omnimarket.nodes.node_onex_setup_effect.cli_docs_export import DOCS_EXPORT
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    start,
)

pytestmark = pytest.mark.unit

SRC = Path(omnimarket.__file__).resolve().parent
SETUP = SRC / "nodes" / "node_onex_setup_effect"
#: "/providers" or "/models" as a command: not the tail of a URL path.
GONE = re.compile(r"(?<![\w.}/>-])/(providers|models)\b(?!/)")
#: Every file whose strings onex shows a customer.
WORDS_YAML = (SETUP / "tui_design.yaml",)
WORDS_PY = (
    SETUP / "cli_task_failure.py",
    SETUP / "cli_delegation.py",
    SETUP / "doctor_page.py",
    SRC / "handlers" / "model_failure_words.py",
    SRC / "handlers" / "handler_model_keys.py",
    SRC / "cli" / "cli_secret.py",
)


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _py_strings(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    return [
        tok.string
        for tok in tokenize.generate_tokens(io.StringIO(text).readline)
        if tok.type == tokenize.STRING
    ]


def _menu(the_app: OnexTui) -> list[str]:
    options = the_app.screen.query_one("#palette", OptionList).options
    return [
        next(w for w in str(o.prompt).split() if w.startswith("/")) for o in options
    ]


async def test_r1_the_menu_lists_config_and_model_and_neither_old_name() -> None:
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await pilot.press("slash")
        listed = _menu(the_app)
        assert "/config" in listed, listed
        assert "/model" in listed, listed
        assert "/providers" not in listed, listed
        assert "/models" not in listed, listed
    design = tui_design()
    names = {
        *(s.path for s in design.shortcuts),
        *design.customer_commands,
        *((a,) for a in design.aliases),
    }
    assert ("providers",) not in names, names
    assert ("models",) not in names, names


@pytest.mark.parametrize("typed", ["providers", "models"])
async def test_r2_a_typed_old_name_opens_nothing_and_runs_nothing(typed: str) -> None:
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        home = type(the_app.screen).__name__
        before = list(backend.calls)
        await command(pilot, typed)
        assert type(the_app.screen).__name__ == home, type(the_app.screen)
        assert backend.calls[len(before) :] == [], backend.calls[len(before) :]


def test_r3_no_customer_word_names_an_old_command() -> None:
    found = [
        (path.name, s)
        for path in WORDS_YAML
        for s in _strings(yaml.safe_load(path.read_text(encoding="utf-8")))
        if GONE.search(s)
    ]
    found += [
        (path.name, s) for path in WORDS_PY for s in _py_strings(path) if GONE.search(s)
    ]
    docs = json.loads(DOCS_EXPORT.read_text(encoding="utf-8"))
    found += [("onex_docs.json", s) for s in _strings(docs) if GONE.search(s)]
    assert found == [], found
    assert {"/config", "/model"} <= {c["name"] for c in docs["commands"]}, docs[
        "commands"
    ]
