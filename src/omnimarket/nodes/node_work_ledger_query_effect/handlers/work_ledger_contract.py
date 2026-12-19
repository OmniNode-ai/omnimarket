# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read node's contract document, parsed once per process and file state (OMN-27756).

The handler reads about a dozen settings from ``contract.yaml``, and each loader used to open and parse the
file itself: a node read process paid the parse of a 20 kB document a dozen times before its first answer.
The parse is held by the file's path, size and modification time, so an edited contract is read again and
an unchanged one is parsed once. Every caller gets its own copy, so a loader that edits what it read cannot
change another loader's answer.
"""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


@lru_cache(maxsize=16)
def _parsed(path: str, size: int, modified_ns: int) -> Any:
    """The document at ``path`` in the file state named by ``size`` and ``modified_ns``."""
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def read_contract(contract_path: Path) -> Any:
    """The parsed YAML of ``contract_path``: held while the file is unchanged, a fresh copy each call."""
    state = contract_path.stat()
    return copy.deepcopy(_parsed(str(contract_path), state.st_size, state.st_mtime_ns))
