# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The environments ``onex login`` can sign in to, read from one file (OMN-25070 AC11).

``onex_environments.yaml`` ships beside this module. ``ONEX_ENVIRONMENTS_FILE``
names another file of the same shape instead, which is how the end-to-end tests
point the commands at a local Keycloak started from the realm seed and how a
self-hosted install would point them at its own; the command code never names
an address either way.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

import yaml
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import ValidationError

from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)

__all__ = [
    "ENVIRONMENTS_FILE_ENV",
    "SHIPPED_ENVIRONMENTS_FILE",
    "load_sign_in_environments",
]

ENVIRONMENTS_FILE_ENV: Final[str] = "ONEX_ENVIRONMENTS_FILE"
SHIPPED_ENVIRONMENTS_FILE: Final[Path] = Path(__file__).parent.parent.joinpath(
    "onex_environments.yaml"
)


def load_sign_in_environments(
    path: Path | None = None,
) -> tuple[str, dict[str, ModelSignInEnvironment]]:
    """Return ``(default environment, {name: environment})`` from the file.

    Raises ModelOnexError naming the file when it is missing, unreadable, or
    its default names an environment it does not declare.
    """
    if path is None:
        override = os.environ.get(ENVIRONMENTS_FILE_ENV, "").strip()
        path = Path(override) if override else SHIPPED_ENVIRONMENTS_FILE
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ModelOnexError(
            f"cannot read the onex environments file {path} "
            f"({exc.strerror or type(exc).__name__}).",
            error_code=EnumCoreErrorCode.CONFIGURATION_NOT_FOUND,
        ) from exc
    except UnicodeDecodeError as exc:
        raise ModelOnexError(
            f"the onex environments file {path} is not UTF-8 text.",
            error_code=EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
        ) from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        raise ModelOnexError(
            f"the onex environments file {path} is not valid YAML{where}.",
            error_code=EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
        ) from exc
    entries = document.get("environments") if isinstance(document, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ModelOnexError(
            f"{path} declares no environments.",
            error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
        )
    environments = {
        str(name): _environment(path, str(name), entry)
        for name, entry in entries.items()
    }
    default = document.get("default_environment")
    if not isinstance(default, str) or default not in environments:
        raise ModelOnexError(
            f"{path}: default_environment {default!r} is not one of "
            f"{', '.join(sorted(environments))}.",
            error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
        )
    return str(default), environments


def _environment(path: Path, name: str, entry: object) -> ModelSignInEnvironment:
    """One entry, or an error naming the environment and its unusable settings."""
    if not isinstance(entry, dict):
        raise ModelOnexError(
            f"{path}: environment {name} must be a list of settings "
            "(issuer, client_id, dashboard, gateway).",
            error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
        )
    if not all(isinstance(key, str) for key in entry):
        raise ModelOnexError(
            f"{path}: environment {name} has a setting whose name is not text "
            "(quote names such as yes, no, on, off and numbers).",
            error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
        )
    try:
        return ModelSignInEnvironment(**{**entry, "name": name})
    except ValidationError as exc:
        fields = sorted(
            {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
        )
        raise ModelOnexError(
            f"{path}: environment {name} is missing or has a wrong value for: "
            f"{', '.join(fields)}.",
            error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
        ) from exc
