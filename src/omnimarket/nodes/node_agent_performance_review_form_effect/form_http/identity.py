# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answer a local form-host identity challenge without exposing the identity key."""

import hmac
import re

from starlette.requests import Request
from starlette.responses import JSONResponse


def identity_response(request: Request, identity_key: bytes) -> JSONResponse:
    nonces = request.headers.getlist("x-apr-nonce")
    if len(nonces) != 1 or not re.fullmatch(r"[0-9a-f]{32,64}", nonces[0]):
        return JSONResponse(
            {"error": "A valid identity nonce is required."}, status_code=400
        )
    nonce = nonces[0]
    proof = hmac.digest(
        identity_key, f"apr-local-identity-v1:{nonce}".encode("ascii"), "sha256"
    )
    return JSONResponse({"nonce": nonce, "proof": proof.hex()})
