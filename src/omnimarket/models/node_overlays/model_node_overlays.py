# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the small node overlays the overlay home holds (OMN-22478).

Each is what the overlay home validates one node's ``overlay.yaml`` through, and imports pydantic
alone, because that check installs pydantic and pyyaml and nothing else. The nodes read the same
fields through ``load_node_overlay``; the key sets here are the ones those readers name. No value
lives here: the documents are private deployment data and stay in the overlay home.
"""

from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
    field_validator,
    model_validator,
)

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _ModelOverlayDocument(BaseModel):
    """Closed to stray keys and frozen: a typo in an overlay refuses instead of passing unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelLabSliPackOverlay(_ModelOverlayDocument):
    """``lab_sli_pack``: whether the deployment enables the lab SLI pack."""

    status: Literal["enabled", "disabled"]


class ModelRuntimeHostOverlay(_ModelOverlayDocument):
    """``node_data_flow_sweep`` and ``node_database_sweep``: the host their runtime is reached on."""

    runtime_host: NonBlank


class ModelIntegrationSweepOverlay(_ModelOverlayDocument):
    """``node_integration_sweep_orchestrator``: where the runtime and its surfaces are probed."""

    runtime_host: NonBlank
    runtime_repo_path: NonBlank
    stability_test_runtime_url: NonBlank
    container_health_host: NonBlank
    infra_runtime_host: NonBlank
    projection_api_url: NonBlank


class ModelPrStateReadOverlay(_ModelOverlayDocument):
    """``node_pr_state_read_effect``: the projection API the pull request state is read from (OMN-23038)."""

    projection_api_url: NonBlank


class ModelLabDiskHygieneOverlay(_ModelOverlayDocument):
    """``node_lab_disk_hygiene_effect``: the lane census the sweep reads, relative to the registry root."""

    census_path: NonBlank


class ModelPrincipalGrantAuditBrokerLogin(_ModelOverlayDocument):
    """Where a pod's broker login comes from (OMN-24239): the secret store node writes the two stored values to ``env_file``.

    ``user_env`` and ``password_env`` are the names of the stored values in the settings store's ``/shared/env``
    folder, and the names the env file gives them. ``env_file`` is an absolute path under the pod's home.
    """

    user_env: NonBlank
    password_env: NonBlank
    env_file: NonBlank


class ModelPrincipalGrantAuditOverlay(_ModelOverlayDocument):
    """``node_principal_grant_audit_effect``: the audit script, grants file, issuer container and role the machine principal grant audit runs (OMN-21622)

    ``issuer_container`` is null on a host with no container that holds the broker identity (a pod on the lab cluster):
    the audit then reads the identity from its environment, which the optional ``broker_login`` section tells the secret
    store node to write from the settings store (OMN-24239).
    """

    infra_checkout: NonBlank
    script: NonBlank
    grants_file: NonBlank
    issuer_container: NonBlank | None
    overlay_source: NonBlank
    ledger_file: NonBlank
    role: NonBlank
    timeout_seconds: Annotated[int, Field(gt=0, strict=True)]
    broker_login: ModelPrincipalGrantAuditBrokerLogin | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_mount_target_key(cls, data: object) -> object:
        """A document that still names ``overlay_mount_target`` carries the same value under ``overlay_source``."""
        if (
            isinstance(data, dict)
            and "overlay_mount_target" in data
            and "overlay_source" not in data
        ):
            data = dict(data)
            data["overlay_source"] = data.pop("overlay_mount_target")
        return data


class ModelSharedCatalogLine(_ModelOverlayDocument):
    """One line a rendered catalog rewrites in every pull request that touches it, scoped to the files that hold it.

    ``path`` is a glob matched against the whole path of a changed file; ``line`` is a regular expression searched
    in a removed line (stripped). A removed line that matches both never counts toward a diff's scored digest. The
    expression is compiled once, when the document loads, and an expression that does not compile refuses the load.
    """

    path: NonBlank
    line: NonBlank
    _compiled: re.Pattern[str] = PrivateAttr()

    @field_validator("line")
    @classmethod
    def _line_compiles(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(
                f"shared catalog line pattern {value!r} does not compile: {exc}"
            ) from None
        return value

    def model_post_init(self, __context: object) -> None:
        self._compiled = re.compile(self.line)

    def matches(self, path: str, text: str) -> bool:
        """True when a removed line ``text`` of the file ``path`` is this declared catalog line."""
        return fnmatch(path, self.path) and self._compiled.search(text) is not None


class ModelDuplicateGuardGeneratedPathsOverlay(_ModelOverlayDocument):
    """``node_pr_duplicate_guard_compute``: per repository, what every pull request of a kind rewrites.

    ``generated_paths``: the files a repository regenerates. ``shared_catalog_lines`` (optional, beside it): the
    lines of a rendered catalog that every pull request touching it rewrites, each a path glob and a line pattern.
    """

    generated_paths: dict[NonBlank, tuple[NonBlank, ...]] = Field(min_length=1)
    shared_catalog_lines: dict[NonBlank, tuple[ModelSharedCatalogLine, ...]] = Field(
        default_factory=dict
    )


class ModelRouteCheckOverlay(_ModelOverlayDocument):
    """``node_delegation_rubric_check_compute``: the served model id of the local rung (OMN-19184)."""

    route_check_local_model: NonBlank


class ModelAbCompareRegistryEntry(_ModelOverlayDocument):
    """One model of the A/B compare registry; ``model_id_default`` may be empty, which skips the model."""

    id: NonBlank
    display_name: NonBlank
    protocol: NonBlank
    location: NonBlank
    cost_per_1k_input: float = Field(ge=0)
    cost_per_1k_output: float = Field(ge=0)
    context_window: int = Field(gt=0)
    endpoint_env: str | None = None
    endpoint: str | None = None
    model_id_env: str | None = None
    model_id_default: str | None = None
    model_id: str | None = None
    requires_key: str | None = None


class ModelAbCompareRegistryOverlay(_ModelOverlayDocument):
    """``node_ab_compare_orchestrator``: the whole registry of models the A/B compare runs (OMN-19184)."""

    schema_version: NonBlank
    models: tuple[ModelAbCompareRegistryEntry, ...] = Field(min_length=1)


class ModelPytestHostGuardOverlay(_ModelOverlayDocument):
    """``node_pytest_full_suite_host_guard``: per host-table row label the ``PREPUSH_*`` variable that
    replaces that row's hostname (OMN-19184)."""

    legacy_override_by_label: dict[NonBlank, NonBlank]


__all__ = [
    "ModelAbCompareRegistryEntry",
    "ModelAbCompareRegistryOverlay",
    "ModelDuplicateGuardGeneratedPathsOverlay",
    "ModelIntegrationSweepOverlay",
    "ModelLabDiskHygieneOverlay",
    "ModelLabSliPackOverlay",
    "ModelPrincipalGrantAuditBrokerLogin",
    "ModelPrincipalGrantAuditOverlay",
    "ModelPytestHostGuardOverlay",
    "ModelRouteCheckOverlay",
    "ModelRuntimeHostOverlay",
]
