# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a local install has no usable tenant identity, and the errors that say so.

Split out of ``omnimarket.local_deployment.tenant_identity`` (OMN-18699), which
imports and re-exports every name here.
"""

from __future__ import annotations

from enum import StrEnum, unique
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.local_settings_file import (
    LocalSettingsUnreadableError,
    settings_unreadable_words,
)

#: Named once so every refusal points at the same remedy.
INIT_COMMAND: Final[str] = "onex local init"


@unique
class EnumLocalTenantIdentityRefusalReason(StrEnum):
    """Why a local deployment could not resolve its own tenant identity."""

    #: No identity has ever been minted on this install.
    IDENTITY_ABSENT = "identity_absent"
    #: An identity is recorded but is not a UUID. Never silently re-minted: a
    #: corrupted identity and an absent one call for different repairs.
    IDENTITY_MALFORMED = "identity_malformed"
    #: A different identity was named for an install that already has one.
    IDENTITY_CONFLICT = "identity_conflict"


_REMEDIATION: Final[dict[EnumLocalTenantIdentityRefusalReason, str]] = {
    EnumLocalTenantIdentityRefusalReason.IDENTITY_ABSENT: (
        f"Run `{INIT_COMMAND}` once to mint this install's tenant identity."
    ),
    EnumLocalTenantIdentityRefusalReason.IDENTITY_MALFORMED: (
        f"Run `{INIT_COMMAND} --tenant-id <uuid>` naming the identity this "
        "install's existing records already carry."
    ),
    EnumLocalTenantIdentityRefusalReason.IDENTITY_CONFLICT: (
        "This install already has an identity and it does not move. Re-run "
        f"`{INIT_COMMAND}` with no --tenant-id to see it."
    ),
}


class ModelLocalTenantIdentityRefusal(BaseModel):
    """A typed, non-retryable refusal from the local tenant-identity seam.

    ``retryable`` is derived rather than settable: a caller that could set it
    could set it wrongly, and a missing identity is a configuration fact that
    re-asking the same question cannot turn into a present one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumLocalTenantIdentityRefusalReason = Field(
        description="Which identity condition refused this local run."
    )
    detail: str = Field(
        description="What was observed, in the operator's terms. Never a secret."
    )

    @property
    def retryable(self) -> bool:
        """Always ``False``. See the class docstring."""
        return False

    @property
    def remediation(self) -> str:
        """The single action that clears this refusal."""
        return _REMEDIATION[self.reason]

    @property
    def message(self) -> str:
        """The one sentence a caller shows a human: what is wrong, then the fix.

        It carries none of ``detail`` (a stored value, a tenant uuid, a configured name):
        that is kept for ~/.onex/logs/onex.log (OMN-26620 amendment 25, AC168).
        """
        from omnimarket.handlers.cli_failure import say

        return say(f"local_{self.reason.value}")


class LocalTenantIdentityError(RuntimeError):
    """Raised when a local run has no resolvable deployment tenant identity."""

    def __init__(self, refusal: ModelLocalTenantIdentityRefusal) -> None:
        super().__init__(refusal.message)
        self.refusal = refusal


class LocalIdentityStoreUnreadableError(
    LocalSettingsUnreadableError, LocalTenantIdentityError
):
    """The settings file holding the identity is damaged (OMN-26620 Amendment 23
    item 2). Both kinds on purpose: ``onex delegate`` catches the identity error
    type and shows the one settings sentence instead of SQLite's own words."""

    def __init__(self, db_path: Path) -> None:
        refusal = ModelLocalTenantIdentityRefusal(
            reason=EnumLocalTenantIdentityRefusalReason.IDENTITY_MALFORMED,
            detail=settings_unreadable_words(db_path),
        )
        RuntimeError.__init__(self, settings_unreadable_words(db_path))
        self.refusal = refusal
