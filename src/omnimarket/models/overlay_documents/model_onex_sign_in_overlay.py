# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_onex_sign_in_effect`` overlay document through.

The one setting: whether a beta user may install and use onex with local models and keys without an OmniNode account. A
set is validated against the whole document, so a non-boolean is refused with nothing written. No secret lives here.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictBool


class ModelOnexSignInOverlay(BaseModel):
    """The ``node_onex_sign_in_effect`` overlay document, as far as a set may touch it."""

    model_config = ConfigDict(frozen=True, extra="allow", strict=True)

    account_optional_for_local_use: StrictBool
