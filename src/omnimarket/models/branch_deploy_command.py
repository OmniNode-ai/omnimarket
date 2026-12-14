# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result models for node_branch_deploy_command_effect."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The deploy agent's own shapes for a sibling_tags entry: the sibling repo the departure pins and the dev tag
# it pins it to (the tag shape the sibling pins themselves carry, e.g. in the sibling-pin train floor).
_SIBLING_REPO = re.compile(r"^[a-z][a-z0-9_]*$")
_SIBLING_TAG = re.compile(r"^dev-[0-9]{14}-[0-9a-f]{12}$")
# The longest window the deploy agent lets a one-shot code-ref pin hold (CODE_REF_PIN_MAX_TTL_MINUTES there).
CODE_REF_PIN_MAX_TTL_MINUTES = 240


class ModelBranchDeployCommandRequest(BaseModel):
    """The typed request to sign and publish the deploy agent's rebuild command over the bus.

    ``form`` picks the command's shape: the default ``pr`` form is today's command, built around a pull request
    number; the explicit ``tag_departure`` form is a tag departure, which refuses a pull request number and instead
    carries ``sibling_tags``, the sibling repos' dev tags the departure pins; the ``code_ref_pin`` form is the dev
    deploy agent's signed code-ref pin command (set or release a named pull request head), which carries ``action``,
    ``branch``, ``head``, ``pr``, ``ticket`` and ``ttl_minutes`` and only ever names the dev lane.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    mode: Literal["deploy", "rollback"]
    form: Literal["pr", "tag_departure", "code_ref_pin"] = "pr"
    runtime_lane: str = Field(min_length=1)
    repo: str = Field(default="", pattern=r"^([a-z][a-z0-9_]*)?$")
    pr_number: int | None = Field(default=None, ge=1)
    git_ref: str = Field(default="", pattern=r"^([0-9a-f]{40})?$")
    image_ref: str = ""
    overlay_ref: str = Field(default="", pattern=r"^([0-9a-f]{40})?$")
    # OMN-27498: a dev runtime member host key; the deploy agent redeploys that member from the dev build.
    member: str = Field(default="", pattern=r"^(([a-z]+:)?[a-z0-9]+)?$")
    sibling_tags: dict[str, str] = Field(default_factory=dict)
    rollback_actor: str = ""
    rollback_reason: str = ""
    requested_by: str = Field(min_length=1)
    # The code_ref_pin form's own cells (the deploy agent's ModelDevLaneCodeRefPinCommand).
    action: Literal["set", "release"] | None = None
    branch: str = ""
    head: str = Field(default="", pattern=r"^([0-9a-f]{40})?$")
    pr: int = Field(default=0, ge=0)
    ticket: str = Field(default="", pattern=r"^(OMN-[0-9]+)?$")
    ttl_minutes: int = Field(default=0, ge=0, le=CODE_REF_PIN_MAX_TTL_MINUTES)

    @field_validator("sibling_tags")
    @classmethod
    def _well_shaped_sibling_tags(cls, value: dict[str, str]) -> dict[str, str]:
        for repo, tag in value.items():
            if _SIBLING_REPO.fullmatch(repo) is None:
                raise ValueError(f"sibling_tags key {repo!r} is not a repo name")
            if _SIBLING_TAG.fullmatch(tag) is None:
                raise ValueError(
                    f"sibling_tags value {tag!r} for repo {repo!r} is not a dev tag"
                )
        return value

    @model_validator(mode="after")
    def _member_is_a_dev_lane_pr_form_cell(self) -> ModelBranchDeployCommandRequest:
        if self.member and (self.runtime_lane != "dev" or self.form != "pr"):
            raise ValueError("member is carried by the pr form on the dev lane only")
        return self

    @model_validator(mode="after")
    def _form_agrees_with_the_rest(self) -> ModelBranchDeployCommandRequest:
        if self.form == "code_ref_pin":
            self._check_code_ref_pin()
            return self
        if (
            self.action is not None
            or self.branch
            or self.head
            or self.pr
            or self.ticket
            or self.ttl_minutes
        ):
            raise ValueError("only form 'code_ref_pin' carries the pin cells")
        if not (
            self.repo and self.git_ref and self.rollback_actor and self.rollback_reason
        ):
            raise ValueError(
                "forms 'pr' and 'tag_departure' need repo, git_ref, rollback_actor and rollback_reason"
            )
        if self.form == "pr":
            if self.pr_number is None:
                raise ValueError("form 'pr' needs a pr_number")
            if self.sibling_tags:
                raise ValueError(
                    "form 'pr' refuses sibling_tags; the tag-departure form carries them"
                )
        else:
            if self.pr_number is not None:
                raise ValueError(
                    "form 'tag_departure' refuses a pr_number; it carries sibling_tags instead"
                )
            if self.mode != "deploy":
                raise ValueError("form 'tag_departure' needs mode 'deploy'")
            if not self.sibling_tags:
                raise ValueError("form 'tag_departure' needs a non-empty sibling_tags")
        return self

    def _check_code_ref_pin(self) -> None:
        if self.runtime_lane != "dev":
            raise ValueError("form 'code_ref_pin' is for the dev lane only")
        if self.mode != "deploy":
            raise ValueError("form 'code_ref_pin' needs mode 'deploy'")
        if self.action is None:
            raise ValueError("form 'code_ref_pin' needs an action, set or release")
        if (
            self.pr_number is not None
            or self.sibling_tags
            or self.git_ref
            or self.image_ref
            or self.overlay_ref
        ):
            raise ValueError(
                "form 'code_ref_pin' carries branch, head, pr, ticket and ttl_minutes, not the rebuild cells"
            )
        pin_cells = bool(
            self.branch or self.head or self.pr or self.ticket or self.ttl_minutes
        )
        if self.action == "set":
            if not (
                self.branch
                and self.head
                and self.pr > 0
                and self.ticket
                and self.ttl_minutes > 0
            ):
                raise ValueError(
                    "set needs branch, head, pr, ticket and a time limit in minutes"
                )
        elif pin_cells:
            raise ValueError("release names no branch, head, pr, ticket or time limit")


class ModelBranchDeployCommandResult(BaseModel):
    """The typed result of publishing the deploy agent's rebuild command over the bus (no trigger)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    mode: Literal["deploy", "rollback"]
    status: Literal["published", "refused", "failed", "slotted"]
    detail: str = ""
    # Set only on status ``slotted`` (OMN-26637): the pre-PR slot descriptor JSON a pr-form omnimarket head came up on.
    slot_descriptor: str = ""
    # Set only on a key mismatch refusal (OMN-24396): the one-way check values of both keys, never a key.
    signer_key_check: str = ""
    agent_key_check: str = ""
    # Set only when the signer's key was compared with the secret store's key (OMN-24611 verify_env_key); the agent
    # was not asked then, so ``agent_key_check`` stays empty.
    store_key_check: str = ""
