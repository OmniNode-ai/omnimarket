# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One packaged module that did not import from the installed wheel."""

from pydantic import BaseModel, ConfigDict, Field


class ModelImportFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    module: str = Field(
        min_length=1, description="Dotted module name from the wheel's file list."
    )
    error_type: str = Field(description="Exception class name raised by the import.")
    message: str = Field(description="Exception text.")
    missing_name: str = Field(
        default="",
        description="For ModuleNotFoundError, the module the import could not find.",
    )
    packaging_error: bool = Field(
        default=True,
        description=(
            "True when the exception is the kind a packaging defect raises (ImportError, SyntaxError, "
            "NameError, AttributeError); False for a module that refuses at import for another reason, "
            "such as a launcher that needs an environment variable."
        ),
    )
    origin: str = Field(
        default="",
        description="File the module was imported from when it imported, empty on a failure.",
    )
