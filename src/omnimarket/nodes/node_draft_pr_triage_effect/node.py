"""Declarative effect node of the draft PR triage (OMN-25668)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from omnibase_core.nodes.node_effect import NodeEffect

if TYPE_CHECKING:
    from omnibase_core.models.container.model_onex_container import ModelONEXContainer


class ScmCliWriter:
    """Default writer: the sanctioned `onex scm` verbs (the lane's gh write form is refused)."""

    def __init__(self, owner: str = "OmniNode-ai") -> None:
        self._owner = owner

    def _target(self, key: str) -> str:
        repo, _, number = key.partition("#")
        return f"{self._owner}/{repo}#{number}"

    def close(self, key: str, reason: str) -> None:
        subprocess.run(
            ["onex", "scm", "pr-close", self._target(key), "--comment", reason],
            check=True,
        )

    def ready(self, key: str) -> None:
        subprocess.run(["onex", "scm", "pr-ready", self._target(key)], check=True)


class NodeDraftPrTriageEffect(NodeEffect):
    """Effect node: the handler (HandlerDraftPrTriage) classifies and acts."""

    def __init__(self, container: ModelONEXContainer) -> None:
        super().__init__(container)
