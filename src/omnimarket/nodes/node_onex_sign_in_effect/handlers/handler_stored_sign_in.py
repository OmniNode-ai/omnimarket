# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the stored sign-in of the chosen environment, with no network and no refresh."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

import click
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_stored_sign_in import (
    ModelStoredSignIn,
)

__all__ = ["HandlerStoredSignIn"]


class HandlerStoredSignIn:
    """Who is signed in, and how, or why nobody is. A sign-in that cannot be read is none."""

    def handle(
        self,
        store: StoreSignInSession,
        environment: Callable[[StoreSignInSession], ModelSignInEnvironment],
    ) -> ModelStoredSignIn:
        """``environment`` names the chosen one, or refuses with a ``ClickException``."""
        ended = False
        try:
            chosen = environment(store).name
            ended = store.ended(chosen)
            session = store.load(chosen)
        except (click.ClickException, ModelOnexError):
            return ModelStoredSignIn(ended=ended)
        if session is None:
            return ModelStoredSignIn(kind="ended" if ended else "left", ended=ended)
        kind: Literal["short", "long"] = "long" if session.long_lived else "short"
        return ModelStoredSignIn(
            account=session.email, name=session.name, kind=kind, ended=ended
        )
