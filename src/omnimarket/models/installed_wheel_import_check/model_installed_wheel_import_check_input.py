# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input of the installed-wheel import check: explicit facts, no filesystem."""

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.installed_wheel_import_check.model_import_failure import (
    ModelImportFailure,
)
from omnimarket.models.installed_wheel_import_check.model_source_module import (
    ModelSourceModule,
)


class ModelInstalledWheelImportCheckInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    wheel_modules: tuple[str, ...] = Field(
        description="Every dotted module name the built wheel ships."
    )
    import_failures: tuple[ModelImportFailure, ...] = Field(
        default=(),
        description="Modules whose import from the clean venv failed or came from outside site-packages.",
    )
    sources: tuple[ModelSourceModule, ...] = Field(
        default=(), description="Shipped source files the lint reads."
    )
    shipped_packages: tuple[str, ...] = Field(
        description="Top-level import names the wheel ships."
    )
    declared_distributions: tuple[str, ...] = Field(
        description="Normalised names of the declared dependencies, extras included."
    )
    resolved_import_names: tuple[str, ...] = Field(
        default=(),
        description="Import names the clean venv resolves for the declared dependencies and their hard dependencies.",
    )
    stdlib_modules: tuple[str, ...] = Field(
        description="The interpreter's standard library module names."
    )
