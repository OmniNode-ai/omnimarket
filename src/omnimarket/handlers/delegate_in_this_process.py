# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep an ``onex delegate`` run in the process that was started for it (OMN-27099).

``onex delegate`` moves the run of a program into a process of its own (OMN-20288).
That process gets neither the pipe a listener gave for the steps (OMN-26620 AC196) nor
what came with the task (AC201, AC208), nothing it finds out reaches the one that
waits, and stopping that one does not end it.
"""

from __future__ import annotations

import os
import uuid

from omnibase_infra.handlers.store_delegate_run_control import DETACHED_IDS_ENV

__all__ = ["DETACHED_IDS_ENV", "in_this_process", "keep_run_here"]


def in_this_process() -> dict[str, str]:
    """The environment that tells ``delegate`` that its own process is the run."""
    return {DETACHED_IDS_ENV: f"{uuid.uuid4()},{uuid.uuid4()}"}


def keep_run_here() -> None:
    """Make the ``delegate`` command that this process runs next its own run.

    A handshake with ``delegate`` for one run, not a setting, so node packages call
    this and never write the process environment themselves.
    """
    os.environ.update(in_this_process())
