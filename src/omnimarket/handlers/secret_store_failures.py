# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How the secret commands fail on the local store (moved out of the secret command)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from omnimarket.handlers import cli_failure
from omnimarket.nodes.node_captured_secret_store_effect.models.model_captured_secret_store_result import (
    EnumCapturedSecretStoreOutcome,
)

#: The plain sentence for each way a captured-secret write is refused.
CAPTURED_STORE_WORDS = {
    EnumCapturedSecretStoreOutcome.NOT_CONFIGURED: "secret_captured_not_configured",
    EnumCapturedSecretStoreOutcome.MISCONFIGURED: "secret_captured_misconfigured",
    EnumCapturedSecretStoreOutcome.STORE_UNREACHABLE: "secret_captured_unreachable",
    EnumCapturedSecretStoreOutcome.LOGIN_REFUSED: "secret_captured_login_refused",
    EnumCapturedSecretStoreOutcome.WRITE_REFUSED: "secret_captured_write_failed",
    EnumCapturedSecretStoreOutcome.WRITE_FAILED: "secret_captured_write_failed",
}


def store_read[T](read: Callable[[], T]) -> T:
    """A read of the local store; a store that cannot be read fails in one plain sentence."""
    try:
        return read()
    except (sqlite3.Error, OSError) as exc:
        cli_failure.fail(
            "cli_failed_try_doctor",
            command="onex secret",
            detail=f"{type(exc).__name__}: {exc}",
        )


__all__ = ["CAPTURED_STORE_WORDS", "store_read"]
