# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26934 AC4 -- the verdict on one gateway answer about a delivered_by change."""

from __future__ import annotations

import pytest

from omnimarket.models.model_github_gateway_io import ModelMergedPrResult
from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as gate_module,
)

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_SHA = "0123456789abcdef" * 2 + "01234567"


def _result(
    state: str = "MERGED",
    merged: bool = True,
    sha: str | None = _SHA,
    repo: str = _REPO,
    number: int = 7,
) -> ModelMergedPrResult:
    return ModelMergedPrResult(
        repo=repo,
        pr_number=number,
        state=state,
        merged=merged,
        head_sha="4" * 40,
        head_ref="a-branch",
        base_ref="dev",
        merge_commit_sha=sha,
    )


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [
        pytest.param(_result(), True, id="merged"),
        pytest.param(_result(sha=_SHA.upper()), True, id="upper-case-commit"),
        pytest.param(_result(repo="omninode-ai/OmniMarket"), True, id="capitals"),
        pytest.param(_result("OPEN", False, None), False, id="open"),
        pytest.param(_result("CLOSED", False, None), False, id="closed-unmerged"),
        pytest.param("gateway: HTTP 502", None, id="text"),
        pytest.param(_result(repo="OmniNode-ai/omnibase_infra"), None, id="repo"),
        pytest.param(_result(number=8), None, id="number"),
        pytest.param(_result("MERGED", False), None, id="merged-flag-false"),
        pytest.param(_result("OPEN", True), None, id="open-flag-true"),
        pytest.param(_result("CLOSED", True), None, id="closed-flag-true"),
        pytest.param(_result(sha=None), None, id="no-commit"),
        pytest.param(_result(sha=_SHA[:-1]), None, id="short-commit"),
        pytest.param(_result(sha=_SHA + "0"), None, id="long-commit"),
        pytest.param(_result(sha="g" * 40), None, id="non-hex-commit"),
        pytest.param(_result("UNKNOWN", False, None), None, id="unknown-word"),
        pytest.param(_result("", False, None), None, id="empty-word"),
    ],
)
def test_merge_verdict(answer: ModelMergedPrResult | str, verdict: bool | None) -> None:
    assert gate_module.merge_verdict(_REPO, 7, answer) is verdict
