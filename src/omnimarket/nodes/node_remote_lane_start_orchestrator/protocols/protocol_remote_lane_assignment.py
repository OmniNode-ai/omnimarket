# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decisions of a start that belongs to an assignment (OMN-28588)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from omnimarket.models.placer_assignment.model_placer_assignment import RunIdentity
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
    EnumClaimReading,
    EnumCloseReading,
    EnumStartRefusalField,
    ModelBriefDeclaration,
    ModelRealStartFacts,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    ModelRemoteLaneStartRequest,
)


class ProtocolRemoteLaneAssignment(Protocol):
    """One method is one plain decision."""

    def judge_assignment(
        self,
        run: RunIdentity,
        real: ModelRealStartFacts,
        host: str | None,
        now: datetime,
        lease_ends_at: datetime | None,
    ) -> EnumStartRefusalField | None:
        """Answer None when the start fits its assignment, else exactly one field name.

        `run` is the assignment's run identity, `real` what this start will really use, `host` the host the start was
        placed on or None for "not placed yet", `now` the clock read for this asking, `lease_ends_at` the end of the
        queue line's lease. Judge in this one order and answer the first that fails:
        (1) the assignment's own parts, in the order repository, commit, brief_digest, ticket, arm, criteria, host,
        attempt, lease_ends_at. A part is missing when `run.facts` is None (then answer repository), when the value is
        None, an empty text or an empty tuple, when criteria holds only empty texts, and for repository when it is not
        exactly one owner and one name joined by one "/" (a bare name, an empty owner or name, a third part, a
        backslash, or a part that is "." or ".." is missing). attempt is `run.attempt` and is missing when below 1.
        lease_ends_at is missing when None or when it carries no time offset.
        (2) the real facts, each missing (None, empty) or unequal to the assignment's, in the order repository, commit,
        brief_digest, ticket, arm, criteria, attempt. Criteria are compared without order and without doubles: both
        sides sorted with each label once. Nothing else is normalized: no case folding and no trimming.
        (3) the lease: `now` at or after `lease_ends_at` answers lease_ends_at.
        (4) the host, only when `host` is not None: `host` unequal to `run.facts.host` answers host.
        (5) the lease again (the same test as (3)).
        It keeps nothing, changes nothing and does not sort or rewrite what it was given.
        """
        ...

    def single_assignment_text(self, values: tuple[str, ...]) -> str | None:
        """The one JSON object text an assignment argument carries, or None for a refusal as `assignment`.

        `values` holds every value the argument was given with, in order. Answer None when it is given more than once
        (whatever the values), when the one value is an empty text, is not JSON, is JSON null or any JSON value that is
        not an object, or holds the same key twice in one object. Otherwise answer the value unchanged. An empty tuple
        means the argument was not given; this function is then not asked. Never raise.
        """
        ...

    def assignment_shape_is_strict(self, text: str) -> bool:
        """True when the JSON object `text` has only known keys and every value has the field's own JSON type.

        Known keys: at the top `run` (an object) and `lease_ends_at` (a text with a time offset in ISO 8601, or
        absent); in `run` line_key, grant_id, text_digest, assignment_digest (texts), send_number, attempt, revision,
        lease_number (whole JSON numbers: true, "1" and 1.0 are refused) and `facts` (an object, or null, or absent);
        in `facts` repository, commit, brief_digest, ticket, arm, host (texts or null) and criteria (a list of texts,
        or null). Every key of `run` other than `facts` and `attempt` must be present with a value; `attempt` and any
        part of `facts`, and `facts` itself and `lease_ends_at`, may be absent or null (they are then judged as
        missing parts, not here). `run` absent, null or not an object is False. An unknown key at any level is False.
        Never raise.
        """
        ...

    def first_missing_assignment_part(self, text: str) -> EnumStartRefusalField | None:
        """The first missing part of an assignment argument that passed assignment_shape_is_strict, or None.

        Order: repository, commit, brief_digest, ticket, arm, criteria, host, attempt, lease_ends_at. What "missing"
        means is what judge_assignment says for the assignment's own parts; here an absent key and null are missing
        too, attempt included. No real fact, no brief and no clock is looked at.
        """
        ...

    def declared_in_brief(self, text: str, lane: str) -> ModelBriefDeclaration:
        """The arm and the criteria labels the brief text declares for this lane.

        arm: the grammar of the remote-lane runner's CLAIM line. A CLAIM line is any line holding exactly
        "| CLAIM | lane=<lane> |" (single spaces), where the lane value is exactly `lane`. In the rest of that line,
        after "lane=<lane> |", an arm value stands at the start or after a "|", after optional spaces, as "arm="
        followed by characters other than white space, "|" and a double quote (at least one). Lines inside code fences
        count. No value, or two values that differ (on one line or on several), is None.
        criteria: every line made only of: spaces or tabs, an optional "-" or "*", spaces or tabs, "proves:" in any
        case, spaces or tabs, one or more labels (the letters AC in any case and digits) separated by spaces, tabs or
        commas, spaces or tabs. Lines inside a code fence are left out (a line whose first non-space characters are
        three backticks or three tildes opens a fence and the next line starting so with the same three closes it; the
        fence lines too), and so are quoted lines (first non-space character ">"). The labels are the capital "AC" and
        digits words of the matched list (a label written "ac2" is not one), in reading order, each once. No label at
        all is None. On a text without fences and quoted lines these are the labels the queue intake reader
        `delivers_of` reads. Never raise.
        """
        ...

    def brief_has_one_place(self, engine_argv: tuple[str, ...]) -> bool:
        """True when the raw engine argument template holds exactly one place for the brief, whole and alone.

        Take every argument apart as str.format does (string.Formatter().parse), before anything is filled. True only
        when exactly one field in the whole template has the name `brief`, that argument is exactly the text `{brief}`
        (no conversion, no format spec, no text before or after), and no other field name begins with `brief.` or
        `brief[` and no other field, in a format spec included, mentions the brief. A doubled brace is a literal and
        no place. An argument that cannot be taken apart is False. Never raise and never format the template.
        """
        ...

    def brief_digest_of(self, text: str) -> str | None:
        """The SHA-256 (64 lower-case hex) of the brief's UTF-8 bytes, or None when the brief cannot reach an engine.

        None when the text holds a NUL character or cannot be encoded as strict UTF-8. No newline is translated and
        nothing is trimmed: the digest is of exactly the bytes of the text handed to the engine. Never raise.
        """
        ...

    def real_repository(self, owner: str | None, repo: str | None) -> str | None:
        """The repository this start checks out, as "owner/name", or None when the two inputs name none.

        None when either is None or empty, holds "/" or a backslash, or is "." or "..". Otherwise the two joined by
        one "/", unchanged.
        """
        ...

    def checkout_is_the_runs_own(self, workdir: str | None, expected: str) -> bool:
        """True only when the path the preparation answered is exactly the checkout path computed for this run id.

        `expected` is `<host run root without a trailing slash>/<run id>/<repo>`. None, an empty text, another run's
        folder or any other path is False. No path is normalized.
        """
        ...

    def assignment_identity_digest(self, run: RunIdentity) -> str:
        """The one `assignment=` digest of a run: SHA-256, 64 lower-case hex, of its canonical JSON in UTF-8.

        Canonical JSON: the whole run identity with its facts as JSON (run.model_dump(mode="json")), every key kept,
        an absent part as null, keys sorted at every level, separators "," and ":" with no space, non-ASCII characters
        written as themselves. Values exactly as given: nothing is trimmed, sorted or de-duplicated, so reordered
        criteria give another digest. This one function is used for writing and for comparing.
        """
        ...

    def assigned_run_id(self, lane: str, identity_digest: str) -> str:
        """The one run id of an assigned start: `asn-<lane>-<identity_digest>`.

        The prefix "asn-" is reserved for assigned starts; the constant ASSIGNED_RUN_ID_PREFIX of the models holds it.
        """
        ...

    def run_id_is_reserved(self, run_id: str) -> bool:
        """True when a run id begins with the reserved prefix "asn-" in any capitalization.

        An unassigned start with such a run id is refused at both entry points before anything is read or written: a
        file system that ignores case must not let it reach an assigned start's files.
        """
        ...

    def cell_values_are_safe(self, values: tuple[str, ...]) -> bool:
        """True when no value holds "|", a carriage return, a line feed or any other line break of str.splitlines.

        `values` are the free values that go into cells of a ledger row (model, parent, escalation reason, actor, key
        and the like). An empty tuple is True.
        """
        ...

    def identity_cells_are_whole(
        self,
        row: str,
        lane: str,
        ticket: str,
        run_id: str,
        expected_digest: str | None,
        request_id: str,
    ) -> bool:
        """True when a serialized ledger row, taken apart as the reader takes it apart, carries exactly its identity.

        Take the row apart at every "|" and strip each cell. Each of the keys `req=`, `lane=`, `ticket=` and `run=`,
        and `assignment=` when `expected_digest` is not None, must stand in exactly one cell of the whole row, the free
        text cell included, with exactly the expected value. With `expected_digest` None no `assignment=` cell may
        stand in the row. A row that holds a line break is False. Used before every append of an assigned start, the
        CLAIM and the TERMINAL alike.
        """
        ...

    def claim_reading(
        self,
        ledger_text: str,
        lane: str,
        request_id: str,
        identity_digest: str,
    ) -> EnumClaimReading:
        """What the ledger holds under the request id of this start's CLAIM.

        The rows of the request id are the lines with a cell (split at "|", stripped) exactly `req=<request_id>`.
        No such line: ABSENT. ALREADY only when exactly one line has it, its second cell is CLAIM, it has exactly one
        `req=` cell, exactly one `lane=` cell equal to `lane=<lane>` and exactly one `assignment=` cell equal to
        `assignment=<identity_digest>`. Everything else is CONFLICT: two such lines, another kind of row, no
        assignment cell, two assignment cells (even both equal to ours), another digest, another lane. Nothing else of
        the row is compared.
        """
        ...

    def lane_closed_by_row(
        self,
        ledger_text: str,
        lane: str,
        run_id: str,
        claim_request_id: str,
        assigned: bool,
    ) -> bool:
        """True when a TERMINAL standing after this start's CLAIM closes this start.

        The CLAIM is the first line with a cell exactly `req=<claim_request_id>`; without it answer False. Only lines
        after it count, so a matching TERMINAL that stands before the CLAIM closes nothing. A candidate is a line whose
        second cell is TERMINAL and which has a cell exactly `lane=<lane>`. With `assigned` True a candidate counts
        only when it has exactly one `run=` cell and that cell is `run=<run_id>`; two `run=` cells credit nobody. With
        `assigned` False a candidate counts unless one of its `run=` cells carries a value beginning with the reserved
        prefix "asn-" in any capitalization; every other row, one without a run included, counts as today. This is
        also the only proof that a closing append which was not ACCEPTED is recorded.
        Calls: run_id_is_reserved
        """
        ...

    def lease_is_over(self, now: datetime, lease_end: datetime) -> bool:
        """True when `now` is at or after `lease_end`; equality is over. Both carry a time offset.

        Asked once more right after the ledger ACCEPTED the CLAIM: True there ends the start by a closing row only.
        """
        ...

    def start_facts(
        self,
        *,
        lane: str,
        owner: str | None,
        repo: str | None,
        sha: str | None,
        ticket: str | None,
        brief: str,
        attempt: int | None,
        engine_argv: tuple[str, ...],
    ) -> ModelRealStartFacts: ...

    def prelaunch_checkout_word(
        self,
        claim_proven: bool,
        claim_checkouts: tuple[str, ...],
        expected_checkout: str,
    ) -> str | None:
        """The checkout cell of a closing row for a start that failed before the launch.

        None is a conflict (nothing may be written), an empty text is no cell (the claim says ``none``).
        """
        ...

    def verified_claim(
        self,
        ledger_text: str,
        request: ModelRemoteLaneStartRequest,
        req_id: str,
        identity: str,
        rules: ProtocolRemoteLaneAssignment,
    ) -> dict[str, list[str]] | None:
        """The cells of this attempt's accepted CLAIM as the ledger holds it, or None when it proves none."""
        ...

    def closing_row_reading(
        self,
        ledger_text: str,
        claim_request_id: str,
        lane: str,
        run_id: str,
        claim_stamp: str,
        expected: dict[str, str],
        checkout_word: str,
    ) -> EnumCloseReading:
        """Whether the ledger shows exactly this claim's failed closing row, no closing row, or neither."""
        ...
