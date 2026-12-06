"""The docs read onex's own commands and keys (OMN-26768 Amendment B8, 2026-12-06).

Failure modes this file catches:
  D1  a key or command changes in tui_design.yaml and the committed export the
      website copies is not regenerated, so the docs drift from onex;
  D2  the export lists a command the / menu does not, or misses or reorders one.
"""

from __future__ import annotations

import json

from omnimarket.nodes.node_onex_setup_effect.cli_docs_export import (
    DOCS_EXPORT,
    docs_export,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)


def test_the_committed_export_matches_onex() -> None:
    """D1: regenerate with `python -m omnimarket.nodes.node_onex_setup_effect.
    cli_docs_export <onex version>` when this fails."""
    committed = json.loads(DOCS_EXPORT.read_text(encoding="utf-8"))
    assert committed == docs_export(str(committed["onex_version"]))


def test_the_export_lists_exactly_the_menu() -> None:
    """D2: the docs' command list is the / menu, in its order."""
    names = [c["name"] for c in docs_export("0")["commands"]]
    menu = ["/" + " ".join(path) for path in tui_design().customer_commands]
    assert names == menu, names
