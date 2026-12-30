# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which Codex model a lane runs: the account default unless a declared id is asked (OMN-25552).

A lane asks for no model and gets none (no ``-m``; the account's default model runs), asks for a
declared id and gets it, and asks for anything else and is refused with the declared ids named.
The declared ids are the node's overlay (``codex_models``), from the settings store or its file; the node holds none itself.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store import declared_source

from ..models.model_codex_model import (
    ModelCodexModelDeclaration,
    ModelCodexModelRequest,
    ModelCodexModelResult,
)

NODE = "node_codex_model_compute"
_SECURITY_SCOPE = re.compile(
    r"^\s*Security scope:\s*yes\b", re.IGNORECASE | re.MULTILINE
)
_ROUND = re.compile(r"^\s*Round:\s*(\d+)\b", re.IGNORECASE | re.MULTILINE)
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"


def load_declaration(
    environ: Mapping[str, str] | None = None,
) -> ModelCodexModelDeclaration:
    """The declared ids: the settings store's record, else the overlay file; with neither, or a broken one, refuses.

    A lab host declares no store, so the lane's store is looked up as ``onex settings get`` does. A store that does not
    answer refuses without reading a file.
    """
    store, _ = declared_source.resolve_declared_or_lane_store(NODE, environ)
    return load_structured_overlay(
        NODE,
        ModelCodexModelDeclaration,
        environ,
        store=DECLARED_STORE if store is None else store,
    )


class HandlerCodexModel:
    def __init__(self, declaration: ModelCodexModelDeclaration | None = None) -> None:
        self.declaration = load_declaration() if declaration is None else declaration

    def handle(self, request: ModelCodexModelRequest) -> ModelCodexModelResult:
        declared = self.declaration.codex_models
        asked = (request.codex_model or "").strip()
        if not asked:
            model, why = self._from_facts(request)
            return ModelCodexModelResult(
                accepted=True, model=model, reason=why, declared=declared
            )
        if request.codex_model in declared:
            return ModelCodexModelResult(
                accepted=True,
                model=request.codex_model,
                reason=f"declared id {request.codex_model!r}",
                declared=declared,
            )
        return ModelCodexModelResult(
            accepted=False,
            reason=f"codex model {asked!r} is not declared; the declared ids are "
            + ", ".join(declared),
            declared=declared,
        )

    def _from_facts(self, request: ModelCodexModelRequest) -> tuple[str | None, str]:
        """The overlay's model for a lane that asked for none: escalation on security scope or a late round.

        The typed fields win; a fact the request omits is read from the brief's metadata lines.
        """
        d = self.declaration
        if d.escalation_model is not None:
            scope = request.security_scope
            if scope is None:
                scope = _SECURITY_SCOPE.search(request.brief) is not None
            rounds = request.round_count
            if rounds is None:
                found = _ROUND.search(request.brief)
                rounds = int(found.group(1)) if found else None
            late = (
                d.escalation_round_threshold is not None
                and rounds is not None
                and rounds >= d.escalation_round_threshold
            )
            if scope or late:
                return (
                    d.escalation_model,
                    "security scope or round at the threshold",
                )
        if d.initial_model is not None:
            return d.initial_model, "no model asked: the overlay's initial model"
        return None, "no model asked: the account default runs (no -m)"
