# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI status bar shows (OMN-23413).

Its own module so the welcome cards and motion can name it without importing
the onex TUI module, which imports them (CodeQL cyclic import, OMN-26620).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_onex_setup_effect.cli_state_names import DelegationState

__all__ = ["ModelTuiStatus"]


class ModelTuiStatus(BaseModel):
    """What the status bar shows, read from the CLI (OMN-23413)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The model tried first; ``None`` when Auto picks per task.
    model: str | None = None
    #: The server the first model runs on, for a model added by URL.
    first_url: str | None = None
    #: How many models are set up; ``None`` until the setup is read.
    models: int | None = None
    #: Readiness is separate from the saved count. Untested models can run.
    runnable_models: int | None = None
    ready_models: int | None = None
    #: Claude Code delegation as it is: off or on (the hooks), "unknown" when
    #: the read failed, ``None`` until it is read. No folder: delegation is
    #: system-wide (OMN-23413).
    delegation: DelegationState | None = None
    #: The delegation hook as `onex delegation status` read it: prompt_hook,
    #: "installed", "missing" or "paused"; empty until it is read.
    hooks: dict[str, str] = Field(default_factory=dict)
    #: Why the delegation read failed; ``None`` when it was read.
    problem: str | None = None
    #: Whether a person is signed in (OMN-25070); ``None`` until it is read.
    signed_in: bool | None = None
    #: The signed-in email, when ``signed_in``.
    account: str | None = None
    #: How many providers are connected, with a key or a server address;
    #: ``None`` until read. Names the next step when no model is set up yet.
    providers: int | None = None
