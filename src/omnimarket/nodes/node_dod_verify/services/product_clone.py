# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Resolve a governing product repository to its mounted checkout."""

from __future__ import annotations

import os
import re
from pathlib import Path


def product_clone_dir(registry_root: str, repository: str) -> Path | None:
    """Return the repository's checkout, if it is in a declared place.

    That is the named directory under the registry root, or the directory of
    the same name beside the registry root when the entry is a symlink to it.
    A symlink that leads anywhere else is refused.
    """
    name = repository.rsplit("/", 1)[-1]
    if not registry_root or not re.fullmatch(r"[\w][\w.-]*", name):
        return None
    root = Path(registry_root).resolve()
    clone = root / name
    if clone.is_symlink():
        sibling = root.parent / name
        # ``sibling`` is not resolved: a sibling that is itself a link does
        # not compare equal, and neither does a dangling or looping entry.
        if os.path.realpath(clone) != str(sibling):
            return None
        clone = sibling
    return clone if clone.is_dir() else None
