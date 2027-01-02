"""Request model for one bounded run of a node's tests."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_integration_test_runner.discovery import NodeTestMapping
from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_request import (
    EnumDIProfile,
)


class ModelRunNodeTests(BaseModel):
    """One node's tests, the profile they run in, and the seconds they may take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mapping: NodeTestMapping
    profile: EnumDIProfile
    dry_run: bool
    timeout_s: int
