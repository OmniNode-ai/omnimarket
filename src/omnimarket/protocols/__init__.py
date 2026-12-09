# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared protocol interfaces for omnimarket nodes."""

__all__ = [
    "FilesystemDodVerifyRetryLedger",
    "ProtocolCodeEntityRepository",
    "ProtocolDodVerifyRetryLedger",
]


def __getattr__(name: str) -> type:
    if name == "ProtocolCodeEntityRepository":
        from .protocol_code_entity_repository import ProtocolCodeEntityRepository

        return ProtocolCodeEntityRepository
    if name == "FilesystemDodVerifyRetryLedger":
        from .protocol_dod_verify_retry_ledger import FilesystemDodVerifyRetryLedger

        return FilesystemDodVerifyRetryLedger
    if name == "ProtocolDodVerifyRetryLedger":
        from .protocol_dod_verify_retry_ledger import ProtocolDodVerifyRetryLedger

        return ProtocolDodVerifyRetryLedger
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
