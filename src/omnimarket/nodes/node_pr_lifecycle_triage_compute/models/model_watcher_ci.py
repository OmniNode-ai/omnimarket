# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The PR watcher record's ``ci`` block, as the landing red rules read it.

Rows of ``runs`` are ``[name, status, conclusion, completed_at]``; several rows per name when older copies exist.
``last_red_completed_at`` is when the head's red last completed, the fallback age for a context with no stamp.
Rows of ``red_facts`` are ``[name, conclusion, workflow_run_id, completed_at]`` for each red name, and rows of
``pending_facts`` are ``[name, workflow_run_id]`` for each running name; the run id is empty for a check another app posted.
Rows of ``run_workflows`` are ``[workflow_run_id, workflow_name]`` for the runs at a head with a red and a running check,
from the oldest red run on; the name is empty until the watcher has read it.
A key the watcher never wrote stays unset, and ``cancelled`` set to null is not the same as absent: the rules
read ``model_fields_set`` through ``model_dump(exclude_unset=True)``.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelWatcherCi(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    sha: str | None = None
    read_at: str | None = None
    red: tuple[str, ...] | None = None
    pending: tuple[str, ...] | None = None
    cancelled: tuple[str, ...] | None = None
    runs: tuple[tuple[str | None, ...], ...] | None = None
    last_red_completed_at: str | None = None
    red_facts: tuple[tuple[str | None, ...], ...] | None = None
    pending_facts: tuple[tuple[str | None, ...], ...] | None = None
    run_workflows: tuple[tuple[str | None, ...], ...] | None = None


__all__: list[str] = ["ModelWatcherCi"]
