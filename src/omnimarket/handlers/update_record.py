# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What onex keeps about its updates from one run to the next (OMN-26620 AC231, AC234).

One small file, ~/.onex/update_check.json: when onex last looked for a new version, how fast
the last load was, and what a person chose about updates. Without the file, or with one that
cannot be read, nothing is known and nothing is claimed. Each function is told which folder
~/.onex is.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Literal, get_args

__all__ = ["NEVER", "Choice", "chosen", "keep", "kept"]

_NAME = "update_check.json"
#: The TUI writes from more than one thread, and each keeps what the other wrote.
_ONE_AT_A_TIME = threading.Lock()

#: What onex does about new versions: say so once a day, load them while the person works, or
#: never look for one by itself.
Choice = Literal["tell", "load", "off"]
NEVER: Choice = "off"


def kept(folder: Path) -> dict[str, object]:
    """All that is known; empty when there is nothing, or nothing that can be read."""
    try:
        told = json.loads((folder / _NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return told if isinstance(told, dict) else {}


def keep(folder: Path, **values: object) -> bool:
    """Write these values and leave the others as they are. False where the file cannot be
    written: onex goes on without it."""
    record = folder / _NAME
    half = record.with_name(f"{_NAME}.{os.getpid()}")
    try:
        with _ONE_AT_A_TIME:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            told = json.dumps({**kept(folder), **values})
            half.write_text(told + "\n", encoding="utf-8")
            half.replace(record)
    except OSError:
        return False
    return True


def chosen(folder: Path) -> Choice | None:
    """What a person chose about new versions. None as long as nobody has, and where the
    answer cannot be read: it is never taken for a yes."""
    said = kept(folder).get("updates")
    known: tuple[Choice, ...] = get_args(Choice)
    return next((choice for choice in known if choice == said), None)
