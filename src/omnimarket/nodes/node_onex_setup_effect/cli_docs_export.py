"""What the onex docs show, exported from onex's own design (OMN-26768 Amendment B8).

The website reads ``onex_docs.json`` (live from the release's tag, or its own
copy) so its command list, key lists, page names and Changelog are onex's own
(Amendment B9). After a change to ``tui_design.yaml``, regenerate it:

    python -m omnimarket.nodes.node_onex_setup_effect.cli_docs_export <onex version>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

#: The committed export the website copies.
DOCS_EXPORT = Path(__file__).resolve().parent / "onex_docs.json"


def _sentence(words: str) -> str:
    """A short hint as a sentence: capital first letter, full stop."""
    words = words.strip()
    return f"{words[:1].upper()}{words[1:]}." if words else ""


def docs_export(version: str) -> dict[str, object]:
    """The commands of the / menu, the page names, every ? key list and the release notes."""
    design = tui_design()
    helps = {shortcut.path: shortcut.help for shortcut in design.shortcuts}
    commands = [
        {
            "name": "/" + " ".join(path),
            "hint": design.palette.hints.get(path[0], ""),
            "text": helps.get(path) or _sentence(design.palette.hints.get(path[0], "")),
        }
        for path in design.customer_commands
    ]
    pages = [
        design.words.get(f"nav_{getattr(tab.id, 'value', tab.id)}", tab.label)
        for tab in design.tabs
    ]
    keys = [
        {"title": group.title, "rows": [{"key": k, "does": d} for k, d in group.rows]}
        for group in (*design.keys, design.picker_keys)
    ]
    return {
        "schema_version": 1,
        "onex_version": version,
        "commands": commands,
        "pages": pages,
        "keys": keys,
        # B9: the release notes, so the docs Changelog has no text of its own.
        "changelog": [
            {"version": e.version, "summary": e.summary, "changes": list(e.changes)}
            for e in design.changelog
        ],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: cli_docs_export <onex version>\n")
        return 2
    text = json.dumps(docs_export(argv[0]), indent=2, ensure_ascii=False) + "\n"
    DOCS_EXPORT.write_text(text, encoding="utf-8")
    sys.stdout.write(f"wrote {DOCS_EXPORT}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
