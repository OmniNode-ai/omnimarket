# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from collections.abc import Iterable


def absent_worker_rule(absent: Iterable[str] | None) -> str:
    """The worker prompt's paragraph for the absent contexts; empty for none."""
    names = [str(n) for n in absent or ()]
    if not names:
        return ""
    return (
        f"\nRequired contexts with no check run at this head: {', '.join(names)}. The base branch requires them "
        "and none of them reported, so GitHub reads the head BLOCKED however green its other checks are: they are "
        "this PR's red, and nothing_to_fix is not a result for them. The CI context file lists them with the "
        "workflow runs GitHub holds for the head. Find why the workflow that produces each never ran or never "
        "reported at this head (most often this PR's own change to that workflow: a workflow file GitHub refuses "
        "to start, a reusable-workflow call whose permissions, inputs or secrets it refuses, a job `if:`, a trigger "
        "or a path filter) and fix it in this PR. If the cause is outside this PR, write external_blocker naming "
        "it.\n"
    )
