# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The codegen factory's input and the frame the program renders from it.

A spec declares the node's input fields, output fields and written rule. A program writes everything that
follows from the declarations; the model writes one decision function from the rule.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCodegenDeclaredField(BaseModel):
    """One field as a node contract's ``inputs:`` or ``outputs:`` block declares it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str | list[str]
    required: bool | None = None
    default: object = None
    enum: tuple[str, ...] = ()
    nullable: bool = False
    items: dict[str, object] | None = None
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    schema_ref: str = ""

    def row_declaration(self) -> ModelCodegenRows | None:
        """The declared rows of a list, when ``items`` names their fields.

        Raises:
            pydantic.ValidationError: ``items`` names fields and is not a usable row declaration.
        """
        if self.items is None or "fields" not in self.items:
            return None
        return ModelCodegenRows.model_validate(self.items)


class ModelCodegenRows(BaseModel):
    """The named, typed fields of each row of a list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["object", "dict"]
    fields: dict[str, ModelCodegenDeclaredField] = Field(min_length=1)


class ModelCodegenSpec(BaseModel):
    """The factory input: a declarative description of the node to generate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_name: str = Field(min_length=1, description="PascalCase node class name.")
    namespace: str = Field(min_length=1, description="Contract namespace.")
    archetype: str = Field(
        min_length=1, description="compute | effect | reducer | orchestrator."
    )
    base_class: str = Field(
        default="NodeCompute", description="Base class the generated class inherits."
    )
    handler_method: str = Field(
        default="handle", description="Required handler method name."
    )
    description: str = Field(default="", description="Folded into contract metadata.")
    inputs: dict[str, ModelCodegenDeclaredField] = Field(
        min_length=1, description="Declared input fields, in declaration order."
    )
    outputs: dict[str, ModelCodegenDeclaredField] = Field(
        min_length=1, description="Declared output fields, in declaration order."
    )
    rule: str = Field(
        min_length=1,
        description="The written rule the decision function implements.",
    )
    target_root: str = Field(
        default="", description="Directory the generated files are written under."
    )
    correlation_id: str = Field(
        default="",
        description=(
            "Run identity copied from the dispatch envelope at the def-B boundary "
            "so the envelope-free orchestrator can seed reducer state."
        ),
    )
    command_topic: str = Field(
        default="",
        description="Topic that asks the node to run; declared, not derived.",
    )
    terminal_topic: str = Field(
        default="",
        description="Topic the result is published on; declared, not derived.",
    )
    owner: str = Field(default="", description="Who answers for the node.")
    caller_ticket: str = Field(
        default="", description="Ticket that owes the node its caller (OMN-n)."
    )
    caller_criterion: str = Field(
        default="", description="Acceptance criterion of that ticket (ACn)."
    )
    handler_test_source: str = Field(
        default="",
        description=(
            "One test per generated handler (OMN-21153): a pytest module "
            "exercising the generated class. The factory's acceptance control "
            "runs it against the generated handler and against a stubbed "
            "mutant of it, and accepts the handler only when the test passes "
            "the real handler and fails the mutant. It imports the generated "
            "handler from the top-level package the control lays out "
            "(node_<stem>.handlers.handler_<stem>)."
        ),
    )

    @property
    def handler_class_name(self) -> str:
        """Class name of the generated handler; a compute node's carries the prefix."""
        if self.archetype == "compute":
            return f"Handler{self.node_name}"
        return self.node_name

    def missing_compute_facts(self) -> tuple[str, ...]:
        """Declared facts a compute spec lacks; other kinds declare none here."""
        if self.archetype != "compute":
            return ()
        return tuple(
            name
            for name in (
                "command_topic",
                "terminal_topic",
                "owner",
                "caller_ticket",
                "caller_criterion",
            )
            if not str(getattr(self, name)).strip()
        )


class ModelDecisionFrame(BaseModel):
    """What the program wrote: everything but the body of the decision function."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    models_source: str = Field(
        min_length=1, description="The request and result models module."
    )
    handler_imports: str = Field(
        min_length=1, description="The handler module's import block."
    )
    handler_class: str = Field(min_length=1, description="Base and handler class.")
    decide_signature: str = Field(
        min_length=1, description="The decision function's ``def`` line."
    )
    row_models: tuple[str, ...] = Field(
        default=(),
        description="Row model names in the models module, nested ones first.",
    )


__all__ = [
    "ModelCodegenDeclaredField",
    "ModelCodegenRows",
    "ModelCodegenSpec",
    "ModelDecisionFrame",
]
