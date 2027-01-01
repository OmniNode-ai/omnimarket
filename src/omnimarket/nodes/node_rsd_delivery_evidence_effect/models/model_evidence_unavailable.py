# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one refusal every delivery source raises."""


class EvidenceUnavailableError(ValueError):
    """A fixed code raised here for a missing, inconsistent or refused observation."""
