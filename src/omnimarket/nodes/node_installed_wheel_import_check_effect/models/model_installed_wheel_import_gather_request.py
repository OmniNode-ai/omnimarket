# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the gather reads: the repository, its built wheel and the clean venv holding only that wheel."""

from pydantic import BaseModel, ConfigDict, Field


class ModelInstalledWheelImportGatherRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    root: str = Field(
        min_length=1, description="Repository root holding pyproject.toml."
    )
    wheel: str = Field(min_length=1, description="The built .whl file.")
    venv_python: str = Field(
        min_length=1,
        description="Interpreter of a clean venv that has only the wheel installed.",
    )
