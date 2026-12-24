# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three trial classes, and who answered for one failed check attempt."""

from enum import StrEnum


class EnumCiRedTrialClass(StrEnum):
    SHARED_CAUSE = "shared_cause"
    FLAKY_OR_BASE = "flaky_or_base"
    REAL_FAILURE = "real_failure"


class EnumCiRedShadowDecider(StrEnum):
    MODEL = "model"
    REFUSED = "refused"
    NONE = "none"
