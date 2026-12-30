# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The classifier's intent as an ``onex delegate`` task class (OMN-27629 moved it here).

Without one, onex delegate guesses, and a prose question judged as code_generation
was vetoed for not compiling. An intent with no matching public class (debug,
database, unknown) is left for onex delegate to resolve.
"""

from __future__ import annotations

TASK_CLASS_BY_INTENT = {
    "implement": "code_generation",
    "refactor": "refactor",
    "research": "research",
    "test": "test",
    "document": "document",
}
