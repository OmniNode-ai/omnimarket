# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which machine this runtime is, when it runs on a user's own machine (OMN-28107).

The contract default names no machine: a hosted runtime is never one. A user's machine stores the name it attaches with
and the full chat completions URL of the model endpoint it serves.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)

NODE_NAME = "node_llm_delegation_call_effect"


class ModelOwnMachineSettings(BaseModel):
    """The machine this runtime answers as, and where its model endpoint is; both are empty on a hosted runtime."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    own_machine_runtime_id: str
    own_machine_endpoint_url: str

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if bool(self.own_machine_runtime_id) != bool(self.own_machine_endpoint_url):
            raise ValueError(
                "own_machine_runtime_id and own_machine_endpoint_url are set together"
            )
        return self


def load_own_machine_settings(
    contract_path: Path, environ: Mapping[str, str] | None = None
) -> ModelOwnMachineSettings:
    """This node's stored record, or the defaults its contract at ``contract_path`` declares."""
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return load_store_setting(
        NODE_NAME,
        ModelOwnMachineSettings,
        environ,
        default=ModelOwnMachineSettings.model_validate(contract["overlay"]["defaults"]),
    )


__all__ = ["ModelOwnMachineSettings", "load_own_machine_settings"]
