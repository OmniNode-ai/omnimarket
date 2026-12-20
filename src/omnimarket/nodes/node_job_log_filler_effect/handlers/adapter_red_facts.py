# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The red-facts record store and digest of node_job_log_filler_effect (OMN-23832).

``build_record`` turns the end of a red job's log into one typed record: the failing step and a
capped digest of the failing lines. A log that is pytest's junit XML goes through
node_pytest_failure_digest_compute; any other log takes a capped tail of the lines that mark a
failure. ``RedFactsStore`` keeps one file per repository, pull request, head and job, and
``answer_red_facts`` reads only the asked head's directory, so a record of an older head is never
returned for a newer one.

This module imports neither the filler's handler nor its readers: ``onex scm red-facts`` imports
it, and the filler's readers import the scm package.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.scm import ModelScmLocalReadRequest, ModelScmLocalReadResult
from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    ModelJobLogFillerOverlay,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_red_facts import (
    EnumRedFactsStatus,
    ModelRedFactsAnswer,
    ModelRedFactsRecord,
)
from omnimarket.nodes.node_pytest_failure_digest_compute import (
    ModelPytestRunReport,
    digest_pytest_run,
)

_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEAD = re.compile(r"^[0-9a-f]{7,40}$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?")
_SECRET = re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+|Bearer\s+\S+")
_MARKERS = (
    "##[error]",
    "FAILED ",
    "ERROR ",
    "Error:",
    "AssertionError",
    "Traceback",
)
_GROUP = "##[group]"
_ENDGROUP = "##[endgroup]"
_GENERIC_EXIT = re.compile(r"##\[error\]Process completed with exit code \d+")
_CONTEXT_LINES = 8
_DEFAULT_TICK_SECONDS = 120  # the unit's start_interval when no overlay can be read
_ERROR = "##[error]"


def load_red_facts_overlay(path: Path | None = None) -> ModelJobLogFillerOverlay:
    """The filler's overlay: the explicit file, else the one ONEX_SKILL_OVERLAY_ROOTS holds."""
    explicit = yaml.safe_load(path.read_text(encoding="utf-8")) if path else None
    return load_structured_overlay(
        OVERLAY_ID,
        ModelJobLogFillerOverlay,
        explicit=explicit,
        file_env=OVERLAY_FILE_ENV,
    )


def _clean_lines(text: str) -> list[str]:
    cleaned = (
        _SECRET.sub("redacted", _STAMP.sub("", _ANSI.sub("", raw))).rstrip()
        for raw in text.splitlines()
    )
    return list(cleaned)


def _is_failure_line(line: str) -> bool:
    return line.startswith("E ") or any(marker in line for marker in _MARKERS)


def build_record(
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    job_name: str,
    job_id: int,
    text: str,
    total_bytes: int,
    cache_path: str | None,
    overlay: ModelJobLogFillerOverlay,
    now: datetime,
) -> ModelRedFactsRecord:
    """One record from the end of a red job's log, every bound from the overlay."""
    lines = _clean_lines(text)
    stripped = text.lstrip()
    failing_step: str | None = None
    if stripped.startswith(("<?xml", "<testsuite")):
        digest = digest_pytest_run(ModelPytestRunReport(junit_xml=text, exit_code=1))
        kept = [
            line
            for line in (
                digest.failing_node_id,
                digest.exception_type,
                digest.message,
                digest.top_frame,
            )
            if line
        ]
        kind = "junit"
    else:
        first_error = next(
            (i for i, line in enumerate(lines) if _ERROR in line), len(lines)
        )
        group_start = 0
        for index in range(first_error - 1, -1, -1):
            if _GROUP in lines[index]:
                failing_step = lines[index].split(_GROUP, 1)[1].strip() or None
                group_start = index + 1
                break
        # The failing step's own lines: a job's service containers print their output, ``ERROR``
        # lines included, after it, and those are not the failure.
        step_lines = lines[max(group_start - 1, 0) : first_error + 1]
        kept = [line for line in step_lines if _is_failure_line(line)] or [
            line for line in lines if _is_failure_line(line)
        ]
        if kept and all(_GENERIC_EXIT.search(line) for line in kept):
            context = [
                line
                for line in lines[group_start:first_error]
                if line.strip() and _ENDGROUP not in line
            ]
            kept = [*context[-_CONTEXT_LINES:], *kept]
        if not kept:
            kept = [line for line in lines if line.strip()]
        kind = "log_lines"
    digest_lines = tuple(
        line[: overlay.red_facts_line_chars]
        for line in kept[-overlay.red_facts_max_lines :]
    )
    return ModelRedFactsRecord(
        repo=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        check=job_name,
        job_id=job_id,
        failing_step=failing_step,
        digest_lines=digest_lines,
        digest_kind=kind,
        cache_path=cache_path,
        log_total_bytes=total_bytes,
        recorded_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


class RedFactsStore:
    """One JSON file per repository, pull request, head and job under a root."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @classmethod
    def from_overlay(
        cls,
        overlay: ModelJobLogFillerOverlay,
        environ: Mapping[str, str] | None = None,
    ) -> RedFactsStore:
        env = os.environ if environ is None else environ
        state = env.get(overlay.red_facts_state_env, "").strip()
        if not state:
            raise ValueError(
                f"the overlay names {overlay.red_facts_state_env} for the state directory, "
                "and it is unset on this host"
            )
        return cls(Path(state) / overlay.red_facts_subdir)

    def _head_dir(self, repo: str, pr_number: int, head_sha: str) -> Path:
        if _REPO.match(repo) is None or _HEAD.match(head_sha) is None:
            raise ValueError(f"unsafe red-facts key {repo!r} {head_sha!r}")
        owner, name = repo.split("/", 1)
        return self._root / owner / name / str(pr_number) / head_sha

    def has(self, repo: str, pr_number: int, head_sha: str, job_id: int) -> bool:
        return (self._head_dir(repo, pr_number, head_sha) / f"{job_id}.json").is_file()

    def read_job(self, repo: str, job_id: int) -> ModelRedFactsRecord | None:
        """The newest record of one job, whatever pull request and head it was written under."""
        if _REPO.match(repo) is None:
            raise ValueError(f"unsafe red-facts key {repo!r}")
        owner, name = repo.split("/", 1)
        newest: ModelRedFactsRecord | None = None
        for path in (self._root / owner / name).glob(f"*/*/{int(job_id)}.json"):
            try:
                record = ModelRedFactsRecord.model_validate_json(
                    path.read_text(encoding="utf-8")
                )
            except (OSError, ValidationError):
                continue
            if newest is None or record.recorded_at > newest.recorded_at:
                newest = record
        return newest

    def write(self, record: ModelRedFactsRecord) -> Path:
        directory = self._head_dir(record.repo, record.pr_number, record.head_sha)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{record.job_id}.json"
        temporary = directory / f".{record.job_id}.json.tmp"
        temporary.write_text(record.model_dump_json(), encoding="utf-8")
        os.replace(temporary, target)
        return target

    def read(
        self, repo: str, pr_number: int, head_sha: str
    ) -> tuple[ModelRedFactsRecord, ...]:
        directory = self._head_dir(repo, pr_number, head_sha)
        if not directory.is_dir():
            return ()
        records: list[ModelRedFactsRecord] = []
        for path in directory.glob("*.json"):
            try:
                records.append(
                    ModelRedFactsRecord.model_validate_json(
                        path.read_text(encoding="utf-8")
                    )
                )
            except (OSError, ValidationError):
                continue
        return tuple(sorted(records, key=lambda record: record.job_id))


def answer_red_facts(
    *,
    store: RedFactsStore,
    repo: str,
    pr_number: int,
    head_sha: str,
    head_age_seconds: int | None = None,
) -> ModelRedFactsAnswer:
    """The records of the asked head, else ``not_filled``: never another head's text."""
    records = store.read(repo, pr_number, head_sha)
    if records:
        return ModelRedFactsAnswer(
            status=EnumRedFactsStatus.FOUND,
            repo=repo,
            pr_number=pr_number,
            head_sha=head_sha,
            records=records,
            head_age_seconds=head_age_seconds,
        )
    return ModelRedFactsAnswer(
        status=EnumRedFactsStatus.NOT_FILLED,
        repo=repo,
        pr_number=pr_number,
        head_sha=head_sha,
        reason=(
            f"no red-facts record for head {head_sha[:10]}; "
            "the filler has not filled this head yet"
        ),
        head_age_seconds=head_age_seconds,
    )


def run_id_red_job_ids(
    *, repo: str, run_id: int, watcher_state_path: Path | None
) -> tuple[int, ...] | None:
    """The red job ids of a workflow run, when ``run_id`` is a ``ci.red_facts`` run id of the local watcher state.

    ``red_facts`` rows are ``[name, conclusion, run_id, completed_at]``; every red job of one workflow run shares the
    run id, while ``ci.detail`` rows ``[name, job_id, completed_at]`` carry the job ids (OMN-27139). None when the
    state is unreadable, the id names no red run of ``repo``, or it is also a job id in the state, so the read goes on
    as a job read. Nothing here reads GitHub or the job-log cache.
    """
    if watcher_state_path is None:
        return None
    try:
        prs = (json.loads(watcher_state_path.read_text(encoding="utf-8"))).get("prs")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(prs, dict):
        return None
    name = repo.split("/", 1)[-1].lower()
    wanted = str(run_id)
    jobs: set[int] = set()
    for record in prs.values():
        ci = record.get("ci") if isinstance(record, dict) else None
        facts = record.get("facts") if isinstance(record, dict) else None
        if not isinstance(ci, dict) or not isinstance(facts, dict):
            continue
        if str(facts.get("repo", "")).lower() != name:
            continue
        detail = [row for row in ci.get("detail") or [] if len(row) >= 2]
        if any(str(row[1]) == wanted for row in detail):
            return None
        red_names = {
            row[0]
            for row in ci.get("red_facts") or []
            if len(row) >= 3 and str(row[2]) == wanted
        }
        if not red_names:
            continue
        latest: dict[str, tuple[str, int]] = {}
        for row in detail:
            if row[0] in red_names and str(row[1]).isdigit():
                stamp = str(row[2]) if len(row) > 2 else ""
                if row[0] not in latest or stamp >= latest[row[0]][0]:
                    latest[row[0]] = (stamp, int(row[1]))
        jobs.update(job for _, job in latest.values())
    return tuple(sorted(jobs)) if jobs else None


def answer_job_log_record(
    *, repo: str, job_id: int, overlay: ModelJobLogFillerOverlay | None = None
) -> dict[str, object] | None:
    """What ``onex scm job-log`` prints when the job has a record, else None (the raw read goes on)."""
    store = RedFactsStore.from_overlay(overlay or load_red_facts_overlay())
    record = store.read_job(repo, job_id)
    if record is None:
        return None
    return ModelRedFactsAnswer(
        status=EnumRedFactsStatus.FOUND,
        repo=repo,
        pr_number=record.pr_number,
        head_sha=record.head_sha,
        records=(record,),
    ).model_dump(mode="json")


def not_cached_job_log_result(*, repo: str, job_id: int) -> dict[str, object]:
    """The typed answer for a job with no record and no cached log: the filler's next tick may fill it."""
    try:
        tick_seconds = load_red_facts_overlay().filler_tick_seconds
    except (NodeOverlayError, ValueError, OSError):
        tick_seconds = _DEFAULT_TICK_SECONDS
    return {
        "status": "not_cached",
        "repo": repo,
        "job_id": job_id,
        "filler_tick_seconds": tick_seconds,
        "reason": (
            f"job {job_id} has no red-facts record and no cached log; the next filler tick "
            f"(within {tick_seconds} s) fills it if the job is a red job of an open pull "
            "request's current head. Ask again after that tick; no GitHub read was made."
        ),
    }


def answer_red_facts_read(
    request: ModelScmLocalReadRequest, checks: ModelScmLocalReadResult
) -> ModelScmLocalReadResult:
    """The already-read PR_CHECKS head, answered from the red-facts store."""
    if not checks.answered:
        return checks.model_copy(update={"read": request.read})
    head = checks.result.get("head_sha")
    if not isinstance(head, str) or not head or request.pr_number is None:
        return ModelScmLocalReadResult(
            read=request.read,
            repo=request.repo,
            pr_number=request.pr_number,
            answered=False,
            unanswered_reason="the watcher record has no head commit",
        )
    raw = checks.result.get("read_at")
    read_at: datetime | None = None
    if isinstance(raw, str) and raw:
        try:
            read_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            read_at = None
        else:
            read_at = read_at if read_at.tzinfo else read_at.replace(tzinfo=UTC)
    head_age_seconds = (
        max(0, int((datetime.now(UTC) - read_at).total_seconds()))
        if read_at is not None
        else None
    )
    try:
        store = RedFactsStore.from_overlay(load_red_facts_overlay())
        answer = answer_red_facts(
            store=store,
            repo=request.repo,
            pr_number=request.pr_number,
            head_sha=head,
            head_age_seconds=head_age_seconds,
        )
    except (NodeOverlayError, ValueError, OSError) as exc:
        return ModelScmLocalReadResult(
            read=request.read,
            repo=request.repo,
            pr_number=request.pr_number,
            answered=False,
            unanswered_reason=f"the red-facts store is unreadable: {exc}",
        )
    return ModelScmLocalReadResult(
        read=request.read,
        repo=request.repo,
        pr_number=request.pr_number,
        answered=True,
        source="watcher",
        watcher_tick=checks.watcher_tick,
        result=answer.model_dump(mode="json"),
    )


__all__ = [
    "RedFactsStore",
    "answer_job_log_record",
    "answer_red_facts",
    "answer_red_facts_read",
    "build_record",
    "load_red_facts_overlay",
    "not_cached_job_log_result",
    "run_id_red_job_ids",
]
