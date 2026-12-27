# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_github_repo_write_effect: the labels a pr_label write may touch, the repository variables a
repo_variable_set/get write may read or write and the self-hosted runners a runner_list/remove write may act on, none
in code.

Found at ``<root>/node_github_repo_write_effect/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``. The
package ships ``overlay.example.yaml`` with synthetic values. Nothing here has a default: an absent key refuses the load.

``repo_variables`` names each allowed repository variable and the file its value is read from, so no value is ever in
code, on a command line or on a request; names or values that look like secrets are refused. An entry's ``format``
reads the source as the value itself (``text``) or as a YAML document in the overlays repository whose declared
``select`` key's value is rendered as compact JSON (``json_compact``) or, for a string, used as it is (``scalar``).

``runner_group_reads`` names each (organization, runner group id) pair a runner_group_get may read: a group of another
id, or of another organization, is never read. A runner_group_member_list is bounded by the same key.

``runner_group_moves`` names each (organization, runner group id, runner name) a runner_group_member_add may move:
another runner, or another group, is never touched.

``required_contexts`` names each (repository, branch, context) a required_context_apply may add to a branch's
protection: any other repository, branch or context is refused before any GitHub call.

``runner_removals`` names each organization whose runners a lane may list and, per organization, the runners a
runner_remove may delete: an offline runner of another name is never deleted.

``org_secret_sets`` names each organization Actions secret an org_secret_set write may set: the organization, the name,
the visibility (``selected`` with the repositories it names, or ``private`` or ``all``) and the secret store reference
the value is read under. It is its own key and never loosens ``repo_variables``, whose name markers still refuse a
secret.

The document also carries ``event_bus`` and ``comment_author_logins`` for their own readers; they are optional here
because the node never reads them, and each reader refuses on its own when its key is absent.

``repo_secret_sets`` names each repository Actions secret a repo_secret_set write may set: one repository, one secret
name and the store reference. It is apart from ``org_secret_sets``, so neither list allows the other write.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.bus_binding.model_node_event_bus import ModelNodeEventBus
from omnimarket.nodes.node_github_repo_write_effect.services.repo_variable import (
    inline_variable_value,
)

NODE_NAME = "node_github_repo_write_effect"


class ModelPrLabelOverlay(BaseModel):
    """The labels a pr_label write may add or remove; a label outside this set is refused before any GitHub call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_labels: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelPrLabelOverlay:
        if len(self.allowed_labels) != len(set(self.allowed_labels)):
            raise ValueError("an allowed label is named twice")
        if any(not label.strip() for label in self.allowed_labels):
            raise ValueError("an allowed label is empty")
        return self


class ModelRepoVariablesEntry(BaseModel):
    """One repository variable the overlay allows the node to read or write.

    ``format`` selects how ``source`` is read: ``text`` holds the value itself,
    ``json_compact`` holds a YAML document that declares ``variable`` and
    ``repository`` and whose ``select`` key's value the variable carries,
    rendered as compact JSON.

    An entry may instead carry the value inline in ``value`` (OMN-19998), so a record of
    the settings store holds the whole entry and no file under the overlay root is read:
    ``json_compact`` renders the JSON value as compact JSON, ``text`` takes a string as it
    is. Exactly one of ``source`` and ``value`` is given, and an inline entry carries no
    ``select``. The value rides in the audit row of the set and holds no secret.

    ``allow_empty_list`` (``json_compact`` only, OMN-24239) lets a list be shortened to
    nothing: an empty list is then written as ``[]``. Without it, and for every other
    empty or absent value, the set is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
    source: str | None = None
    format: Literal["text", "json_compact", "scalar"] = "text"
    select: str | None = None
    value: JsonValue | None = None
    allow_empty_list: bool = False

    @model_validator(mode="after")
    def _shape(self) -> ModelRepoVariablesEntry:
        if self.allow_empty_list and self.format != "json_compact":
            raise ValueError("allow_empty_list is only for a json_compact entry")
        if (self.source is None) == (self.value is None):
            raise ValueError(
                "a repository variable names exactly one of source and value"
            )
        if self.value is not None:
            if self.select is not None:
                raise ValueError("an inline repository variable must not carry select")
            if self.format == "scalar":
                raise ValueError(
                    "an inline repository variable is text or json_compact"
                )
            if self.format == "text" and not isinstance(self.value, str):
                raise ValueError("an inline text repository variable is a string")
            if (
                self.format == "json_compact"
                and isinstance(self.value, str | list | dict)
                and not self.value
                and not (self.allow_empty_list and isinstance(self.value, list))
            ):
                raise ValueError("an inline repository variable value is empty")
            return self
        if self.format in ("json_compact", "scalar"):
            if self.select is None or not self.select.strip():
                raise ValueError(
                    "a json_compact or scalar repository variable source requires select, "
                    "the name of the document's top-level key the variable holds"
                )
        elif self.select is not None:
            raise ValueError("a text repository variable source must not carry select")
        return self


class ModelRepoVariablesOverlay(BaseModel):
    """The repository variables a repo_variable_set/get write may touch, none in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRepoVariablesEntry, ...] = Field(min_length=1)
    refuse_name_markers: tuple[str, ...] = Field(min_length=1)
    refuse_value_markers: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRepoVariablesOverlay:
        for marker in self.refuse_name_markers:
            if not marker.strip():
                raise ValueError("a refuse_name_marker is blank")
        for marker in self.refuse_value_markers:
            if not marker.strip():
                raise ValueError("a refuse_value_marker is blank")
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.repository.lower(), entry.name)
            if key in seen:
                raise ValueError(
                    f"a repository variable is named twice: "
                    f"{entry.repository} {entry.name}"
                )
            seen.add(key)
            if entry.source is not None:
                if not entry.source.strip():
                    raise ValueError("a repository variable source is blank")
                if entry.source.startswith("/") or ".." in entry.source.split("/"):
                    raise ValueError(
                        "a repository variable source must be a relative path under "
                        "the overlay root"
                    )
            lowered_name = entry.name.lower()
            if any(m.lower() in lowered_name for m in self.refuse_name_markers):
                raise ValueError(
                    "a repository variable name carries a refuse_name_marker, "
                    f"and a secret can never be allowlisted: {entry.name}"
                )
        return self


class ModelRunnerEntry(BaseModel):
    """One organization whose runners a lane may list, and one of its runners
    a runner_remove may delete; no runner is named in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class ModelRunnerGroupEntry(BaseModel):
    """One runner group a runner_group_get read may act on; no group id is named in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    group_id: int = Field(gt=0)


class ModelRunnerGroupReadOverlay(BaseModel):
    """The runner groups a runner_group_get read may act on, none in code.

    ``runner_group_get`` is served only for a named (organization, group_id) pair.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRunnerGroupEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRunnerGroupReadOverlay:
        seen: set[tuple[str, int]] = set()
        for entry in self.entries:
            key = (entry.organization.lower(), entry.group_id)
            if key in seen:
                raise ValueError(
                    "a runner group read entry is named twice: "
                    f"{entry.organization} {entry.group_id}"
                )
            seen.add(key)
        return self


class ModelRunnerGroupMoveEntry(BaseModel):
    """One runner a runner_group_member_add may move into one runner group."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    group_id: int = Field(gt=0)
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class ModelRunnerGroupMoveOverlay(BaseModel):
    """The runner moves a runner_group_member_add may make, none in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRunnerGroupMoveEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRunnerGroupMoveOverlay:
        seen: set[tuple[str, int, str]] = set()
        for entry in self.entries:
            key = (entry.organization.lower(), entry.group_id, entry.name)
            if key in seen:
                raise ValueError(
                    "a runner group move entry is named twice: "
                    f"{entry.organization} {entry.group_id} {entry.name}"
                )
            seen.add(key)
        return self


class ModelRunnerRemovalOverlay(BaseModel):
    """The runners a runner_list/runner_remove write may act on, none in code.

    ``runner_list`` is served for an organization named by at least one entry;
    ``runner_remove`` only for a named (organization, name) pair.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRunnerEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRunnerRemovalOverlay:
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.organization.lower(), entry.name)
            if key in seen:
                raise ValueError(
                    "a runner removal entry is named twice: "
                    f"{entry.organization} {entry.name}"
                )
            seen.add(key)
        return self


class ModelRequiredContextEntry(BaseModel):
    """One (repository, branch, context) a required_context_apply may add; none is named in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    branch: str = Field(pattern=r"^[A-Za-z0-9._/-]+$")
    context: str = Field(min_length=1, max_length=200)


class ModelRequiredContextOverlay(BaseModel):
    """The required contexts a required_context_apply may add, per repository and branch, none in code.

    The operation is served only for a named (repository, branch, context) triple; any other repository,
    branch or context is refused before any GitHub call.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRequiredContextEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRequiredContextOverlay:
        seen: set[tuple[str, str, str]] = set()
        for entry in self.entries:
            key = (entry.repository.lower(), entry.branch, entry.context)
            if key in seen:
                raise ValueError(
                    "a required context entry is named twice: "
                    f"{entry.repository} {entry.branch} {entry.context}"
                )
            seen.add(key)
        return self


class ModelOrgSecretSetEntry(BaseModel):
    """One organization Actions secret the node may set, none in code.

    ``secret_ref`` is the name the value is read under from the secret store, never the
    value. ``visibility`` is the one the secret is set with: ``selected`` names the
    ``repositories`` (of the same organization) it is visible to, and ``private`` and
    ``all`` name none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
    secret_ref: str = Field(pattern=r"^[A-Za-z0-9_./:-]{1,200}$")
    visibility: Literal["selected", "private", "all"]
    repositories: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> ModelOrgSecretSetEntry:
        if self.visibility == "selected":
            if not self.repositories:
                raise ValueError(
                    "a selected org secret names the repositories it is visible to"
                )
        elif self.repositories:
            raise ValueError("only a selected org secret names repositories")
        seen: set[str] = set()
        for repository in self.repositories:
            owner, _, repo_name = repository.partition("/")
            if (
                not re.fullmatch(r"[A-Za-z0-9_.-]+", owner)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo_name)
                or owner.lower() != self.organization.lower()
            ):
                raise ValueError(
                    "an org secret repository must be <organization>/<name> of "
                    f"the entry's own organization: {repository}"
                )
            if repository.lower() in seen:
                raise ValueError(
                    f"an org secret repository is named twice: {repository}"
                )
            seen.add(repository.lower())
        return self


class ModelOrgSecretSetsOverlay(BaseModel):
    """The organization secrets an org_secret_set write may set, none in code.

    Its own overlay key: the ``repo_variables`` path refuses a secret-shaped name and
    this list never loosens that, it is read by no other operation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelOrgSecretSetEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelOrgSecretSetsOverlay:
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.organization.lower(), entry.name)
            if key in seen:
                raise ValueError(
                    f"an org secret is named twice: {entry.organization} {entry.name}"
                )
            seen.add(key)
        return self


class ModelRepoSecretSetEntry(BaseModel):
    """One repository Actions secret the node may set, none in code.

    ``secret_ref`` is the name of the store entry the value is read under, never the value.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
    secret_ref: str = Field(pattern=r"^[A-Za-z0-9_./:-]{1,200}$")


class ModelRepoSecretSetsOverlay(BaseModel):
    """The repository secrets a repo_secret_set write may set.

    Its own overlay key: an entry here allows no organization write, and an
    ``org_secret_sets`` entry allows no repository write.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[ModelRepoSecretSetEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> ModelRepoSecretSetsOverlay:
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.repository.lower(), entry.name)
            if key in seen:
                raise ValueError(
                    f"a repository secret is named twice: {entry.repository} {entry.name}"
                )
            seen.add(key)
        return self


class ModelLabParityOverlay(BaseModel):
    """Where a repository keeps its lab parity manifest; the path is not named in code.

    pr_create and pr_edit supply the manifest's statements to a repository whose base
    branch carries this file.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest_path: str = Field(pattern=r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")


class ModelRepoWriteOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_label: ModelPrLabelOverlay
    required_contexts: ModelRequiredContextOverlay | None = None
    repo_variables: ModelRepoVariablesOverlay | None = None
    runner_removals: ModelRunnerRemovalOverlay | None = None
    runner_group_reads: ModelRunnerGroupReadOverlay | None = None
    runner_group_moves: ModelRunnerGroupMoveOverlay | None = None
    org_secret_sets: ModelOrgSecretSetsOverlay | None = None
    repo_secret_sets: ModelRepoSecretSetsOverlay | None = None
    lab_parity: ModelLabParityOverlay | None = None
    event_bus: ModelNodeEventBus | None = None
    comment_author_logins: tuple[str, ...] | None = None

    @field_validator("comment_author_logins")
    @classmethod
    def _comment_author_logins(
        cls, value: tuple[str, ...] | None
    ) -> tuple[str, ...] | None:
        if value is None:
            return value
        if not value:
            raise ValueError("comment_author_logins is empty")
        seen: set[str] = set()
        for login in value:
            if not login.strip():
                raise ValueError("a comment author login is blank")
            if login in seen:
                raise ValueError("a comment author login is named twice")
            seen.add(login)
        return value


class ModelRepoWriteSettableOverlay(ModelRepoWriteOverlay):
    """The document a set of this node's overlay is validated as (OMN-27928).

    A set publishes the record and an audit row holding the new value, so an inline value
    carrying a ``refuse_value_marker`` is refused here, before either. It is not part of
    ``ModelRepoWriteOverlay``: a stored record that already holds one must still load, and
    the write node refuses that one variable ``secret_refused``.
    """

    @model_validator(mode="after")
    def _no_marked_inline_value(self) -> ModelRepoWriteSettableOverlay:
        variables = self.repo_variables
        if variables is None:
            return self
        markers = tuple(m.lower() for m in variables.refuse_value_markers)
        for entry in variables.entries:
            if entry.value is None:
                continue
            rendered = inline_variable_value(
                entry.value, fmt=entry.format, max_chars=sys.maxsize
            ).lower()
            if any(marker in rendered for marker in markers):
                raise ValueError(
                    "a repository variable value carries a refuse_value_marker, "
                    f"and a secret can never be allowlisted: {entry.name}"
                )
        return self


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelRepoWriteOverlay:
    return load_structured_overlay(NODE_NAME, ModelRepoWriteOverlay, environ)
