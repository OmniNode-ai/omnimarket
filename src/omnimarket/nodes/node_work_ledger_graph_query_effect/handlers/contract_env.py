# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name the environment variables the query effect reads from its own contract.

The node contract's ``config`` block is the authority for each variable's name,
so the handlers read a variable by the name the contract declares and carry no
URL or DSN variable name of their own.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"


@lru_cache(maxsize=1)
def _declared() -> dict[str, str]:
    raw = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    config = raw.get("config") or {}
    return {
        key: entry["env_var"]
        for key, entry in config.items()
        if isinstance(entry, dict) and entry.get("env_var")
    }


def read_declared_env(key: str) -> str | None:
    """Return the value of the variable the contract declares under ``key``."""
    declared = _declared()
    if key not in declared:
        raise KeyError(f"{_CONTRACT}: config.{key}.env_var is not declared")
    return os.environ.get(declared[key])
