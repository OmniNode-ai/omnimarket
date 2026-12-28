# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the command's two input files; the handler itself reads neither."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnimarket.handlers.scm.handler_scm_local_state import WATCHER_SCHEMA


def read_state(path: Path, load: Callable[..., str] = Path.read_text) -> dict[str, Any]:
    """The PR watcher snapshot; a schema this node does not read is refused."""
    state: dict[str, Any] = json.loads(load(path, encoding="utf-8"))
    if state.get("schema") != WATCHER_SCHEMA:
        raise ValueError(f"watcher schema {state.get('schema')!r} is not read")
    return state


def read_texts(
    path: Path, load: Callable[..., str] = Path.read_text
) -> dict[tuple[str, int, str], str]:
    """``{(repo name, pr, check): refusal text}`` from the rows file."""
    return {
        (
            str(row["repo"]).rsplit("/", 1)[-1],
            int(row["pr"]),
            str(row["check"]),
        ): str(row.get("refusal_text") or "")
        for row in json.loads(load(path, encoding="utf-8"))
    }
