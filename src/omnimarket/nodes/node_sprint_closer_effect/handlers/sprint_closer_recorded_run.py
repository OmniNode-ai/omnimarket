# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a recorded run answers a lab check (OMN-28442).

The decision is one pure function. The collecting half reads the request and the receipt lab hosts publish for
every unit they run and the stored limit, and reports what it could not read as unread. The host fetches the revision, runs the
words and reports the exit code itself, so what is left to check is that words and revision are the merged ones. The closer itself starts no process for a lab check.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial
from importlib import resources

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    UNBOUND_LABEL,
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunAnswer,
    ModelRecordedRunChange,
    ModelRecordedRunQuestion,
    ModelRecordedRunSettings,
)
from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelChangeContainment,
    ModelCheckResult,
    ModelMergedChange,
    ModelMergedState,
)

SETTING_ID = "sprint_closer_recorded_run"

# ``--sha "$(git rev-parse HEAD)"``: the one shell value a lab check may hold before its command words.
_HEAD_SHA = re.compile(r"\$\(git rev-parse HEAD\)")
_SHELL_OPERATORS = frozenset("();<>|&")
# A unit the host ended at its time limit counts as failed; any other status without an exit code ran nothing.
_TIMED_OUT_EXIT = 124


def answer_recorded_run(q: ModelRecordedRunQuestion) -> ModelRecordedRunAnswer:
    if q.records_error is not None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.RECORDS_UNREAD,
            detail=f"the recorded runs could not be read ({q.records_error})",
        )
    if q.run is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_RECORDED_RESULT,
            detail="no recorded result: the lab's topics keep no finished run of this check's command words",
        )
    if q.run.command != q.command:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.OTHER_COMMAND,
            detail="the recorded run ran another command than the contract states",
        )
    if q.run.exit_code is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.INCOMPLETE_RUN,
            detail="the newest recorded run ended without an exit code",
        )
    if q.run.exit_code != 0:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NONZERO_EXIT,
            detail=f"the recorded run exited {q.run.exit_code}",
        )
    if q.contract_merged is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CONTRACT_MERGE_UNREAD,
            detail="whether the contract that states the check is merged could not be read",
        )
    if not q.contract_merged:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CONTRACT_NOT_MERGED,
            detail="the contract that states the check was not read from the merged state of its base branch",
        )
    if q.changes is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CHANGES_UNREAD,
            detail="the ticket's merged changes could not be read",
        )
    if len(q.changes) == 0:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_MERGED_CHANGE,
            detail="none of the ticket's merged changes was found, so no revision can be checked",
        )
    other_repositories = sorted(
        {
            change.repository
            for change in q.changes
            if change.repository != q.run.repository
        }
    )
    if other_repositories:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.NO_REVISION,
            detail=f"the recorded run names no revision of {', '.join(other_repositories)}",
        )
    if q.revision_merged is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.REVISION_MERGE_UNREAD,
            detail=f"whether the recorded revision {q.run.revision} is merged could not be read",
        )
    if not q.revision_merged:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.REVISION_NOT_MERGED,
            detail=f"the recorded revision {q.run.revision} is neither on the base branch nor has the files of a merged change",
        )
    lacking = sorted(change.name for change in q.changes if change.contained is False)
    if lacking:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.REVISION_LACKS_CHANGE,
            detail=f"the recorded revision {q.run.revision} lacks the merged change {', '.join(lacking)}",
        )
    unread = sorted(change.name for change in q.changes if change.contained is None)
    if unread:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.CONTAINMENT_UNREAD,
            detail=f"containment could not be read for {', '.join(unread)}",
        )
    if q.max_age_s is None:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.LIMIT_UNREAD,
            detail=f"the greatest age of a recorded run was not read: recorded_run_max_age_s of sprint_closer_recorded_run ({q.limit_error})",
        )
    age_seconds = (q.now - q.run.ended_at).total_seconds()
    if age_seconds > q.max_age_s:
        return ModelRecordedRunAnswer(
            evidence_id=q.evidence_id,
            label=q.label,
            reason=EnumRecordedRunReason.TOO_OLD,
            detail=f"the recorded run ended {int(age_seconds)} s ago, older than the stored recorded_run_max_age_s",
        )
    return ModelRecordedRunAnswer(
        evidence_id=q.evidence_id,
        label=q.label,
        reason=EnumRecordedRunReason.ANSWERED,
        detail=f"recorded run exit 0 at {q.run.revision} by {q.run.producer_lane}",
    )


def record_topics() -> tuple[str, str]:
    """The topics of the receipts and of the requests, in the order they are read, as this node's contract names them.

    Receipts first: the request of every receipt read is then already on the topic read second.
    """
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    declared = yaml.safe_load(text)["sprint_closer"]
    return str(declared["recorded_runs_topic"]), str(
        declared["recorded_run_requests_topic"]
    )


def count_answered(
    state: Mapping[str, object], answers: Sequence[ModelRecordedRunAnswer]
) -> dict[str, object]:
    """A copy of dod_verify's state in which each answered lab check counts as verified.

    The closeout decision reads the counters, so they move with the check, as the eligibility rule reads it.
    """
    counted = dict(state)
    items = counted.get("checks")
    checks: list[object] = []
    moved: list[Mapping[str, object]] = []
    for item in items if isinstance(items, list) else []:
        mine = [a for a in answers if a.evidence_id == item.get("evidence_id")]
        if (
            mine
            and item.get("status") == "skipped"
            and all(a.reason is EnumRecordedRunReason.ANSWERED for a in mine)
        ):
            item = {**item, "status": "verified", "message": mine[0].detail}
            moved.append(item)
        checks.append(item)
    if not moved:
        return counted
    counted["checks"] = checks
    verified = _count(counted, "verified_count") + len(moved)
    counted["verified_count"] = verified
    counted["skipped_count"] = max(0, _count(counted, "skipped_count") - len(moved))
    counted["behavior_proving_count"] = _count(counted, "behavior_proving_count") + sum(
        i.get("proof_class") == "behavior" for i in moved
    )
    total = _count(counted, "total_checks")
    if verified + _count(counted, "non_probative_count") == total and not _count(
        counted, "failed_count"
    ):
        counted["status"] = "verified"
        counted["error_message"] = None
    return counted


def _count(state: Mapping[str, object], name: str) -> int:
    value = state.get(name)
    return value if isinstance(value, int) else 0


def lab_command_words(command: str) -> tuple[str, tuple[str, ...]] | None:
    """The repository and the command words a lab check asks a host to run; None when they cannot be told exactly.

    A check that holds a second command, a shell value among its words or no repository answers from no receipt.
    """
    lexer = shlex.shlex(
        _HEAD_SHA.sub("HEAD", command), posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    if any(word and set(word) <= _SHELL_OPERATORS for word in words):
        return None
    starts = [i for i in range(len(words)) if words[i : i + 2] == ["lab-work", "run"]]
    if not starts or "--" not in words[starts[0] :]:
        return None
    end = words.index("--", starts[0])
    options, argv = words[starts[0] + 2 : end], tuple(words[end + 1 :])
    if not argv or any("$" in word or "`" in word for word in argv):
        return None
    if options.count("--repo") != 1 or options[-1] == "--repo":
        return None
    return options[options.index("--repo") + 1], argv


def _asked_words(payload: Mapping[str, object]) -> tuple[str, tuple[str, ...]] | None:
    """The repository and command words a request states; None when it states none that can be told."""
    repo, argv = payload.get("repo"), payload.get("argv")
    if not isinstance(repo, str) or not isinstance(argv, list):
        return None
    return repo, tuple(str(word) for word in argv)


def _asked_units(
    wanted: Mapping[tuple[str, tuple[str, ...]], object], requests: Sequence[bytes]
) -> dict[str, ModelLabWorkUnitRequest]:
    """The requests, by unit, that asked a host for the words of one of the wanted checks."""
    payloads: dict[str, list[Mapping[str, object]]] = {}
    for raw in requests:
        payload = json.loads(raw)["payload"]
        payloads.setdefault(str(payload.get("work_unit_id")), []).append(payload)
    asked: dict[str, ModelLabWorkUnitRequest] = {}
    for unit, same in payloads.items():
        if not any(_asked_words(p) in wanted for p in same):
            continue
        if any(p != same[0] for p in same):
            raise ValueError(f"unit {unit} was asked for with two different requests")
        asked[unit] = ModelLabWorkUnitRequest.model_validate(same[0])
    return asked


def read_recorded_runs(
    ticket_id: str,
    checks: Sequence[ModelCheckResult],
    receipts: Sequence[bytes],
    requests: Sequence[bytes],
) -> tuple[ModelRecordedCheckRun, ...]:
    """The runs of the ticket's lab checks among the units lab hosts were asked for and answered.

    The request holds the command words, the receipt what came of them; they are one run by the unit's id. A
    receipt whose request is not kept is no proof. Raises when a publication cannot be read, or when a request and
    its receipt name another repository or revision: skipping it would let an older run stand for a newer one.
    """
    wanted: dict[tuple[str, tuple[str, ...]], list[tuple[ModelCheckResult, str]]] = {}
    for check in checks:
        for command in check.lab_commands:
            words = lab_command_words(command)
            if words is not None:
                wanted.setdefault(words, []).append((check, command))
    asked = _asked_units(wanted, requests)
    found: list[ModelRecordedCheckRun] = []
    for raw in receipts:
        envelope = json.loads(raw)
        payload = envelope["payload"]
        request = asked.get(str(payload.get("work_unit_id")))
        if request is None:
            continue
        receipt = ModelLabWorkUnitReceipt.model_validate(payload)
        if (receipt.repo, receipt.commit_sha) != (request.repo, request.commit_sha):
            raise ValueError(
                f"the receipt of unit {receipt.work_unit_id} names another repository or revision than its request"
            )
        code = (
            _TIMED_OUT_EXIT
            if receipt.status is EnumLabWorkUnitStatus.TIMED_OUT
            else receipt.exit_code
        )
        ended = datetime.fromisoformat(envelope["envelope_timestamp"])
        found.extend(
            ModelRecordedCheckRun(
                ticket_id=ticket_id,
                label=label,
                evidence_id=check.evidence_id,
                command=command,
                repository=receipt.repo.rpartition("/")[2],
                repository_identity=receipt.repo,
                revision=receipt.commit_sha,
                host=receipt.host,
                started_at=ended - timedelta(seconds=receipt.duration_seconds),
                ended_at=ended,
                exit_code=code,
                producer_lane=receipt.lane,
                work_unit_id=receipt.work_unit_id,
            )
            for check, command in wanted[(request.repo, tuple(request.argv))]
            for label in check.lab_labels
        )
    return tuple(found)


def _runs_of(
    runs: Sequence[ModelRecordedCheckRun], label: str, evidence_id: str
) -> list[ModelRecordedCheckRun]:
    # dod_verify names a check "<repo>:<id>" when a ticket's contracts come from several repositories.
    return [
        r
        for r in runs
        # A check with no live binding is looked up as unbound, yet its run carries the
        # contract's label when every binding was retired, so any label of the check counts.
        if label in (UNBOUND_LABEL, r.label)
        and evidence_id in (r.evidence_id, f"{r.repository}:{r.evidence_id}")
    ]


def newest_run(
    runs: Sequence[ModelRecordedCheckRun], label: str, evidence_id: str
) -> ModelRecordedCheckRun | None:
    """The newest run of this label and check; of two ended at one time, one that did not pass."""
    found = _runs_of(runs, label, evidence_id)
    if not found:
        return None
    return max(found, key=lambda r: (r.ended_at, r.exit_code != 0, r.model_dump_json()))


def _newest_conflict(
    runs: Sequence[ModelRecordedCheckRun], newest: ModelRecordedCheckRun
) -> bool:
    """Whether runs ended at the newest time passed against another tree: neither is the newer one."""
    return newest.exit_code == 0 and any(
        r.ended_at == newest.ended_at
        and (r.repository_identity, r.revision)
        != (newest.repository_identity, newest.revision)
        for r in runs
    )


def read_recorded_run_settings() -> tuple[ModelRecordedRunSettings | None, str | None]:
    """The stored limits, or why they were not read. No file and no code holds a value."""
    try:
        return partial(load_store_setting, SETTING_ID, ModelRecordedRunSettings)(), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"[:300]


def recorded_run_answers(
    *,
    ticket_id: str,
    checks: Sequence[ModelCheckResult],
    runs: Sequence[ModelRecordedCheckRun],
    records_error: str | None,
    changes: Sequence[ModelMergedChange] | None,
    containments: Sequence[ModelChangeContainment],
    settings: ModelRecordedRunSettings | None,
    limit_error: str | None,
    merged_states: Sequence[ModelMergedState],
    now: datetime,
) -> tuple[ModelRecordedRunAnswer, ...]:
    """One answer per lab check and label."""
    contained = {
        (c.repository, c.commit, c.revision): c.contained for c in containments
    }
    merged = {(s.repository, s.revision): s for s in merged_states}
    answers: list[ModelRecordedRunAnswer] = []
    for check in checks:
        if not check.lab_commands:
            continue
        contract = (
            None
            if check.contract_revision is None
            else merged.get(check.contract_revision)
        )
        for label in check.lab_labels:
            run = newest_run(runs, label, check.evidence_id)
            ran = None if run is None else merged.get((run.repository, run.revision))
            seen = (
                None
                if changes is None
                else tuple(
                    ModelRecordedRunChange(
                        repository=c.repository,
                        name=c.name,
                        contained=None
                        if ran is None or ran.commit is None or c.commit is None
                        else contained.get((c.repository, c.commit, ran.commit)),
                    )
                    for c in changes
                )
            )
            command = (
                run.command
                if run is not None and run.command in check.lab_commands
                else check.lab_commands[0]
            )
            answered = answer_recorded_run(
                ModelRecordedRunQuestion(
                    ticket_id=ticket_id,
                    label=label,
                    evidence_id=check.evidence_id,
                    command=command,
                    run=run,
                    records_error=records_error,
                    changes=seen,
                    max_age_s=None
                    if settings is None
                    else settings.recorded_run_max_age_s,
                    limit_error=limit_error,
                    contract_merged=None if contract is None else contract.merged,
                    revision_merged=None if ran is None else ran.merged,
                    now=now,
                )
            )
            if run is not None and _newest_conflict(
                _runs_of(runs, label, check.evidence_id), run
            ):
                answered = ModelRecordedRunAnswer(
                    evidence_id=check.evidence_id,
                    label=label,
                    reason=EnumRecordedRunReason.CONFLICTING_RUNS,
                    detail="recorded runs of two revisions ended at one time, so none of them is the newest",
                )
            answers.append(
                answered
                if run is None
                else answered.model_copy(
                    update={
                        "run": run.work_unit_id,
                        "repository": run.repository,
                        "revision": run.revision,
                        "repository_identity": run.repository_identity,
                    }
                )
            )
    return tuple(answers)


__all__ = [
    "SETTING_ID",
    "answer_recorded_run",
    "count_answered",
    "newest_run",
    "read_recorded_run_settings",
    "read_recorded_runs",
    "record_topics",
    "recorded_run_answers",
]
