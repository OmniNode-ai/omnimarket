# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the import probe printed from inside the clean venv."""

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.installed_wheel_import_check.model_import_failure import (
    ModelImportFailure,
)


class ModelImportProbeOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    failures: tuple[ModelImportFailure, ...] = Field(
        description="Modules that failed to import or imported from outside site-packages."
    )
    resolved_import_names: tuple[str, ...] = Field(
        description="Import names the clean venv resolves for the project's hard dependencies."
    )
