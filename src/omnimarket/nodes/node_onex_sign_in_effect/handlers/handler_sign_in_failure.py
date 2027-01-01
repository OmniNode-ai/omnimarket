# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerSignInFailure: what onex says when a sign-in fails (OMN-26620 AC134, OMN-27629 AC1)."""

from __future__ import annotations

import re
from typing import Final

from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode

from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    badge_for,
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_failure import (
    ModelSignInFailure,
    ModelSignInFailureRequest,
)

__all__ = ["HandlerSignInFailure"]

#: A23 f8 (AC134): a server error or a cancel says what to do, with no
#: environment name, address or error code.
_SERVER_ERROR: Final[str] = (
    "OmniNode could not sign you in just now. Wait a minute, then run onex login again."
)
_CANCELLED: Final[str] = (
    "The sign-in was cancelled. Nothing was stored. Run onex login to try again."
)
_SERVER_DOWN = re.compile(
    r"answered HTTP (?:5\d\d|408|429)|refused the sign-in \((?:5\d\d|408|429)\)"
)


class HandlerSignInFailure:
    """The one line for a sign-in that failed."""

    def handle(self, request: ModelSignInFailureRequest) -> ModelSignInFailure:
        said, key_for = str(request.error.message), request.key_for
        if _SERVER_DOWN.search(said):
            line = _SERVER_ERROR
        elif "cancelled in the browser" in said:
            line = _CANCELLED
        elif (
            key_for is not None
            and request.error.error_code is EnumCoreErrorCode.AUTHENTICATION_ERROR
        ):
            # the gateway refused the key: the command, and the page where keys are made
            line = (
                f"{badge_for(key_for.name) or 'OmniNode'} did not accept your cloud key: "
                f"run {sign_in_command(key_for.name)} --api-key-stdin and paste a new one "
                f"from {key_for.key_page}."
            )
        else:
            line = f"sign-in failed: {said}"
        return ModelSignInFailure(line=line)
