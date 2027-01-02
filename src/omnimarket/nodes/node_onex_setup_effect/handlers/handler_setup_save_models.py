# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Save what is ticked in the models window of the onex TUI, and test it (OMN-26620 A17)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupCloudKey,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_save_models import (
    ModelSetupModelsSaved,
    ModelSetupSaveModels,
)
from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_cloud_end import (
    ProtocolCloudEnd,
)

__all__ = ["HandlerSetupSaveModels", "ProtocolCommandCapture"]


class ProtocolCommandCapture(Protocol):
    """Runs one onex command and returns its exit code, output and errors."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        """The exit code, stdout and stderr."""
        raise NotImplementedError


class HandlerSetupSaveModels:
    """One command stores the models, with the key on stdin only. A model that it did not
    test itself is tested after it."""

    async def handle(
        self,
        request: ModelSetupSaveModels,
        runner: ProtocolCommandCapture,
        cloud_end: ProtocolCloudEnd,
    ) -> ModelSetupModelsSaved:
        """A typed key of a hosted provider is offered for the cloud too once every model
        passed its test (OMN-27629 AC16)."""
        # Read here: the module is part of the TUI, which imports this one.
        from omnimarket.nodes.node_onex_setup_effect.tui_base import (
            _json_rows,
            _not_saved,
        )

        argv, key = request.argv, request.key
        if argv[:2] == ("models", "add"):
            argv += ("--json",)
        code, out, err = await runner.capture(
            argv, stdin=key.get_secret_value() + "\n" if key else None
        )
        rows = _json_rows(out)
        if refused := _not_saved(argv, rows):
            return ModelSetupModelsSaved(problem=refused, refused=True)
        tested = {
            str(row["model"]): row["status"]
            for row in rows
            if row.get("model") and row.get("status")
        }
        if code and not tested:
            return ModelSetupModelsSaved(problem=say("add_save_retry"))
        failures = [model for model, status in tested.items() if status != "passed"]
        if not request.url:
            # The add may already report a tested model, including a fallback.
            for model in request.models:
                if model not in tested and not await _passes(request, model, runner):
                    failures.append(model)
        for_cloud = None
        if key is not None and request.hosted and not failures:
            for_cloud = ModelSetupCloudKey(
                provider=request.provider,
                label=request.label,
                key=key,
                models=request.models,
            )
        return ModelSetupModelsSaved(
            failures=tuple(failures),
            in_cloud=cloud_end.handle(err),
            for_cloud=for_cloud,
        )


async def _passes(
    request: ModelSetupSaveModels, model: str, runner: ProtocolCommandCapture
) -> bool:
    from omnimarket.nodes.node_onex_setup_effect.tui_base import _json_rows

    code, out, _ = await runner.capture(
        ("models", "test", request.provider, "--model", model, "--json")
    )
    return not code and any(
        row.get("model") == model and row.get("status") == "passed"
        for row in _json_rows(out)
    )
