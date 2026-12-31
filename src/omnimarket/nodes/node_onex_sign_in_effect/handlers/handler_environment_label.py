# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerEnvironmentLabel: name the environment a command uses, off prod (OMN-27629 AC3).

The label names the flag's environment, else the one saved with ``onex settings``.
A saved choice that cannot be read, or that names no known environment, gives no
label: the label never guesses, and it never stops the command.
"""

from __future__ import annotations

from omnimarket.handlers.adapter_run_environment import run_environment
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_environment_label import (
    ModelEnvironmentLabel,
    ModelEnvironmentLabelRequest,
)

__all__ = ["HandlerEnvironmentLabel"]


class HandlerEnvironmentLabel:
    """The label a person sees above a command's output; nothing on prod."""

    def handle(self, request: ModelEnvironmentLabelRequest) -> ModelEnvironmentLabel:
        """No label where a program reads, nor for the onex TUI, whose header names it."""
        if not request.person_reads or request.words[:1] in ((), ("tui",)):
            return ModelEnvironmentLabel()
        name = run_environment() or self._saved()
        badge = badge_for(name) if name else ""
        return ModelEnvironmentLabel(
            line=f"[{badge}] onex is using {name}." if badge else ""
        )

    def _saved(self) -> str:
        """The environment a run without a flag uses; empty when that is not known."""
        from omnibase_core.cli.cli_user_config import user_config_path

        from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
            load_sign_in_environments,
        )
        from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
            StoreSignInSession,
        )

        try:
            default, environments = load_sign_in_environments()
            store = StoreSignInSession(onex_home=user_config_path().parent)
            name = store.chosen_environment() or default
        except Exception:
            return ""
        return name if name in environments else ""
