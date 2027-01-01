# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closed word of each next-step decision and the contract table that reads it."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.models.rsd_delivery.model_next_step import (
    ExceptionStep,
    NamedException,
    NextStep,
    ObservationWord,
)


class StepName(StrEnum):
    """The five decisions that answer a word, in no particular order."""

    identity = "identity"
    orders = "orders"
    state = "state"
    checks = "checks"
    readings = "readings"


class IdentityWord(StrEnum):
    """What identity_word answers."""

    heads_differ = "heads_differ"
    merge_revision_mismatch = "merge_revision_mismatch"
    head_unread = "head_unread"
    claim_unread = "claim_unread"
    readings_unread = "readings_unread"
    proof_unread = "proof_unread"
    reading_stale = "reading_stale"
    ticket_not_single = "ticket_not_single"
    owner_ambiguous = "owner_ambiguous"
    passes = "passes"


class OrdersWord(StrEnum):
    """What orders_word answers."""

    no_order = "no_order"
    orders_unread = "orders_unread"
    held_by_order = "held_by_order"
    key_needed = "key_needed"


class StateWord(StrEnum):
    """What state_word answers."""

    open = "open"
    closed = "closed"
    worker_count = "worker_count"
    worker_unread = "worker_unread"
    not_adopted = "not_adopted"
    use_unread = "use_unread"
    use_missing = "use_missing"
    used = "used"


class ChecksWord(StrEnum):
    """What checks_word answers."""

    pending = "pending"
    checks_unread = "checks_unread"
    checks_incomplete = "checks_incomplete"
    cause_unclassified = "cause_unclassified"
    history_unknown = "history_unknown"
    test_failure = "test_failure"
    rerun_needed = "rerun_needed"
    guard_on_ready = "guard_on_ready"
    settled = "settled"


class ReadingsWord(StrEnum):
    """What readings_word answers."""

    refused_history_unknown = "refused_history_unknown"
    refused = "refused"
    writer_unknown = "writer_unknown"
    missing = "missing"
    proof_missing = "proof_missing"
    held = "held"
    green = "green"


class WordKind(StrEnum):
    """What a word does: go on to the next decision, or be one kind of answer."""

    goes_on = "continue"
    observations = "observations"
    exception = "exception"
    refusal = "refusal"


class OwnerSource(StrEnum):
    """Where the owner of an answer comes from."""

    claim = "claim"
    worker = "worker"
    none = "none"


class ModelStepWordRow(BaseModel):
    """One row of the contract block step_words.

    The step of an exception is not named here: the contract block
    named_exceptions.steps holds it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    word: str
    kind: WordKind
    observations: tuple[ObservationWord, ...] = ()
    step: NextStep | None = None
    exception: NamedException | None = None
    owner: OwnerSource | None = None
    reason: str | None = None
    reason_from_order: bool = False

    @model_validator(mode="after")
    def _whole_answer(self) -> ModelStepWordRow:
        stops = self.kind is not WordKind.goes_on
        if stops != (self.owner is not None):
            raise ValueError(f"row {self.word}: a stopping row has an owner")
        if int(bool(self.reason)) + int(self.reason_from_order) != int(stops):
            raise ValueError(
                f"row {self.word}: a stopping row has exactly one of reason "
                "and reason_from_order"
            )
        if (self.kind is WordKind.observations) != (self.step is not None):
            raise ValueError(f"row {self.word}: only observations name a step")
        if (self.kind is WordKind.exception) != (self.exception is not None):
            raise ValueError(f"row {self.word}: only an exception row names one")
        if not stops and self.observations:
            raise ValueError(f"row {self.word}: a word that goes on observes nothing")
        return self


class ModelStepTable(BaseModel):
    """The order of the decisions, the row of every word and the exception steps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    order: tuple[StepName, ...]
    rows: dict[str, ModelStepWordRow]
    exception_steps: dict[NamedException, ExceptionStep]
    owner_none_line: str
