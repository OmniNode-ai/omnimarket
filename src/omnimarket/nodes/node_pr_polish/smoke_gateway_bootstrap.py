# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Smoke entry point for node_pr_polish with the GitHub gateway route stubbed.

The market skill baseline smoke runs the real CLI in a child process. pr_polish
reads PR head facts through the GitHub gateway node, so this entry point swaps
the gateway route for a recorded answer and then runs the node's own
``__main__``. No bus lane or token is needed.
"""

from __future__ import annotations

import runpy
import sys

from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_pr_polish import workflow_runner


def _route(request: ModelGithubGatewayRequest) -> ModelMergedPrResult:
    return ModelMergedPrResult(
        repo=request.repo,
        pr_number=request.pr_number or 0,
        state="open",
        merged=False,
        head_sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        head_ref="feature/market-baseline",
        base_ref="main",
    )


def _stub_client() -> HandlerGatewayReadClient:
    return HandlerGatewayReadClient(_route)


def main() -> None:
    workflow_runner._default_gateway_client = _stub_client  # type: ignore[assignment]  # noqa: SLF001
    sys.argv = ["node_pr_polish", *sys.argv[1:]]
    runpy.run_module("omnimarket.nodes.node_pr_polish", run_name="__main__")


if __name__ == "__main__":
    main()
