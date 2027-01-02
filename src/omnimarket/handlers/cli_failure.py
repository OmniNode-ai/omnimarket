# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one way a customer onex CLI command fails (OMN-26620 amendment 25, AC167).

A failure shows one plain onex sentence from tui_design.yaml: what is wrong, then the fix. The raw
text behind it (an exception's message, an errno, a path inside it, another program's output) is
never shown; it is redacted and kept for support in ~/.onex/logs/onex.log with the time and the
command. A path onex names itself in a fix is shown from the home folder (~/.onex/...), never with
the person's home folder spelled out (amendment 26, item 2).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import click

LOG_NAME = "onex.log"


def say(name: str, **values: object) -> str:
    """The onex sentence called ``name`` in tui_design.yaml, with its values filled in."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    return tui_design().words[name].format(**values)


def shown_path(path: Path) -> str:
    """A path as a failure sentence may show it: from the home folder, else its name only."""
    home = Path.home()
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return path.name


def log_detail(command: str, detail: str, *, log_name: str = LOG_NAME) -> None:
    """Keep the raw text for support, redacted. A log that cannot be written is skipped:
    it never turns a plain failure into a crash."""
    if not detail:
        return
    from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.receipt_redaction import (
        redact,
    )

    try:
        path = Path.home() / ".onex" / "logs" / log_name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="backslashreplace") as handle:
            handle.write(
                f"{datetime.now(UTC).isoformat()} {command}\n{redact(detail)}\n"
            )
    except Exception:  # no home folder, a file in the way, a full disk: nothing is kept
        pass


def fail(name: str, *, command: str, detail: str = "", **values: object) -> NoReturn:
    """Log ``detail`` and stop the command with the onex sentence called ``name``."""
    log_detail(command, detail)
    raise click.ClickException(say(name, **values))


__all__ = ["LOG_NAME", "fail", "log_detail", "say", "shown_path"]
