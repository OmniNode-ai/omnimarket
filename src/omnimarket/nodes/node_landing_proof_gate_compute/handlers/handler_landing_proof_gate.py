# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-proof gate of landing: one pure decision over three injected readers.

A pull request merges only when the lab proof it carries is for the change that merges, and never under an open
do-not-land. The answer is PROVEN or DRAFT; a DRAFT names every reason. It fails closed: a proof, a patch id or a
ledger that cannot be read answers DRAFT with the reason "proof unreadable".

* The text is read together with its author (``read_lab_proof``): the newest eligible Lab line that names the head
  decides, and the head passes only when that line records a pass. Any other words on it, or none, give no pass. A head
  whose deciding line records no pass is a final DRAFT. Only when no eligible line names the head may an eligible
  passing line for another commit count, if that commit has the head's patch id (``base...sha``), so only a base
  merge may differ. Unread input is DRAFT before any exemption.
* A change to a grader, check, gate or judge also names a known good answer that passed and a known bad one that failed.
* An open HOLD row or do-not-land message naming the pull request answers DRAFT whatever is green.
* A documentation-only or test-duration-only change needs no Lab line.
"""

from __future__ import annotations

import re

from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.models.lab_line_proof import (
    EnumLabProofAnswer,
    ModelLabProofRequest,
    ModelLabProofResult,
)
from omnimarket.models.model_lab_line_rule import (
    ModelLabLineRule,
    load_lab_line_rule,
)
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_proof_gate import (
    EnumProofAnswer,
    EnumProofCode,
    ModelProofGatePolicy,
    ModelProofGateRequest,
    ModelProofGateResult,
    ModelProofReason,
)
from omnimarket.nodes.node_landing_proof_gate_compute.protocols.protocol_proof_gate import (
    ProtocolLedgerReader,
    ProtocolPatchIdReader,
    ProtocolProofReader,
)

UNREAD = "proof unreadable"
_FULL_HEAD = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
_NAME = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)


class _HeadLabLineRule(ModelLabLineRule):
    """The shared rule with the check on the head's own words; it can only take a pass away (OMN-28654)."""

    def refusing_clause(self, line: str) -> str | None:
        shared = super().refusing_clause(line)
        if shared is not None:
            return shared
        # The red of the base with the head's tests laid over it is the base's, although the words name the head.
        said = re.sub(self.lab_overlaid_base, r"\1", re.sub(self.lab_command, "", line))
        given = re.findall(self.lab_given_name, said)
        names = (
            frozenset(name.lower() for side, name in given if side.lower() == "head"),
            frozenset(name.lower() for side, name in given if side.lower() == "base"),
        )
        claim = re.sub(rf"{self.lab_start}\s*:?", "", said, count=1)
        # The cell that opens the line is a clause of its own: it marks nothing behind it, and it states no result.
        claim = re.sub(self.lab_head_cell, "", claim)
        clauses = re.split(self.lab_clause_split, claim)
        # A denied pass and a nonzero result code are read by the same clause rule, as a second reading that adds
        # failures: one pattern with them could let a part inherit a base mark it did not have before.
        denied = self.model_copy(
            update={
                "lab_head_failed": f"{self.lab_denied_pass}|{self.lab_head_code}",
                "lab_result_words": f"{self.lab_result_words}|{self.lab_denied_pass}|{self.lab_head_code}",
            }
        )
        for rule, broken in (
            (self, (self.lab_failed,)),
            (denied, (self.lab_failed, denied.lab_head_failed)),
        ):
            good_ok = any(
                re.search(self.lab_known_good, clause)
                and not any(re.search(pattern, clause) for pattern in broken)
                for clause in re.split(self.lab_clause_split, said)
            )
            for clause in clauses:
                if unexcused_failure(clause, names, rule, good_ok):
                    return clause
        return None


def load_head_lab_line_rule() -> ModelLabLineRule:
    """The rule every reader of a Lab line is handed."""
    return _HeadLabLineRule(**load_lab_line_rule().model_dump())


def read_lab_proof(request: ModelLabProofRequest) -> ModelLabProofResult:
    if (
        _FULL_HEAD.fullmatch(request.head) is None
        or request.is_cross_repository is None
        or not login_key(request.author)
    ):
        return ModelLabProofResult(answer=EnumLabProofAnswer.UNREAD)

    author_key = login_key(request.author)
    allowed_keys = {login_key(login) for login in request.allowed_logins}
    allowed_keys.discard("")

    # (text, is_body, comment index in request.comments or None)
    eligible: list[tuple[str, bool, int | None]] = []
    if request.is_cross_repository is False:
        eligible.append((request.body, True, None))
        for index, comment in enumerate(request.comments):
            key = login_key(comment.author)
            if key and (key == author_key or key in allowed_keys):
                eligible.append((comment.body, False, index))

    rule = load_head_lab_line_rule()
    head_lower = request.head.lower()
    decided_passed = False
    decided_in_body = False
    decided_by_comment: int | None = None
    refusing_clause = ""
    names_head = False
    has_other_named = False
    other_passing: set[str] = set()

    for text, is_body, comment_index in eligible:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if re.match(rule.lab_start, line) is None:
                continue
            names = _NAME.findall(line)
            if not names:
                continue
            record = rule.records(lines, i)
            if any(head_lower.startswith(name.lower()) for name in names):
                names_head = True
                refused = rule.refusing_clause(record)
                decided_passed = refused is None
                refusing_clause = " ".join(
                    re.sub(
                        rf"{rule.lab_start}\s*:?", "", refused or "", count=1
                    ).split()
                )
                decided_in_body = is_body
                decided_by_comment = None if is_body else comment_index
            else:
                has_other_named = True
                if rule.passes(record):
                    other_passing.update(names)

    if names_head:
        answer = (
            EnumLabProofAnswer.NAMES_HEAD_AND_PASSED
            if decided_passed
            else EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED
        )
    elif has_other_named:
        answer = EnumLabProofAnswer.NAMES_OTHER_HEAD
    else:
        answer = EnumLabProofAnswer.NONE

    return ModelLabProofResult(
        answer=answer,
        decided_in_body=decided_in_body,
        decided_by_comment=decided_by_comment,
        refusing_clause=refusing_clause,
        eligible_texts=tuple(text for text, _, _ in eligible),
        other_passing_names=tuple(sorted(other_passing)),
    )


def _stands_for(token: str, name: str) -> bool:
    if token == name:
        return True
    shorter, longer = (token, name) if len(token) <= len(name) else (name, token)
    return len(shorter) >= 7 and longer.startswith(shorter)


def unexcused_failure(
    clause: str,
    names: tuple[frozenset[str], frozenset[str]],
    rule: ModelLabLineRule,
    good_ok: bool,
) -> bool:
    head_names, base_names = names
    parts = [part.strip() for part in re.split(rule.lab_part_split, clause)]
    parts = [part for part in parts if part]
    own_marks: list[set[str]] = []
    bare: list[bool] = []
    for part in parts:
        marks: set[str] = set()
        remaining = part
        if re.search(rule.lab_before_change, part):
            marks.add("BASE")
            remaining = re.sub(rule.lab_before_change, " ", part)
        if re.search(rule.lab_head_mark, remaining):
            marks.add("HEAD")
        if re.search(rule.lab_base_mark, remaining):
            marks.add("BASE")
        for token in re.findall(r"[\w./-]+", part.lower()):
            token = token.rstrip(".-/")
            if not token:
                continue
            if any(_stands_for(token, name) for name in head_names):
                marks.add("HEAD")
            # A base name excuses a failure, so a word too long to name a commit stands only for itself.
            if any(
                token == name
                or (max(len(token), len(name)) <= 40 and _stands_for(token, name))
                for name in base_names
            ):
                marks.add("BASE")
        if re.search(rule.lab_known_bad, part):
            marks.add("KNOWN_BAD")
        if re.search(rule.lab_known_good, part):
            marks.add("KNOWN_GOOD")
        own_marks.append(marks)
        rest = re.sub(rule.lab_result_words, "", part)
        rest = re.sub(rule.lab_filler_words, "", rest)
        bare.append(re.search(r"[^\W\d_]", rest) is None)
    effective: list[set[str]] = []
    for index in range(len(parts)):
        marks = set(own_marks[index])
        if bare[index] and not marks:
            if index > 0 and effective[index - 1]:
                marks = set(effective[index - 1])
            elif not any(effective[:index]):
                for later in range(index + 1, len(parts)):
                    if own_marks[later]:
                        if (
                            re.search(rule.lab_trailing_base, parts[later])
                            and "HEAD" not in own_marks[later]
                        ):
                            marks = {"BASE"}
                        break
        effective.append(marks)
    # A bare "before" speaks of the base only when another part of the clause answers it with "after". It speaks
    # for the counts of its own part, so no other part takes the mark from it.
    paired = [bool(re.search(rule.lab_after_side, part)) for part in parts]
    before = [
        bool(re.search(rule.lab_before_side, part))
        and any(answered for other, answered in enumerate(paired) if other != index)
        for index, part in enumerate(parts)
    ]
    for part, marks, said_before in zip(parts, effective, before, strict=True):
        if not re.search(rule.lab_head_failed, part):
            continue
        if ("BASE" in marks or said_before) and "HEAD" not in marks:
            continue
        if (
            "KNOWN_BAD" in marks
            and "HEAD" not in marks
            and "KNOWN_GOOD" not in marks
            and good_ok
        ):
            continue
        return True
    return False


class HandlerLandingProofGate:
    def __init__(
        self,
        policy: ModelProofGatePolicy,
        proof: ProtocolProofReader,
        ledger: ProtocolLedgerReader,
        patch_ids: ProtocolPatchIdReader,
    ) -> None:
        self._policy = policy
        self._proof = proof
        self._ledger = ledger
        self._patch_ids = patch_ids

    def handle(self, request: ModelProofGateRequest) -> ModelProofGateResult:
        reasons: list[ModelProofReason] = []
        if request.check_ledger:
            notices = self._ledger.open_notices(request.repo, request.number)
            if notices is None:
                reasons.append(
                    ModelProofReason(
                        code=EnumProofCode.PROOF_UNREADABLE,
                        item="ledger",
                        detail=UNREAD,
                    )
                )
            else:
                reasons += [
                    ModelProofReason(
                        code=EnumProofCode.DO_NOT_LAND,
                        item=n.row_id,
                        detail=f"{n.rtype} {n.ts} names the pull request and no RELEASE lifted it",
                    )
                    for n in notices
                ]
        text = self._proof.read(
            request.repo, request.number, request.base, request.head
        )
        if text is None or not text.files:
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.PROOF_UNREADABLE,
                    item="pull request text and changed files",
                    detail=UNREAD,
                )
            )
            return self._result(request, reasons)
        read = read_lab_proof(
            ModelLabProofRequest(
                head=request.head,
                author=text.author,
                is_cross_repository=text.is_cross_repository,
                body=text.body,
                comments=text.comments,
            )
        )
        if read.answer is EnumLabProofAnswer.UNREAD:
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.PROOF_UNREADABLE,
                    item="head, pull request author and fork state",
                    detail=UNREAD,
                )
            )
            return self._result(request, reasons)
        exempt = self._exempt(text.files)
        if exempt:
            return self._result(request, reasons, exempt=exempt)
        proof = self._lab_proof(request, read, reasons)
        self._known_answers(text.files, read.eligible_texts, reasons)
        return self._result(request, reasons, proof=proof)

    @staticmethod
    def _result(
        request: ModelProofGateRequest,
        reasons: list[ModelProofReason],
        exempt: str = "",
        proof: str = "",
    ) -> ModelProofGateResult:
        return ModelProofGateResult(
            answer=EnumProofAnswer.DRAFT if reasons else EnumProofAnswer.PROVEN,
            reasons=tuple(reasons),
            exempt=exempt,
            proof=proof,
            ledger_checked=request.check_ledger,
        )

    def _is_test(self, path: str) -> bool:
        return any(m in path for m in self._policy.test_path_markers)

    def _exempt(self, files: tuple[str, ...]) -> str:
        """Why every changed file needs no Lab line, or "". A ``.py`` file is never exempt."""
        p = self._policy
        kinds: set[str] = set()
        for f in files:
            if f.endswith(".py"):
                return ""
            if any(m in f for m in p.duration_path_markers):
                kinds.add("test_durations")
            elif any(m in f for m in p.doc_path_markers) or f.endswith(
                p.doc_extensions
            ):
                kinds.add("docs")
            else:
                return ""
        return "+".join(sorted(kinds))

    def _lab_proof(
        self,
        request: ModelProofGateRequest,
        read: ModelLabProofResult,
        reasons: list[ModelProofReason],
    ) -> str:
        if read.answer is EnumLabProofAnswer.NAMES_HEAD_AND_PASSED:
            return "head"
        shas = read.other_passing_names
        if read.answer is EnumLabProofAnswer.NAMES_HEAD_NOT_PASSED or (
            read.answer is EnumLabProofAnswer.NAMES_OTHER_HEAD and not shas
        ):
            detail = "the deciding Lab line records no pass, or a refused, failed or unfinished run"
            if read.refusing_clause:
                detail += (
                    f'; the clause that decided: "{read.refusing_clause}". If it reports a refusal the change '
                    "wants, name it as refused on purpose: call it the known-bad control in that clause, "
                    "beside a known-good clause that records no failure"
                )
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.LAB_RUN_FAILED,
                    item="a Lab line recording a run that passed",
                    detail=detail,
                )
            )
            return ""
        if read.answer is EnumLabProofAnswer.NONE:
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.LAB_LINE_MISSING,
                    item="a Lab line naming a commit",
                )
            )
            return ""
        want = self._patch_ids.patch_id(request.repo, request.base, request.head)
        if want is None:
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.PROOF_UNREADABLE,
                    item=f"patch id of {request.base}...{request.head[:9]}",
                    detail=UNREAD,
                )
            )
            return ""
        if any(
            self._patch_ids.patch_id(request.repo, request.base, x) == want
            for x in shas
        ):
            return "patch_id"
        reasons.append(
            ModelProofReason(
                code=EnumProofCode.LAB_PROOF_OTHER_CHANGE,
                item=f"a Lab commit that is the head {request.head[:9]} or has its patch id",
                detail=f"Lab names {', '.join(x[:9] for x in shas)}",
            )
        )
        return ""

    def _known_answers(
        self,
        files: tuple[str, ...],
        texts: tuple[str, ...],
        reasons: list[ModelProofReason],
    ) -> None:
        touched = [
            f
            for f in files
            if not self._is_test(f)
            and any(w in f.lower() for w in self._policy.gated_words)
        ]
        if not touched:
            return
        lines = "\n".join(texts).splitlines()
        if not any(re.search(self._policy.known_good, ln) for ln in lines):
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.KNOWN_GOOD_MISSING,
                    item="a known good answer that passed",
                    detail=f"touches {touched[0]}",
                )
            )
        if not any(re.search(self._policy.known_bad, ln) for ln in lines):
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.KNOWN_BAD_MISSING,
                    item="a known bad answer that failed",
                    detail=f"touches {touched[0]}",
                )
            )
