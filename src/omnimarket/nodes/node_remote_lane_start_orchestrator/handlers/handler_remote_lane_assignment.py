# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decisions of a start that belongs to an assignment (OMN-28588). Each function is one plain decision."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import string
from datetime import datetime
from typing import Any, Literal

from pydantic import ValidationError

from omnimarket.handlers.ledger_row_grammar import (
    DELEGATED_ZERO_REASON_RE,
    LANE_END_STATUSES,
)
from omnimarket.models.placer_assignment.model_placer_assignment import (
    AssignmentFacts,
    RunIdentity,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
    ASSIGNED_RUN_ID_PREFIX,
    EnumClaimReading,
    EnumCloseReading,
    EnumStartRefusalField,
    ModelBriefDeclaration,
    ModelRealStartFacts,
    ModelStartAssignment,
    ModelStartJudgement,
    ModelStartVerdict,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    ModelRemoteLaneStartRequest,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.protocols.protocol_remote_lane_assignment import (
    ProtocolRemoteLaneAssignment,
)


def judge_assignment(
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
    facts: AssignmentFacts | None = run.facts
    if facts is None:
        return EnumStartRefusalField.REPOSITORY
    repository: str | None = facts.repository
    if not repository or "\\" in repository:
        return EnumStartRefusalField.REPOSITORY
    parts: list[str] = repository.split("/")
    if len(parts) != 2:
        return EnumStartRefusalField.REPOSITORY
    owner: str = parts[0]
    name: str = parts[1]
    if not owner or not name or owner in (".", "..") or name in (".", ".."):
        return EnumStartRefusalField.REPOSITORY
    if real_repository(owner, name) != repository:
        return EnumStartRefusalField.REPOSITORY
    if not facts.commit:
        return EnumStartRefusalField.COMMIT
    if not facts.brief_digest:
        return EnumStartRefusalField.BRIEF_DIGEST
    if not facts.ticket:
        return EnumStartRefusalField.TICKET
    if not facts.arm:
        return EnumStartRefusalField.ARM
    criteria: tuple[str, ...] | None = facts.criteria
    if not criteria or all(not item for item in criteria):
        return EnumStartRefusalField.CRITERIA
    if not facts.host:
        return EnumStartRefusalField.HOST
    if run.attempt < 1:
        return EnumStartRefusalField.ATTEMPT
    if (
        lease_ends_at is None
        or lease_ends_at.tzinfo is None
        or lease_ends_at.utcoffset() is None
    ):
        return EnumStartRefusalField.LEASE_ENDS_AT
    if not real.repository or real.repository != facts.repository:
        return EnumStartRefusalField.REPOSITORY
    if not real.commit or real.commit != facts.commit:
        return EnumStartRefusalField.COMMIT
    if not real.brief_digest or real.brief_digest != facts.brief_digest:
        return EnumStartRefusalField.BRIEF_DIGEST
    if not real.ticket or real.ticket != facts.ticket:
        return EnumStartRefusalField.TICKET
    if not real.arm or real.arm != facts.arm:
        return EnumStartRefusalField.ARM
    real_criteria: tuple[str, ...] | None = real.criteria
    if not real_criteria or all(not item for item in real_criteria):
        return EnumStartRefusalField.CRITERIA
    if sorted(set(criteria)) != sorted(set(real_criteria)):
        return EnumStartRefusalField.CRITERIA
    if real.attempt is None or real.attempt != run.attempt:
        return EnumStartRefusalField.ATTEMPT
    if lease_is_over(now, lease_ends_at):
        return EnumStartRefusalField.LEASE_ENDS_AT
    if host is not None and host != facts.host:
        return EnumStartRefusalField.HOST
    if lease_is_over(now, lease_ends_at):
        return EnumStartRefusalField.LEASE_ENDS_AT
    return None


def single_assignment_text(
    values: tuple[str, ...],
) -> str | None:
    """The one JSON object text an assignment argument carries, or None for a refusal as `assignment`.

    `values` holds every value the argument was given with, in order. Answer None when it is given more than once
    (whatever the values), when the one value is an empty text, is not JSON, is JSON null or any JSON value that is
    not an object, or holds the same key twice in one object. Otherwise answer the value unchanged. An empty tuple
    means the argument was not given; this function is then not asked. Never raise.
    """
    if len(values) != 1:
        return None
    text = values[0]
    if not text:
        return None

    def _hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        parsed = json.loads(text, object_pairs_hook=_hook)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    return text


def assignment_shape_is_strict(
    text: str,
) -> bool:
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
    try:
        if type(text) is not str:
            return False
        import json
        from datetime import datetime

        try:
            data = json.loads(text)
        except Exception:
            return False
        if type(data) is not dict:
            return False
        if not set(data).issubset({"run", "lease_ends_at"}):
            return False
        if "run" not in data or type(data["run"]) is not dict:
            return False
        if "lease_ends_at" in data and data["lease_ends_at"] is not None:
            value = data["lease_ends_at"]
            if type(value) is not str:
                return False
            try:
                parsed = datetime.fromisoformat(value)
            except Exception:
                return False
            if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
                return False
        run = data["run"]
        if not set(run).issubset(
            {
                "line_key",
                "grant_id",
                "text_digest",
                "assignment_digest",
                "send_number",
                "attempt",
                "revision",
                "lease_number",
                "facts",
            }
        ):
            return False
        for key in ("line_key", "grant_id", "text_digest", "assignment_digest"):
            if key not in run or type(run[key]) is not str:
                return False
        for key in ("send_number", "revision", "lease_number"):
            if key not in run or type(run[key]) is not int:
                return False
        if (
            "attempt" in run
            and run["attempt"] is not None
            and type(run["attempt"]) is not int
        ):
            return False
        if "facts" in run and run["facts"] is not None:
            facts = run["facts"]
            if type(facts) is not dict:
                return False
            if not set(facts).issubset(
                {
                    "repository",
                    "commit",
                    "brief_digest",
                    "ticket",
                    "arm",
                    "host",
                    "criteria",
                }
            ):
                return False
            for key in (
                "repository",
                "commit",
                "brief_digest",
                "ticket",
                "arm",
                "host",
            ):
                if (
                    key in facts
                    and facts[key] is not None
                    and type(facts[key]) is not str
                ):
                    return False
            if "criteria" in facts and facts["criteria"] is not None:
                criteria = facts["criteria"]
                if type(criteria) is not list or any(
                    type(item) is not str for item in criteria
                ):
                    return False
        return True
    except Exception:
        return False


def first_missing_assignment_part(
    text: str,
) -> EnumStartRefusalField | None:
    """The first missing part of an assignment argument that passed assignment_shape_is_strict, or None.

    Order: repository, commit, brief_digest, ticket, arm, criteria, host, attempt, lease_ends_at. What "missing"
    means is what judge_assignment says for the assignment's own parts; here an absent key and null are missing
    too, attempt included. No real fact, no brief and no clock is looked at.
    """
    data = json.loads(text)
    run = data.get("run") or {}
    facts = run.get("facts")
    if facts is None:
        return EnumStartRefusalField.REPOSITORY
    repository = facts.get("repository")
    if not isinstance(repository, str) or repository == "" or "\\" in repository:
        return EnumStartRefusalField.REPOSITORY
    parts = repository.split("/")
    if len(parts) != 2 or real_repository(parts[0], parts[1]) is None:
        return EnumStartRefusalField.REPOSITORY
    for key, field in (
        ("commit", EnumStartRefusalField.COMMIT),
        ("brief_digest", EnumStartRefusalField.BRIEF_DIGEST),
        ("ticket", EnumStartRefusalField.TICKET),
        ("arm", EnumStartRefusalField.ARM),
    ):
        value = facts.get(key)
        if value is None or (isinstance(value, str) and value == ""):
            return field
    criteria = facts.get("criteria")
    if (
        criteria is None
        or len(criteria) == 0
        or all(isinstance(item, str) and item == "" for item in criteria)
    ):
        return EnumStartRefusalField.CRITERIA
    host = facts.get("host")
    if host is None or (isinstance(host, str) and host == ""):
        return EnumStartRefusalField.HOST
    attempt = run.get("attempt")
    if attempt is None or attempt < 1:
        return EnumStartRefusalField.ATTEMPT
    lease_ends_at = data.get("lease_ends_at")
    if lease_ends_at is None:
        return EnumStartRefusalField.LEASE_ENDS_AT
    try:
        parsed = datetime.fromisoformat(lease_ends_at)
    except ValueError:
        return EnumStartRefusalField.LEASE_ENDS_AT
    if parsed.tzinfo is None:
        return EnumStartRefusalField.LEASE_ENDS_AT
    return None


def declared_in_brief(
    text: str,
    lane: str,
) -> ModelBriefDeclaration:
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
    try:
        if not isinstance(text, str) or not isinstance(lane, str):
            return ModelBriefDeclaration(arm=None, criteria=None)
        lines = text.splitlines()
        claim_marker = f"| CLAIM | lane={lane} |"
        arm_values: set[str] = set()
        arm_pattern = re.compile(r'(?:^|\|)[ \t]*arm=([^\s|"]+)')
        for line in lines:
            index = line.find(claim_marker)
            if index == -1:
                continue
            rest = line[index + len(claim_marker) :]
            for arm_match in arm_pattern.finditer(rest):
                arm_values.add(arm_match.group(1))
        arm = next(iter(arm_values)) if len(arm_values) == 1 else None
        criteria_pattern = re.compile(
            r"^[ \t]*[-*]?[ \t]*proves:[ \t]*((?:[Aa][Cc]\d+)(?:[ \t,]+(?:[Aa][Cc]\d+))*)\s*$",
            re.IGNORECASE,
        )
        criteria: list[str] = []
        seen: set[str] = set()
        in_fence = False
        fence_char = ""
        for line in lines:
            stripped = line.lstrip(" \t")
            if stripped.startswith("```") or stripped.startswith("~~~"):
                char = stripped[0]
                if not in_fence:
                    in_fence = True
                    fence_char = char
                elif char == fence_char:
                    in_fence = False
                    fence_char = ""
                continue
            if in_fence:
                continue
            if stripped.startswith(">"):
                continue
            match = criteria_pattern.match(line)
            if not match:
                continue
            for label in re.findall(r"[Aa][Cc]\d+", match.group(1)):
                if label.startswith("AC") and label not in seen:
                    seen.add(label)
                    criteria.append(label)
        return ModelBriefDeclaration(
            arm=arm, criteria=tuple(criteria) if criteria else None
        )
    except Exception:
        return ModelBriefDeclaration(arm=None, criteria=None)


def brief_has_one_place(
    engine_argv: tuple[str, ...],
) -> bool:
    """True when the raw engine argument template holds exactly one place for the brief, whole and alone.

    Take every argument apart as str.format does (string.Formatter().parse), before anything is filled. True only
    when exactly one field in the whole template has the name `brief`, that argument is exactly the text `{brief}`
    (no conversion, no format spec, no text before or after), and no other field name begins with `brief.` or
    `brief[` and no other field, in a format spec included, mentions the brief. A doubled brace is a literal and
    no place. An argument that cannot be taken apart is False. Never raise and never format the template.
    """
    formatter = string.Formatter()
    count = 0
    try:
        for arg in engine_argv:
            for _literal_text, field_name, format_spec, conversion in formatter.parse(
                arg
            ):
                if field_name is None:
                    continue
                if field_name == "brief":
                    count += 1
                    if (
                        count > 1
                        or conversion is not None
                        or format_spec not in ("", None)
                        or arg != "{brief}"
                    ):
                        return False
                elif field_name.startswith("brief.") or field_name.startswith("brief["):
                    return False
                if format_spec:
                    stack = [format_spec]
                    while stack:
                        spec = stack.pop()
                        for _lit, nested_name, nested_spec, _conv in formatter.parse(
                            spec
                        ):
                            if nested_name is None:
                                continue
                            if (
                                nested_name == "brief"
                                or nested_name.startswith("brief.")
                                or nested_name.startswith("brief[")
                            ):
                                return False
                            if nested_spec:
                                stack.append(nested_spec)
    except Exception:
        return False
    return count == 1


def brief_digest_of(
    text: str,
) -> str | None:
    """The SHA-256 (64 lower-case hex) of the brief's UTF-8 bytes, or None when the brief cannot reach an engine.

    None when the text holds a NUL character or cannot be encoded as strict UTF-8. No newline is translated and
    nothing is trimmed: the digest is of exactly the bytes of the text handed to the engine. Never raise.
    """
    try:
        if "\x00" in text:
            return None
        data = text.encode("utf-8", errors="strict")
        return hashlib.sha256(data).hexdigest()
    except Exception:
        return None


def real_repository(
    owner: str | None,
    repo: str | None,
) -> str | None:
    """The repository this start checks out, as "owner/name", or None when the two inputs name none.

    None when either is None or empty, holds "/" or a backslash, or is "." or "..". Otherwise the two joined by
    one "/", unchanged.
    """
    if not owner or not repo:
        return None
    if owner in (".", "..") or repo in (".", ".."):
        return None
    if "/" in owner or "\\" in owner or "/" in repo or "\\" in repo:
        return None
    return f"{owner}/{repo}"


def checkout_is_the_runs_own(
    workdir: str | None,
    expected: str,
) -> bool:
    """True only when the path the preparation answered is exactly the checkout path computed for this run id.

    `expected` is `<host run root without a trailing slash>/<run id>/<repo>`. None, an empty text, another run's
    folder or any other path is False. No path is normalized.
    """
    return workdir is not None and workdir != "" and workdir == expected


def assignment_identity_digest(
    run: RunIdentity,
) -> str:
    """The one `assignment=` digest of a run: SHA-256, 64 lower-case hex, of its canonical JSON in UTF-8.

    Canonical JSON: the whole run identity with its facts as JSON (run.model_dump(mode="json")), every key kept,
    an absent part as null, keys sorted at every level, separators "," and ":" with no space, non-ASCII characters
    written as themselves. Values exactly as given: nothing is trimmed, sorted or de-duplicated, so reordered
    criteria give another digest. This one function is used for writing and for comparing.
    """
    canonical = json.dumps(
        run.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assigned_run_id(
    lane: str,
    identity_digest: str,
) -> str:
    """The one run id of an assigned start: `asn-<lane>-<identity_digest>`.

    The prefix "asn-" is reserved for assigned starts; the constant ASSIGNED_RUN_ID_PREFIX of the models holds it.
    """
    return f"{ASSIGNED_RUN_ID_PREFIX}{lane}-{identity_digest}"


def run_id_is_reserved(
    run_id: str,
) -> bool:
    """True when a run id begins with the reserved prefix "asn-" in any capitalization.

    An unassigned start with such a run id is refused at both entry points before anything is read or written: a
    file system that ignores case must not let it reach an assigned start's files.
    """
    return run_id.casefold().startswith(ASSIGNED_RUN_ID_PREFIX.casefold())


def cell_values_are_safe(
    values: tuple[str, ...],
) -> bool:
    """True when no value holds "|", a carriage return, a line feed or any other line break of str.splitlines.

    `values` are the free values that go into cells of a ledger row (model, parent, escalation reason, actor, key
    and the like). An empty tuple is True.
    """
    unsafe = set("| \r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029".replace(" ", ""))
    return all(not unsafe.intersection(value) for value in values)


def identity_cells_are_whole(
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
    if len(row.splitlines()) != 1:
        return False
    raw_cells = row.split("|")
    if not cell_values_are_safe(tuple(raw_cells)):
        return False
    cells = [cell.strip() for cell in raw_cells]
    expected = {
        "req": request_id,
        "lane": lane,
        "ticket": ticket,
        "run": run_id,
    }
    if expected_digest is not None:
        expected["assignment"] = expected_digest
    for key, value in expected.items():
        if sum(1 for cell in cells if cell.startswith(f"{key}=")) != 1:
            return False
        if sum(1 for cell in cells if cell == f"{key}={value}") != 1:
            return False
    if expected_digest is None and any(
        cell.startswith("assignment=") for cell in cells
    ):
        return False
    return True


def claim_reading(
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
    target_req = f"req={request_id}"
    target_lane = f"lane={lane}"
    target_assignment = f"assignment={identity_digest}"
    rows = []
    for line in ledger_text.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if target_req in cells:
            rows.append(cells)
    if not rows:
        return EnumClaimReading.ABSENT
    if len(rows) != 1:
        return EnumClaimReading.CONFLICT
    cells = rows[0]
    if len(cells) < 2 or cells[1] != "CLAIM":
        return EnumClaimReading.CONFLICT
    req_cells = [cell for cell in cells if cell.startswith("req=")]
    lane_cells = [cell for cell in cells if cell.startswith("lane=")]
    assignment_cells = [cell for cell in cells if cell.startswith("assignment=")]
    if len(req_cells) != 1 or req_cells[0] != target_req:
        return EnumClaimReading.CONFLICT
    if len(lane_cells) != 1 or lane_cells[0] != target_lane:
        return EnumClaimReading.CONFLICT
    if len(assignment_cells) != 1 or assignment_cells[0] != target_assignment:
        return EnumClaimReading.CONFLICT
    return EnumClaimReading.ALREADY


def lane_closed_by_row(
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
    lines = ledger_text.splitlines()
    claim_index = -1
    for index, line in enumerate(lines):
        cells = [cell.strip() for cell in line.split("|")]
        if f"req={claim_request_id}" in cells:
            claim_index = index
            break
    if claim_index < 0:
        return False
    lane_cell = f"lane={lane}"
    run_cell = f"run={run_id}"
    for line in lines[claim_index + 1 :]:
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 2 or cells[1] != "TERMINAL":
            continue
        if lane_cell not in cells:
            continue
        run_cells = [cell for cell in cells if cell.startswith("run=")]
        if assigned:
            if sum(1 for cell in cells if cell.startswith("lane=")) != 1:
                continue
            if len(run_cells) != 1 or run_cells[0] != run_cell:
                continue
            return True
        if any(cell[4:].lower().startswith("asn-") for cell in run_cells):
            continue
        return True
    return False


def lease_is_over(
    now: datetime,
    lease_end: datetime,
) -> bool:
    """True when `now` is at or after `lease_end`; equality is over. Both carry a time offset.

    Asked once more right after the ledger ACCEPTED the CLAIM: True there ends the start by a closing row only.
    """
    return now >= lease_end


def start_facts(
    *,
    lane: str,
    owner: str | None,
    repo: str | None,
    sha: str | None,
    ticket: str | None,
    brief: str,
    attempt: int | None,
    engine_argv: tuple[str, ...],
) -> ModelRealStartFacts:
    """Read the checkout and engine inputs independently of the assignment."""
    declaration = declared_in_brief(brief, lane)
    return ModelRealStartFacts(
        repository=real_repository(owner, repo),
        commit=sha,
        brief_digest=brief_digest_of(brief)
        if brief and brief_has_one_place(engine_argv)
        else None,
        ticket=ticket,
        arm=declaration.arm,
        criteria=declaration.criteria,
        attempt=attempt,
    )


def prepare_options(args: argparse.Namespace) -> bool:
    """Leave a missing or malformed attempt for the ordered real-facts comparison."""
    try:
        args.attempt = int(args.attempt)
    except (TypeError, ValueError):
        args.attempt = None
    return all(
        (
            args.overlay,
            args.pool_snapshot,
            args.ledger,
            args.lane,
            args.model,
            args.run_id,
        )
    )


def parse_assignment(
    args: argparse.Namespace,
) -> ModelStartAssignment | EnumStartRefusalField:
    """Check the raw assignment before reading any files or coercing any numbers."""
    raw = single_assignment_text(tuple(args.assignment or ()))
    if raw is None or not assignment_shape_is_strict(raw):
        return EnumStartRefusalField.ASSIGNMENT
    missing = first_missing_assignment_part(raw)
    if missing is not None:
        return missing
    try:
        return ModelStartAssignment.model_validate_json(raw)
    except ValidationError:
        return EnumStartRefusalField.ASSIGNMENT


def raw_engine_template(overlay: object) -> tuple[str, ...]:
    """Read the unformatted setting so malformed placeholders cannot reach formatting."""
    section = overlay.get("remote_lane_start") if isinstance(overlay, dict) else None
    raw_template = section.get("engine_argv") if isinstance(section, dict) else None
    if isinstance(raw_template, list) and all(isinstance(v, str) for v in raw_template):
        return tuple(raw_template)
    return ()


def invalid_input_field(
    args: argparse.Namespace,
    assignment: ModelStartAssignment,
    brief: str,
    template: tuple[str, ...],
    invalid: set[str],
    now: datetime,
) -> EnumStartRefusalField:
    """Run the same ordered decision when a raw input cannot form a typed request."""
    real = start_facts(
        lane=args.lane or "",
        owner=args.owner,
        repo=args.repo,
        sha=None if "sha" in invalid else args.sha,
        ticket=None if "ticket" in invalid else args.ticket,
        brief=brief,
        attempt=None if "attempt" in invalid else args.attempt,
        engine_argv=template,
    )
    field = judge_assignment(assignment.run, real, None, now, assignment.lease_ends_at)
    return field or EnumStartRefusalField.ASSIGNMENT


def delegation_cell(decided: Any, status: str, engine_rc: int | None) -> str:
    """The TERMINAL's delegation cell, as the script's ``delegation_cells`` writes it.

    A declared count above zero stands with its backing cells; a zero stands with its declared reason,
    unless the engine failed (then, as the script does, the reason is the lane's status). A lane that
    declared nothing reached no delegate call the runner can see: ``not-attempted:<status>``.
    """
    declared = decided.delegation
    reason = ""
    if decided.problem is None and "delegated" in declared:
        count = int(declared["delegated"])
        if count > 0:
            backing = "".join(
                f" {key}={declared[key]}"
                for key in ("runs", "codex", "jev")
                if declared.get(key, "") not in {"", "none"}
            )
            return f"delegated={count}{backing}"
        reason = declared.get("reason", "")
        if engine_rc and not reason.startswith("route-unavailable:"):
            reason = ""
    why = "" if status in ("", "done") else status
    named = why or (f"engine-{engine_rc}" if engine_rc else "no-delegation-line")
    if not DELEGATED_ZERO_REASON_RE.fullmatch(reason):
        # The closed list takes a lane end status only; a runner status outside it is `unknown`.
        reason = f"not-attempted:{named if named in LANE_END_STATUSES else 'unknown'}"
    return f"delegated=0 delegation_reason={reason}"


def checked_claim(
    ledger: str,
    request: ModelRemoteLaneStartRequest,
    req_id: str,
    identity: str,
    rules: ProtocolRemoteLaneAssignment,
) -> EnumClaimReading:
    """A matching digest alone does not excuse an ambiguous ticket or run."""
    reading = rules.claim_reading(ledger, request.lane, req_id, identity)
    if reading is EnumClaimReading.ALREADY:
        row = next(
            line
            for line in ledger.splitlines()
            if f"req={req_id}" in (cell.strip() for cell in line.split("|"))
        )
        if not rules.identity_cells_are_whole(
            row,
            request.lane,
            request.ticket,
            request.run_id,
            identity,
            req_id,
        ):
            return EnumClaimReading.CONFLICT
    return reading


def prelaunch_checkout_word(
    claim_proven: bool,
    claim_checkouts: tuple[str, ...],
    expected_checkout: str,
) -> str | None:
    """Say which checkout word the closing row of a start that failed before the launch carries.

    claim_proven: True when the ledger holds exactly this attempt's accepted CLAIM.
    claim_checkouts: the value of every worktree= cell of that CLAIM row, in order, without the "worktree=".
    expected_checkout: the checkout this start wrote into its CLAIM: an absolute path, or "none".

    The answer has three kinds. None means conflict: nothing may be written. An empty string means the row
    carries no checkout word. Otherwise the answer is the whole cell to add.

    Rules, in this order:
    1. claim_proven is False: conflict.
    2. claim_checkouts does not hold exactly one value (none at all, or two or more, even equal ones): conflict.
    3. That value is not exactly equal to expected_checkout: conflict.
    4. The value is exactly "none": no checkout word.
    5. Otherwise: "worktree=kept:<value>:pre-launch-no-cleanup", <value> being the claim's value unchanged.
    """
    if not claim_proven:
        return None
    if len(claim_checkouts) != 1:
        return None
    value = claim_checkouts[0]
    if value != expected_checkout:
        return None
    if value == "none":
        return ""
    return f"worktree=kept:{value}:pre-launch-no-cleanup"


def verified_claim(
    ledger_text: str,
    request: ModelRemoteLaneStartRequest,
    req_id: str,
    identity: str,
    rules: ProtocolRemoteLaneAssignment,
) -> dict[str, list[str]] | None:
    """The cells of this attempt's accepted CLAIM, as the ledger holds it, or None when the ledger proves none.

    The row under the request id is this assignment's CLAIM (``checked_claim``) and the only CLAIM of its lane with its
    stamp, so a closing row naming that stamp names this claim alone. The first cell is under the key ``stamp``.
    """
    if (
        checked_claim(ledger_text, request, req_id, identity, rules)
        is not EnumClaimReading.ALREADY
    ):
        return None
    rows = [
        [cell.strip() for cell in line.split("|")] for line in ledger_text.splitlines()
    ]
    claim = next(cells for cells in rows if f"req={req_id}" in cells)
    lane_cell = f"lane={request.lane}"
    same = [
        cells
        for cells in rows
        if cells[0] == claim[0] and cells[1:2] == ["CLAIM"] and lane_cell in cells
    ]
    if len(same) != 1:
        return None
    by_key: dict[str, list[str]] = {"stamp": [claim[0]]}
    for cell in claim[2:]:
        key, separator, value = cell.partition("=")
        if separator:
            by_key.setdefault(key, []).append(value)
    return by_key


def closing_row_reading(
    ledger_text: str,
    claim_request_id: str,
    lane: str,
    run_id: str,
    claim_stamp: str,
    expected: dict[str, str],
    checkout_word: str,
) -> EnumCloseReading:
    """What the ledger shows of the closing row of a claim that failed before the launch.

    ``expected`` holds the value of each cell that must stand exactly once, the close id under ``req``. A row may be
    this claim's close when it holds that close id anywhere, or is a TERMINAL of the lane naming the run or the claim
    stamp. No such row: not settled. Exactly one, a TERMINAL after the CLAIM with every expected cell once and the
    checkout word (none when the word is empty): settled. Anything else: not decidable.
    """
    rows = [
        [cell.strip() for cell in line.split("|")] for line in ledger_text.splitlines()
    ]
    named = {f"run={run_id}", f"closes-CLAIM={claim_stamp}"}
    candidates = [
        (index, cells)
        for index, cells in enumerate(rows)
        if f"req={expected['req']}" in cells
        or (
            cells[1:2] == ["TERMINAL"]
            and f"lane={lane}" in cells
            and named.intersection(cells)
        )
    ]
    if not candidates:
        return EnumCloseReading.NOT_SETTLED
    claim_index = next(
        (i for i, cells in enumerate(rows) if f"req={claim_request_id}" in cells),
        None,
    )
    if claim_index is None or len(candidates) != 1:
        return EnumCloseReading.NOT_DECIDABLE
    ((index, cells),) = candidates
    words = [cell for cell in cells if cell.startswith("worktree=")]
    matches = (
        index > claim_index
        and cells[1:2] == ["TERMINAL"]
        and all(
            [c for c in cells if c.startswith(f"{key}=")] == [f"{key}={value}"]
            for key, value in expected.items()
        )
        and words == ([checkout_word] if checkout_word else [])
    )
    return EnumCloseReading.SETTLED if matches else EnumCloseReading.NOT_DECIDABLE


class HandlerRemoteLaneAssignment:
    """Answer whether one start fits its assignment."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    @staticmethod
    def handle(request: ModelStartJudgement) -> ModelStartVerdict:
        return ModelStartVerdict(
            refused_field=judge_assignment(
                request.run,
                request.real,
                request.host,
                request.now,
                request.lease_ends_at,
            )
        )
