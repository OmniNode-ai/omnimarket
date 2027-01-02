# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Add models in the onex TUI with `onex models add` and say how it ended (OMN-23413)."""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise
from typing import Protocol

from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupAddModels,
    ModelSetupCloudKey,
    ModelSetupModelsAdded,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_cloud_end import (
    ProtocolCloudEnd,
)

__all__ = ["HandlerSetupAddModels", "ProtocolCommandStream"]


class ProtocolCommandStream(Protocol):
    """Runs one onex command and hands over its output line by line."""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        """The exit code."""
        raise NotImplementedError

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        """The exit code, stdout and stderr."""
        raise NotImplementedError


class HandlerSetupAddModels:
    """The command stores the models, then tests each with one real delegation and prints
    one result per model; ``progress`` hears each as it lands."""

    async def handle(
        self,
        request: ModelSetupAddModels,
        runner: ProtocolCommandStream,
        progress: Callable[[str], None] | None,
        cloud_end: ProtocolCloudEnd,
    ) -> ModelSetupModelsAdded:
        """A model whose test failed is still stored, and says so: the outcome is read
        from the results, not from the exit code alone."""
        # Read here: the module is part of the TUI, which imports this one.
        from omnimarket.nodes.node_onex_setup_effect.tui_base import (
            _json_rows,
            _not_saved,
            _tested_line,
            plain_reason,
        )

        def tell(words: str, **names: object) -> None:
            if progress is not None:
                progress(say(words, **names))

        heard: list[str] = []
        #: How the command says that the cloud part ended.
        in_cloud: list[str] = []
        results: list[dict[str, object]] = []
        named = ", ".join(request.models)

        def hear(raw: str) -> None:
            row = _json_rows(raw)
            if row and row[0].get("model") and row[0].get("status"):
                results.append(row[0])
                tell(
                    "model_tested",
                    done=len(results),
                    total=len(request.models),
                    model=row[0]["model"],
                )
            elif (part := cloud_end.handle(raw)).model_fields_set:
                in_cloud.extend(part.lines)
            elif raw.strip():
                heard.append(raw.strip())

        tell("adding_models", provider=request.label, models=named)
        adds = request.argv[:2] == ("models", "add")
        argv = (*request.argv, "--json") if adds else request.argv
        stdin = request.key.get_secret_value() + "\n" if request.key else None
        if adds:
            code = await runner.stream(argv, hear, stdin=stdin)
        else:  # add-model prints no results
            code, out, err = await runner.capture(argv, stdin=stdin)
            for raw in (*out.splitlines(), *err.splitlines()):
                hear(raw)
        refused = _not_saved(argv, results)
        if refused or (code and not results):
            if not refused:
                last = heard[-1] if heard else ""
                refused = say(
                    "add_failed",
                    provider=request.label,
                    models=named,
                    reason=plain_reason(last, tui_design().reason_chars)
                    or say("no_answer"),
                )
            failed = Text(f"{tui_design().glyphs.failed} {refused}", style("error"))
            return ModelSetupModelsAdded(lines=(failed,), saved=False, ok=False)
        if not results:  # add-model: no per-model results to read
            ready = say("setup_ready", provider=request.label, models=named)
            line = Text(f"{tui_design().glyphs.done} {ready}", style("success"))
            return ModelSetupModelsAdded(
                lines=(line,), saved=True, ok=True, in_cloud=tuple(in_cloud)
            )
        passed = all(row.get("status") == "passed" for row in results)
        return ModelSetupModelsAdded(
            lines=tuple(_tested_line(request.label, row) for row in results),
            saved=True,
            ok=passed,
            in_cloud=tuple(in_cloud),
            for_cloud=_for_cloud(request) if passed else None,
        )


def _for_cloud(request: ModelSetupAddModels) -> ModelSetupCloudKey | None:
    """The key with every model it was tested with (OMN-27629 AC16)."""
    if request.key is None or not request.hosted:
        return None
    return ModelSetupCloudKey(
        provider=request.provider,
        label=request.label,
        key=request.key,
        models=tuple(m for flag, m in pairwise(request.argv) if flag == "--model"),
    )
