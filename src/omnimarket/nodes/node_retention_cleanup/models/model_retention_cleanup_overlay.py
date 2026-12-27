# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's retention cleanup overlay: each host's archive root (OMN-28081) and each table's limit (OMN-28366)."""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_retention_cleanup.models.model_table_limit import (
    ModelTableLimit,
)


class ModelRetentionCleanupOverlay(BaseModel):
    """``archive_roots`` maps a host name (``host-a``) to the folder its archive entries copy into.

    The folder is an absolute path with no ``..`` segment. A host with no row falls to the contract's
    ``archive_root_env`` value, so a host the store does not name behaves as it did before the setting existed.

    ``table_limits`` maps a table (``name`` or ``schema.name``) to its limit. A table with no row keeps every row.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    archive_roots: dict[str, str] = Field(default_factory=dict)
    table_limits: dict[str, ModelTableLimit] = Field(default_factory=dict)

    @field_validator("archive_roots")
    @classmethod
    def _absolute_folders(cls, roots: dict[str, str]) -> dict[str, str]:
        for host, folder in roots.items():
            path = PurePosixPath(folder)
            if not host.strip() or host != host.strip():
                raise ValueError("an archive root is declared for a named host")
            if not path.is_absolute() or ".." in path.parts or folder != str(path):
                raise ValueError(
                    f"{host}: the archive root must be a normalised absolute path with no .. segment"
                )
        return roots
