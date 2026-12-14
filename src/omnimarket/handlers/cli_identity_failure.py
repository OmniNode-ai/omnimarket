# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a command shows a LocalTenantIdentityError (OMN-26620 amendment 25, AC167, AC168).

The error's own text is one plain onex sentence per reason (``refusal.message``). What was
observed (a stored value, a tenant uuid, a configured name) is in ``refusal.detail``; it is
kept for support in ~/.onex/logs/onex.log and never shown.
"""

from __future__ import annotations

from typing import NoReturn

import click

from omnimarket.handlers.cli_failure import log_detail
from omnimarket.handlers.local_identity_refusal import LocalTenantIdentityError


def fail_identity(error: LocalTenantIdentityError, *, command: str) -> NoReturn:
    """Log what the refusal observed and stop the command with its plain sentence."""
    log_detail(command, error.refusal.detail)
    raise click.ClickException(str(error)) from error


__all__ = ["fail_identity"]
