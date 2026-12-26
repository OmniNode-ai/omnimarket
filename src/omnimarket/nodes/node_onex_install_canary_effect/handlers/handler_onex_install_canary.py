# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerOnexInstallCanary - runs the install canary for one typed request (OMN-19454, OMN-25070).

The stages live in canary_stages, which imports only the standard library so the runner's plain ``python3`` can run
them through runtime_onex_install_canary; this handler gives them the contract's request and result models.
"""

from omnimarket.nodes.node_onex_install_canary_effect.handlers.canary_stages import (
    run_canary,
)
from omnimarket.nodes.node_onex_install_canary_effect.models.model_onex_install_canary import (
    ModelOnexInstallCanaryRequest,
    ModelOnexInstallCanaryResult,
)


class HandlerOnexInstallCanary:
    """Run the install canary for one request and return its summary."""

    def handle(
        self, request: ModelOnexInstallCanaryRequest
    ) -> ModelOnexInstallCanaryResult:
        return ModelOnexInstallCanaryResult.model_validate(
            run_canary(
                request.marketplace_json,
                request.work_dir,
                request.plant_bad_pin,
                request.pass_env,
                request.model_url,
                request.container_image,
                request.model,
            )
        )
