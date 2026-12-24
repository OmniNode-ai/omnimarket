# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The internal names the onex TUI compares and passes around (OMN-26620 AC157).

These are identifiers, not customer words: the state a switch reports ("on",
"off"), a step's state ("done", "running"), a Docker container's state, the
program's own name as a folder or a command name, and the command word "first"
in ``onex models first``. Anything a person reads comes from
``tui_design().words``; the status-word scan in test_model_catalog keeps the
two lists from becoming one by accident, so a name that happens to read like a
word lives here, not in the files of the onex TUI.
"""

from __future__ import annotations

import re
from typing import Final, Literal

#: Internal names a customer never reads on the Delegation page or from
#: `onex delegation` (operator 2026-12-06: "just write plugin as we are
#: using onex plugin"): a sentence naming one is said in plain words.
INTERNAL_WORDS: Final = re.compile(
    r"(?i)\bhooks?\b|\bdeveloper\b|\bskills?\b|POST_SKILL|ENFORCER|HOOKS_MASK|\bmask\b"
)

#: A switch's state, as ``onex delegation status`` and the hook read report it.
STATE_ON: Final = "on"
STATE_OFF: Final = "off"

#: Claude Code delegation as `onex delegation status` read it; "unknown" when
#: the read failed (review 2026-11-15).
DelegationState = Literal["off", "hook", "unknown"]

#: A running task's or a step's state.
STATE_DONE: Final = "done"
STATE_RUNNING: Final = "running"

#: A Docker container that is coming up (the other states are written where used).
DOCKER_STARTING: Final = "starting"

#: The program's own name: the folder under ``~/.config`` and the name its
#: command tree answers to.
PROGRAM: Final = "onex"

#: The sub-command of ``onex models`` that picks the model tried first.
MODELS_FIRST: Final = "first"

#: The hyphen: a prefix joined to a name, a minus sign, a spinner frame.
DASH: Final = "-"

__all__ = [
    "DASH",
    "DOCKER_STARTING",
    "MODELS_FIRST",
    "PROGRAM",
    "STATE_DONE",
    "STATE_OFF",
    "STATE_ON",
    "STATE_RUNNING",
    "DelegationState",
]
