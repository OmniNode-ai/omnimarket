# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A draft pull request runs no test and no required check reads green on it (OMN-26815).

Ruling 2026-12-23T22:47:09Z: "You need to make sure that is the policy on all
repositories." This file is the rule and its ratchet: a new ``pull_request``
workflow or job without it fails here.

* A workflow that starts on ``pull_request`` or ``pull_request_target`` lists the
  types ``ready_for_review`` (marking ready runs it once on that head) and
  ``converted_to_draft`` (its concurrency group then cancels what is waiting).
* A job that produces no required context is skipped on a draft, by
  ``if: ${{ !github.event.pull_request.draft }}`` (joined to any condition it
  already has) or because it needs a job that is. A skipped job takes no runner.
  A ``push``, ``merge_group`` or scheduled run has no pull request, so the
  condition is true there.
* A job that produces a required context may not be skipped: GitHub counts a
  skipped required check as passed, and the required-check skip guard refuses a
  job-level condition on it. It runs on a draft and fails at once, before any
  other step runs; a step listed ahead of the refusal skips drafts::

      - name: Refuse a draft
        id: draft-refusal
        if: github.event.pull_request.draft
        run: |
          echo "::error::This pull request is a draft. Mark it ready for review to run the tests."
          exit 1

  A later step of that job that runs after a failure (``always()``,
  ``failure()``, ``cancelled()``) excludes drafts itself.
* ``STILL_RUNS_ON_A_DRAFT`` names the required contexts this repository cannot
  yet refuse: each is a call to a reusable workflow of another repository, so it
  has no step of its own, and the guard refuses a condition on the call. The list
  only shrinks.

Required contexts are read from ``.github/required-checks.yaml`` (a row the
guard holds to "never skipped"), plus the one a ruleset requires.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DRAFT_CONDITION = "!github.event.pull_request.draft"
REFUSAL_STEP_ID = "draft-refusal"
REFUSAL_STEP_IF = "github.event.pull_request.draft"
SUMMARY_JOB = ("ci.yml", "ci-summary")
PULL_REQUEST_EVENTS = ("pull_request", "pull_request_target")
DEFAULT_TYPES = ("opened", "synchronize", "reopened")
NEEDED_TYPES = ("ready_for_review", "converted_to_draft")
# Required by a ruleset of dev, not by a manifest row (read 2026-12-24).
RULESET_REQUIRED = frozenset({"repo-evidence / dod-verify"})
STILL_RUNS_ON_A_DRAFT = frozenset(
    {
        ("call-reject-skip.yml", "call-reject-skip-token"),
        ("call-repo-evidence-gate.yml", "repo-evidence"),
        ("ci.yml", "zone-filter"),
        ("docs-validate.yml", "call"),
        ("imperative-contract-guard.yml", "imperative-contract-guard"),
        ("internal-sibling-pins.yml", "internal-sibling-pins"),
        ("required-check-skip-guard-caller.yml", "required-check-skip-guard"),
    }
)

# A term that is false on every pull request event, a draft's included.
_NEVER_A_PULL_REQUEST = re.compile(
    r"github\.event_name == '(push|merge_group|schedule|workflow_dispatch)'"
)
# The status functions that let a job run although a job it needs was skipped.
_RUNS_PAST_A_SKIP = re.compile(r"\b(always|cancelled|failure)\(\)")


def _pairs(node: yaml.Node | None) -> dict[str, tuple[yaml.Node, yaml.Node]]:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: (key, value) for key, value in node.value}


def _text_of(pairs: dict[str, tuple[yaml.Node, yaml.Node]], key: str) -> str:
    found = pairs.get(key)
    if found and isinstance(found[1], yaml.ScalarNode):
        return str(found[1].value)
    return ""


def _expression(condition: str) -> str:
    condition = " ".join(condition.split())
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    return condition


def _conjuncts(expression: str) -> list[str]:
    """The top-level ``&&`` terms; empty when a top-level ``||`` joins them."""
    parts, depth, quoted, start = [], 0, False, 0
    for index, char in enumerate(expression):
        if char == "'":
            quoted = not quoted
        if quoted:
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0 and expression[index : index + 2] == "||":
            return []
        if depth == 0 and expression[index : index + 2] == "&&":
            parts.append(expression[start:index].strip())
            start = index + 2
    parts.append(expression[start:].strip())
    return parts


@dataclass
class Job:
    job_id: str
    key: yaml.Node
    body: yaml.MappingNode
    fields: dict[str, tuple[yaml.Node, yaml.Node]]
    condition: str
    needs: tuple[str, ...]
    refuses: bool

    @property
    def name(self) -> str:
        return _text_of(self.fields, "name") or self.job_id


def _refusal_index(steps: list[yaml.Node]) -> int | None:
    """Where the draft refusal sits, when every step ahead of it skips a draft."""
    for index, step in enumerate(steps):
        fields = _pairs(step)
        condition = _expression(_text_of(fields, "if"))
        if _text_of(fields, "id") == REFUSAL_STEP_ID:
            return index if condition == REFUSAL_STEP_IF else None
        if DRAFT_CONDITION not in _conjuncts(condition):
            return None
    return None


def _jobs(document: yaml.Node | None) -> dict[str, Job]:
    jobs: dict[str, Job] = {}
    for job_id, (key, body) in _pairs(
        _pairs(document).get("jobs", (None, None))[1]
    ).items():
        fields = _pairs(body)
        needs_node = fields.get("needs", (None, None))[1]
        if isinstance(needs_node, yaml.SequenceNode):
            needs = tuple(item.value for item in needs_node.value)
        else:
            needs = (needs_node.value,) if needs_node is not None else ()
        steps_node = fields.get("steps", (None, None))[1]
        steps = steps_node.value if isinstance(steps_node, yaml.SequenceNode) else []
        refuses = _refusal_index(steps) is not None
        condition = _expression(_text_of(fields, "if"))
        jobs[job_id] = Job(job_id, key, body, fields, condition, needs, refuses)
    return jobs


def _skipped_on_a_draft(job_id: str, jobs: dict[str, Job]) -> bool:
    job = jobs.get(job_id)
    if job is None or job.refuses:
        return False
    if any(
        term == DRAFT_CONDITION or _NEVER_A_PULL_REQUEST.fullmatch(term)
        for term in _conjuncts(job.condition)
    ):
        return True
    return not _RUNS_PAST_A_SKIP.search(job.condition) and any(
        _skipped_on_a_draft(needed, jobs) for needed in job.needs
    )


def _pull_request_triggers(
    document: yaml.Node | None,
) -> list[tuple[str, yaml.Node, yaml.Node | None, list[str]]]:
    """``(event, key, value, types)`` for each pull request trigger to hold."""
    on = _pairs(document).get("on", (None, None))[1]
    if on is None:
        return []
    if not isinstance(on, yaml.MappingNode):
        names = on.value if isinstance(on, yaml.SequenceNode) else [on]
        return [
            (item.value, item, None, list(DEFAULT_TYPES))
            for item in names
            if item.value in PULL_REQUEST_EVENTS
        ]
    triggers = []
    for event, (key, value) in _pairs(on).items():
        if event not in PULL_REQUEST_EVENTS:
            continue
        declared = _pairs(value).get("types", (None, None))[1]
        if isinstance(declared, yaml.SequenceNode):
            types = [item.value for item in declared.value]
        elif declared is not None:
            types = [declared.value]
        else:
            types = list(DEFAULT_TYPES)
        # A closed pull request run is the merge's own, never a draft's.
        if types != ["closed"]:
            triggers.append((event, key, value, types))
    return triggers


def _workflows(root: Path) -> list[Path]:
    return sorted((root / ".github" / "workflows").glob("*.y*ml"))


def _compose(path: Path) -> yaml.Node | None:
    return yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)


def required_contexts(root: Path) -> frozenset[str]:
    """The contexts no job of which may be skipped."""
    manifest = yaml.safe_load(
        (root / ".github" / "required-checks.yaml").read_text(encoding="utf-8")
    )
    return RULESET_REQUIRED | {
        gate["name"]
        for gate in manifest["gates"]
        if gate.get("mode") == "REQUIRED" and gate.get("skip_semantics") != "neutral_ok"
    }


def produces(job: Job, required: frozenset[str]) -> bool:
    """Whether the job reports a required context, itself or through its call."""
    if job.name in required:
        return True
    return "uses" in job.fields and any(
        context.startswith(f"{job.job_id} / ") for context in required
    )


def _after_failure_steps(job: Job) -> list[str]:
    """Steps that still run after the refusal and do not exclude a draft."""
    steps_node = job.fields.get("steps", (None, None))[1]
    steps = steps_node.value if isinstance(steps_node, yaml.SequenceNode) else []
    found = []
    for step in steps[(_refusal_index(steps) or 0) + 1 :]:
        fields = _pairs(step)
        condition = _expression(_text_of(fields, "if"))
        if _RUNS_PAST_A_SKIP.search(condition) and (
            DRAFT_CONDITION not in _conjuncts(condition)
        ):
            found.append(_text_of(fields, "name") or _text_of(fields, "id") or "?")
    return found


def check(
    root: Path,
    required: frozenset[str],
    still_runs: frozenset[tuple[str, str]] = frozenset(),
) -> list[str]:
    findings: list[str] = []
    exempt_seen: set[tuple[str, str]] = set()
    summary_refuses = False
    for path in _workflows(root):
        document = _compose(path)
        jobs = _jobs(document)
        triggers = _pull_request_triggers(document)
        if not triggers:
            continue
        for event, _, _, types in triggers:
            findings += [
                f"{path.name}: {event} types lack {needed}"
                for needed in NEEDED_TYPES
                if needed not in types
            ]
        for job_id, job in jobs.items():
            where = f"{path.name}: job {job_id}"
            key = (path.name, job_id)
            wanted = produces(job, required)
            if job.refuses:
                summary_refuses = summary_refuses or key == SUMMARY_JOB
                if not wanted:
                    findings.append(
                        f"{where} produces no required context: skip it on a draft"
                    )
                if DRAFT_CONDITION in _conjuncts(job.condition) or (
                    job.needs and "always()" not in job.condition
                ):
                    findings.append(f"{where} refuses drafts but can itself be skipped")
                findings += [
                    f"{where}: step '{step}' runs on a draft after the refusal"
                    for step in _after_failure_steps(job)
                ]
                continue
            uses = _text_of(job.fields, "uses")
            if key in still_runs and wanted and uses and not uses.startswith("./"):
                exempt_seen.add(key)
                continue
            if wanted:
                findings.append(
                    f"{where}: required job '{job.name}' must refuse a draft with "
                    f"its first step '{REFUSAL_STEP_ID}'"
                )
            elif not _skipped_on_a_draft(job_id, jobs):
                findings.append(f"{where} runs on a draft")
    findings += [
        f"{name}: job {job_id} is listed as still running on a draft and does not"
        for name, job_id in sorted(still_runs - exempt_seen)
    ]
    if not summary_refuses:
        findings.append(
            f"{SUMMARY_JOB[0]}: job {SUMMARY_JOB[1]} does not refuse a draft"
        )
    return findings


# --- the ratchet -------------------------------------------------------------

REQUIRED = frozenset({"CI Summary", "CRLF Gate"})
REFUSAL = """\
      - id: draft-refusal
        if: github.event.pull_request.draft
        run: exit 1
"""
TYPES = "types: [opened, ready_for_review, converted_to_draft]"
GATE = f"""\
name: CI
on:
  pull_request:
    {TYPES}
jobs:
  ci-summary:
    name: CI Summary
    runs-on: fleet
    steps:
{REFUSAL}"""


def _repo(tmp_path: Path, **workflows: str) -> Path:
    directory = tmp_path / ".github" / "workflows"
    directory.mkdir(parents=True)
    for name, body in {"ci": GATE, **workflows}.items():
        (directory / f"{name}.yml").write_text(body, encoding="utf-8")
    return tmp_path


def _workflow(jobs: str) -> str:
    return f"on:\n  pull_request:\n    {TYPES}\njobs:\n{jobs}"


def test_this_repository_follows_the_rule() -> None:
    required = required_contexts(REPO_ROOT)
    assert check(REPO_ROOT, required, STILL_RUNS_ON_A_DRAFT) == []


def test_a_new_pull_request_workflow_without_the_rule_is_refused(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        new="on:\n  pull_request: {}\njobs:\n  lint:\n    runs-on: fleet\n",
    )
    findings = check(root, REQUIRED)
    assert "new.yml: pull_request types lack ready_for_review" in findings
    assert "new.yml: pull_request types lack converted_to_draft" in findings
    assert "new.yml: job lint runs on a draft" in findings


def test_a_job_skipped_with_its_dependency_needs_no_line_of_its_own(
    tmp_path: Path,
) -> None:
    body = _workflow(
        f"  first:\n    if: ${{{{ {DRAFT_CONDITION} }}}}\n    runs-on: fleet\n"
        "  second:\n    needs: first\n    if: needs.first.outputs.x == 'y'\n"
        "    runs-on: fleet\n"
        "  third:\n    needs: first\n    if: always()\n    runs-on: fleet\n"
    )
    findings = check(_repo(tmp_path, new=body), REQUIRED)
    assert findings == ["new.yml: job third runs on a draft"]


@pytest.mark.parametrize(
    "condition",
    [
        f"{DRAFT_CONDITION} || github.event_name == 'push'",
        f"always() && ({DRAFT_CONDITION} || true)",
    ],
)
def test_a_draft_condition_that_does_not_hold_the_job_is_refused(
    tmp_path: Path, condition: str
) -> None:
    body = _workflow(
        f"  lint:\n    if: >-\n      ${{{{ {condition} }}}}\n    runs-on: fleet\n"
    )
    findings = check(_repo(tmp_path, new=body), REQUIRED)
    assert findings == ["new.yml: job lint runs on a draft"]


def test_a_job_no_pull_request_can_start_needs_no_line(tmp_path: Path) -> None:
    body = _workflow(
        "  push-only:\n    if: always() && github.event_name == 'push'\n"
        "    runs-on: fleet\n"
    )
    assert check(_repo(tmp_path, new=body), REQUIRED) == []


def test_a_skipped_required_job_is_refused(tmp_path: Path) -> None:
    body = _workflow(
        f"  crlf:\n    name: CRLF Gate\n    if: ${{{{ {DRAFT_CONDITION} }}}}\n"
        "    runs-on: fleet\n"
    )
    root = _repo(tmp_path, new=body)
    assert check(root, REQUIRED) == [
        "new.yml: job crlf: required job 'CRLF Gate' must refuse a draft with its "
        "first step 'draft-refusal'"
    ]
    fixed = _workflow(
        f"  crlf:\n    name: CRLF Gate\n    runs-on: fleet\n    steps:\n{REFUSAL}"
    )
    (root / ".github/workflows/new.yml").write_text(fixed, encoding="utf-8")
    assert check(root, REQUIRED) == []


def test_the_refusal_may_follow_only_steps_that_skip_a_draft() -> None:
    def index_of(*conditions: str) -> int | None:
        steps = "".join(f"- run: true\n  if: {c}\n" for c in conditions)
        steps += "- id: draft-refusal\n  if: github.event.pull_request.draft\n"
        node = yaml.compose(steps, Loader=yaml.SafeLoader)
        assert isinstance(node, yaml.SequenceNode)
        return _refusal_index(node.value)

    assert index_of() == 0
    assert index_of("${{ !github.event.pull_request.draft }}") == 1
    assert index_of("success()") is None


def test_a_step_that_runs_after_the_refusal_is_refused(tmp_path: Path) -> None:
    body = _workflow(
        f"  crlf:\n    name: CRLF Gate\n    runs-on: fleet\n    steps:\n{REFUSAL}"
        "      - name: report\n        if: always()\n        run: echo\n"
    )
    assert check(_repo(tmp_path, new=body), REQUIRED) == [
        "new.yml: job crlf: step 'report' runs on a draft after the refusal"
    ]


def test_a_job_that_produces_no_required_context_is_skipped_not_refused(
    tmp_path: Path,
) -> None:
    body = _workflow(f"  lint:\n    runs-on: fleet\n    steps:\n{REFUSAL}")
    assert check(_repo(tmp_path, new=body), REQUIRED) == [
        "new.yml: job lint produces no required context: skip it on a draft"
    ]


def test_the_still_running_list_only_shrinks(tmp_path: Path) -> None:
    findings = check(_repo(tmp_path), REQUIRED, frozenset({("gone.yml", "call")}))
    assert findings == [
        "gone.yml: job call is listed as still running on a draft and does not"
    ]


def test_a_repository_without_a_refusing_summary_is_refused(tmp_path: Path) -> None:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    assert check(tmp_path, REQUIRED) == [
        "ci.yml: job ci-summary does not refuse a draft"
    ]


def _row(name: str, conclusion: str, completed_at: str) -> dict[str, object]:
    return {
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "completed_at": completed_at,
    }


def test_after_ready_a_verdict_left_by_the_draft_is_no_verdict() -> None:
    """The CI Summary poll drops the draft run's rows with this jq filter."""
    text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    found = re.search(r"""jq -s --arg ready "\$\{PR_READY_SINCE:-\}" '([^']+)'""", text)
    assert found, "the poll step no longer filters rows by the ready time"
    rows = [
        {"name": name, "conclusion": conclusion, "completed_at": completed}
        for name, conclusion, completed in (
            ("draft-skip", "skipped", "2026-12-23T11:00:00Z"),
            ("draft-failure", "failure", "2026-12-23T11:00:00Z"),
            ("earlier-success", "success", "2026-12-23T11:00:00Z"),
            ("ready-failure", "failure", "2026-12-23T12:30:00Z"),
            ("running", None, None),
        )
    ]

    def kept(ready: str) -> list[str]:
        done = subprocess.run(
            ["jq", "--arg", "ready", ready, found.group(1)],
            input=json.dumps(rows),
            capture_output=True,
            text=True,
            check=True,
        )
        return [row["name"] for row in json.loads(done.stdout)]

    assert kept("2026-12-23T12:00:00Z") == [
        "earlier-success",
        "ready-failure",
        "running",
    ]
    assert kept("") == [row["name"] for row in rows]
