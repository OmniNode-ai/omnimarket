# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place the onex TUI takes what its terminal hands the process (OMN-26620 AC203).

Whether it runs over ssh, which colours the terminal shows, and one switch of the locked
core that onex sets for a moment: none of these is a node setting, so node packages call
these functions and never read the process environment themselves.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager

__all__ = ["over_ssh", "switched_on", "terminal_environment"]


def terminal_environment() -> MutableMapping[str, str]:
    """What the terminal gave this process; a change reaches everything it starts."""
    return os.environ


def over_ssh() -> bool:
    """Whether the terminal belongs to another computer: no browser opens here."""
    return any(
        os.environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    )


@contextmanager
def switched_on(name: str) -> Iterator[None]:
    """``name`` is "1" inside the ``with`` block, and afterwards what it was before."""
    previous = os.environ.get(name)
    os.environ[name] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous
