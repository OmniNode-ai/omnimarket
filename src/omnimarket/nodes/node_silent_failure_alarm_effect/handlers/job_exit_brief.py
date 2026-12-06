# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-exit brief goes through the lane-brief assembly the other brief writers use (OMN-18603).

``prepare_brief(send, parent, brief_path)`` is the sibling repository's one helper: it completes the brief with the rules
block, the ticket's text and a section 3a, writes it to ``brief_path`` and runs ``lane_brief.py check`` on the file. It
answers None when the check passed, else the reasons. This module only finds it; the alarm's plain-text brief was refused by
onex-remote-lane with REMOTE-LANE-BRIEF-UNCHECKED, and 88 episodes sat open with no lane sent.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

BriefPreparer = Callable[[Mapping[str, Any], str | None, Path], str | None]

ASSEMBLY_MODULE = "omniclaude_internal.nodes.node_idle_slot_fill_effect.handler"
ASSEMBLY_HOME_ENV = "OMNICLAUDE_INTERNAL_SRC"
UNAVAILABLE = "lane-brief assembly unavailable"


def default_brief_preparer(
    send: Mapping[str, Any], parent: str | None, brief_path: Path
) -> str | None:
    """Run the sibling repository's ``prepare_brief``; a reason (never a raise) when it cannot be found."""
    try:
        module = _load()
    except ImportError as exc:
        return f"{UNAVAILABLE}: {exc}"
    prepare: BriefPreparer = module.prepare_brief
    return prepare(send, parent, brief_path)


def _load() -> Any:
    try:
        return importlib.import_module(ASSEMBLY_MODULE)
    except ImportError:
        src = os.environ.get(ASSEMBLY_HOME_ENV, "")
        if not src or not Path(src).is_dir():
            raise ImportError(
                f"{ASSEMBLY_MODULE} is not importable and {ASSEMBLY_HOME_ENV} names no source directory"
            ) from None
        if src not in sys.path:
            sys.path.append(src)
        return importlib.import_module(ASSEMBLY_MODULE)
