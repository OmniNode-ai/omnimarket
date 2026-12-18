"""The one short stderr line that names the pull request a completed pr-create opened.

``onex scm pr-create`` prints one compact JSON line whose PR number sits far
into the line, so a lane that trims its output (``2>&1 | tail -5 | cut -c1-N``)
loses it. This line is printed last, is short, and carries the number first.
"""

from __future__ import annotations

from omnimarket.models.scm.model_scm_command import ModelScmAnswer

PR_OPENED_PREFIX = "PR-OPENED"


def pr_opened_line(answer: ModelScmAnswer) -> str | None:
    """``PR-OPENED <repo>#<number> <html_url>`` for a completed (or replayed) pr_create, else None."""
    if answer.operation != "pr_create" or answer.outcome != "completed":
        return None
    result = answer.result
    number = result.get("pr_number")
    url = result.get("html_url")
    if result.get("mode") == "dry_run" or not isinstance(number, int) or not url:
        return None
    return f"{PR_OPENED_PREFIX} {answer.repo}#{number} {url}"
