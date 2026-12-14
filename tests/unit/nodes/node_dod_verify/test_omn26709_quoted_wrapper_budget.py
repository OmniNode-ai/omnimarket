# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26709: a lab-work proof that quotes its wrapper path still declares its wait.

The Done gate refused omnibase_infra's ``dod-omn26709-post-deploy-guard-in-image`` at the
30 s per-check ceiling although the commands are ``onex lab-work run`` proofs: they name the
wrapper as ``"${OMNI_HOME:?}/omnibase_infra/scripts/onex" lab-work run``, with the closing
quote between ``onex`` and the space, and the budget reader
required whitespace right after ``onex``. A quoted wrapper is the same command.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    INTEGRATION_PROOF_CAP_S,
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

QUOTED = (
    'env PYTHONDONTWRITEBYTECODE=1 "${{OMNI_HOME:?}}/omnibase_infra/scripts/onex" '
    "lab-work run --window 15 --bus-lane dev --host h201 {extra}"
    '--repo OmniNode-ai/omnibase_infra --sha "$(git rev-parse HEAD)" '
    "--lane l --kind other -- python3 -c 'pass'"
)


def test_quoted_wrapper_without_timeout_takes_the_cap() -> None:
    assert integration_proof_ceiling_s(QUOTED.format(extra="")) == (
        INTEGRATION_PROOF_CAP_S
    )


def test_quoted_wrapper_declared_timeout_is_the_budget() -> None:
    assert integration_proof_ceiling_s(QUOTED.format(extra="--timeout 600 ")) == 630.0


def test_single_quoted_wrapper_is_read_too() -> None:
    cmd = "'/x/scripts/onex' lab-work run --timeout 300 -- python3 -c pass"
    assert integration_proof_ceiling_s(cmd) == 330.0


@pytest.mark.parametrize(
    "cmd",
    [
        "echo onex lab-work run is only text",
        'echo "onex" lab-work run',
        "bash -c 'onexlab-work run --timeout 900'",
    ],
)
def test_prose_naming_the_words_is_still_no_budget(cmd: str) -> None:
    assert integration_proof_ceiling_s(cmd) is None
