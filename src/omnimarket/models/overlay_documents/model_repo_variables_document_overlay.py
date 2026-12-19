# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_github_repo_write_effect`` overlay document through for its ``repo_variables`` key (OMN-27928).

``repo_variables`` is the one key of that document a set may write, so a new repository variable is a store change with a
revision check and no overlay pull request. The key is validated as the node's own ``ModelRepoVariablesOverlay``, so every
refuse name marker the node enforces stays in force. On top of that, a ``refuse_value_marker`` may not appear in an entry's
``source`` or ``select`` (a pasted value is never a path). The other keys of the document (labels, runners, org secrets) stay
as they are and are validated by their own readers, so they are carried through untouched.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelRepoVariablesOverlay,
)


class ModelRepoVariablesDocumentOverlay(BaseModel):
    """The ``node_github_repo_write_effect`` document with a ``repo_variables`` key that satisfies the node's own model."""

    model_config = ConfigDict(frozen=True, extra="allow")

    repo_variables: ModelRepoVariablesOverlay

    @model_validator(mode="after")
    def _no_value_marker_in_an_entry(self) -> ModelRepoVariablesDocumentOverlay:
        markers = [m.lower() for m in self.repo_variables.refuse_value_markers]
        for entry in self.repo_variables.entries:
            held = f"{entry.source} {entry.select or ''}".lower()
            if any(m in held for m in markers):
                raise ValueError(
                    "a repository variable entry carries a refuse_value_marker, "
                    f"and a secret value can never be allowlisted: {entry.name}"
                )
        return self


__all__ = ["ModelRepoVariablesDocumentOverlay"]
