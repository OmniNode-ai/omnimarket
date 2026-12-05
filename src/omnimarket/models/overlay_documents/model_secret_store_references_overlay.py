# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the secret store's reference map through (OMN-20266).

``secret_store.references`` maps a declared reference name (``llm.<provider>.<name>``) to the path its secret has in this
deployment's store: an absolute path ``/shared/env/<KEY>``. The row holds the PATH, never a value; anything that is not such a
path is refused, so a pasted key cannot be stored as a reference.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr

#: The store path of one secret: the shared env folder and a key that is not ``.`` or ``..``.
ReferenceAlias = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_.-]+$")]


def _not_a_dot_segment(path: str) -> str:
    if path.rpartition("/")[2] in (".", ".."):
        raise ValueError("a reference path ends in a key, not . or ..")
    return path


EnvPath = Annotated[
    StrictStr,
    Field(pattern=r"^/shared/env/[A-Za-z0-9_.-]+$"),
    AfterValidator(_not_a_dot_segment),
]


class ModelSecretStoreReferences(BaseModel):
    """The ``secret_store`` block of the overlay."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    references: dict[ReferenceAlias, EnvPath] = Field(default_factory=dict)


class ModelSecretStoreReferencesOverlay(BaseModel):
    """The ``node_secret_store_effect`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    secret_store: ModelSecretStoreReferences


__all__ = [
    "EnvPath",
    "ModelSecretStoreReferences",
    "ModelSecretStoreReferencesOverlay",
    "ReferenceAlias",
]
