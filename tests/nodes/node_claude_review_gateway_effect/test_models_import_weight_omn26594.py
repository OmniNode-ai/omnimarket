# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review gateway's models import only the constants they use, not the credential publisher.

The composed-runtime boot check goes red when one callback holds the event loop over its bound. The runtime imports
the gateway handler on the loop while it wires the manifest, and the gateway's models pulled the whole credential
publisher (and its routing and BYOK import fan-out) in for one host-name pattern that lives in a model module.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

_HEAVY = "omnimarket.projection.credential_publisher"

_MODULES = [
    "omnimarket.models.model_claude_review_gateway_request",
    "omnimarket.nodes.node_claude_review_gateway_effect.models.model_claude_review_gateway",
]


@pytest.mark.parametrize("module", _MODULES)
def test_gateway_model_import_leaves_credential_publisher_unloaded(module: str) -> None:
    code = (
        f"import sys; import {module}; sys.exit(1 if {_HEAVY!r} in sys.modules else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, (
        f"importing {module} loaded {_HEAVY}\n{done.stdout}{done.stderr}"
    )
