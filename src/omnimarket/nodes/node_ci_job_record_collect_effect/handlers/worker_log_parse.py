# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: pure parsing functions imported by handler_ci_job_record_collect, not a routed handler
"""Read the named fields of one runner worker log.

The job message carries masked variables and tokens: only the fields named here leave this module.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any, NamedTuple

_LINE = r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)Z \w+\s+\w+\] "
_MESSAGE = re.compile(_LINE + r"Job message:", re.MULTILINE)
_RESULT = re.compile(
    _LINE + r"Job result after all job steps finish: (\w+)", re.MULTILINE
)
_CANCEL = re.compile(_LINE + r"Cancellation/Shutdown message received", re.MULTILINE)
_CONCLUSIONS = {
    "succeeded": "success",
    "succeededwithissues": "success",
    "failed": "failure",
    "canceled": "cancelled",
    "skipped": "skipped",
}


class ParsedJob(NamedTuple):
    repository: str
    job: str
    display_name: str
    run_id: str
    run_attempt: str
    job_id: str
    workflow_repository: str
    workflow_path: str
    workflow_sha: str
    start: datetime
    end: datetime
    conclusion: str
    cancelled_at: datetime | None


def _when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def _context(value: Any) -> dict[str, Any]:
    """The runner's ``{"t": 2, "d": [{"k":, "v":}]}`` dictionary as a dict."""
    return {entry["k"]: entry["v"] for entry in value["d"]}


def parse_worker_log(text: str) -> ParsedJob | None:
    """The finished job this log records; None while it runs. A malformed log raises ValueError."""
    result = _RESULT.search(text)
    message = _MESSAGE.search(text)
    if result is None or message is None:
        return None
    try:
        body, _ = json.JSONDecoder().raw_decode(text, text.index("{", message.end()))
        github = _context(body["contextData"]["github"])
        job = _context(body["contextData"]["job"])
        cancel = _CANCEL.search(text)
        return ParsedJob(
            repository=str(github["repository"]),
            job=str(body["variables"]["system.github.job"]["value"]),
            display_name=str(body.get("jobDisplayName", "")),
            run_id=str(github["run_id"]),
            run_attempt=str(github.get("run_attempt", "1")),
            job_id=str(job["check_run_id"]).removesuffix(".0"),
            workflow_repository=str(job["workflow_repository"]),
            workflow_path=str(job["workflow_file_path"]),
            workflow_sha=str(job["workflow_sha"]),
            start=_when(message.group(1)),
            end=_when(result.group(1)),
            conclusion=_CONCLUSIONS[result.group(2).lower()],
            cancelled_at=_when(cancel.group(1)) if cancel else None,
        )
    except (KeyError, TypeError) as exc:
        # The key only: the message body is never quoted.
        raise ValueError(f"job message lacks a field: {type(exc).__name__}") from None
