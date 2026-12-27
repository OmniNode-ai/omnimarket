# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-proof gate of landing: one pure decision over three injected readers.

A pull request merges only when the lab proof it carries is for the change that merges, and never under an open
do-not-land. The answer is PROVEN or DRAFT; a DRAFT names every reason. It fails closed: a proof, a patch id or a
ledger that cannot be read answers DRAFT with the reason "proof unreadable".

* The text is read together with its author (``read_lab_proof``): the newest eligible Lab line with a result on the
  head decides, a pass or any trace of a failure; a line naming the head with neither cancels nothing. A head that
  eligible lines name without a pass is a final DRAFT. Only when no eligible line names the head may an eligible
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


def _verdict_on_head(rule: ModelLabLineRule, record: str) -> bool | None:
    if rule.passes(record):
        return True
    said = re.sub(rule.lab_command, "", record)
    said = re.sub(rule.lab_zero_counts, "", said)
    if (
        re.search(rule.lab_failed, said)
        or re.search(rule.lab_nonzero_exit, said)
        or re.search(rule.lab_failure_trace, said)
    ):
        return False
    return None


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

    rule = load_lab_line_rule()
    head_lower = request.head.lower()
    decided_passed: bool | None = None
    decided_in_body = False
    decided_by_comment: int | None = None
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
                verdict = _verdict_on_head(rule, record)
                if verdict is not None:
                    decided_passed = verdict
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
        eligible_texts=tuple(text for text, _, _ in eligible),
        other_passing_names=tuple(sorted(other_passing)),
    )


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
            reasons.append(
                ModelProofReason(
                    code=EnumProofCode.LAB_RUN_FAILED,
                    item="a Lab line recording a run that passed",
                    detail="the deciding Lab line records no pass, or a refused, failed or unfinished run",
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
