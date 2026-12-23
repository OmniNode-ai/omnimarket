# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only facts for the milestone every standup leads with (OMN-26999).

The milestone is a declared setting (the ``standup_milestone`` overlay): its name, the ordered path that defines "works",
the read-only check behind each step, where the work that blocks it lives and where its date lives. This reads that
setting and runs each check. A failed reading is an error entry and a missing setting is loud, never a guess.

Three more readings ride on it. The merged changes of the window that sit under the milestone's blocking roots are
counted (the only work a standup may group). The recorded date is read from the caller's ledger reading and is never
required. The live state of each pull request a draft would name under Still blocked is classified from the readings the
caller took from the PR watcher's state.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    NodeOverlayError,
    NodeOverlayNotFoundError,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.handlers.scm.scm_gh_read_runner import gh_runner
from omnimarket.handlers.standup_p0 import (
    OVERLAY_ID,
    invalid_problem,
    p0_of_document,
    render_p0_lines,
    unconfigured,
    with_states,
)
from omnimarket.models.overlay_documents.model_standup_milestone_overlay import (
    ModelStandupMilestoneOverlay,
)
from omnimarket.nodes.node_standup_milestone_effect.models.model_standup_milestone import (
    ModelLedgerReading,
    ModelStandupMilestoneRequest,
    ModelStandupMilestoneResult,
)

Item = dict[str, Any]
Runner = Callable[[list[str]], tuple[int, str, str]]
Fetch = Callable[[str, float], tuple[int, str, str]]
LinearFetch = Callable[[list[str], dict[str, str]], dict[str, list[str]]]
LedgerFetch = Callable[[list[str], str], tuple[int, str, str]]

ORG = "OmniNode-ai"
LINEAR_KEY_ENV = "LINEAR_API_KEY"
FAILURES = {"FAILURE", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ACTION_REQUIRED"}
MILESTONE_OVERLAY = "standup_milestone"
MILESTONE_OVERLAY_ENV = "ONEX_STANDUP_MILESTONE_OVERLAY"
ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"
CHECK_KINDS = ("http", "workflow_run", "board_probe")
BLOCKING_KINDS = ("linear_issue_roots",)
SETTING_REQUIRED = (
    "name",
    "milestone_key",
    "steps",
    "blocking_work_kind",
    "blocking_work_ref",
    "date_source",
)
DATE_SOURCES = ("ledger_ruling", "linear_target_date")
TICKET_ID_RE = re.compile(r"[A-Z]{2,6}-\d+")
LEDGER_ROW_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| RULING \| (.*)")
ANCESTOR_DEPTH = 12  # a chain this long may be longer than the read can report
LINEAR_CHUNK = 40


#: The lines that end the output: the newest RSD version row of the ledger (OMN-28205), as the container binds them.
RsdVersions = Callable[[ModelStandupMilestoneRequest, datetime], list[str]]


class LinearUnavailableError(RuntimeError):
    """Linear did not answer the ancestry read."""


class OverlayError(ValueError):
    """The milestone overlay is not in the shape this reader accepts."""


def _overlay_value(text: str) -> Any:
    """One value: a JSON object or array, a quoted string, an integer, a boolean or a plain string."""
    if text[:1] in '{["':
        try:
            return json.loads(text)
        except ValueError as error:
            raise OverlayError(f"not valid JSON: {text[:60]}") from error
    if text[:1] == "'" and text[-1:] == "'" and len(text) > 1:
        return text[1:-1]
    if text in ("true", "false"):
        return text == "true"
    return int(text) if re.fullmatch(r"-?\d+", text) else text


def parse_overlay(text: str) -> dict[str, Any]:
    """The overlay's own shape without PyYAML: ``key: value``, and ``key:`` followed by ``- value`` lines at column 0.

    A value that is an object (a step) is one line of JSON, which is also valid YAML, so the same file loads with a
    full YAML reader. Anything else (nesting by indentation, anchors, multi-line scalars) is refused by name.
    """
    out: dict[str, Any] = {}
    key: str | None = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            if line.startswith("- "):
                if key is None or not isinstance(out.get(key), list):
                    raise OverlayError("a list item with no key above it")
                out[key].append(_overlay_value(line[2:].strip()))
            elif line[0] in " \t":
                raise OverlayError(
                    "indentation is not supported; put each step on one line"
                )
            else:
                name, sep, value = line.partition(":")
                if not sep or not name.strip():
                    raise OverlayError("expected `key: value`")
                value = value.strip()
                key = name.strip()
                out[key] = [] if value == "" else _overlay_value(value)
                key = key if value == "" else None
        except OverlayError as error:
            raise OverlayError(f"line {number}: {error}") from error
    return out


def _check_problem(step: str, check: Any) -> str:
    if not isinstance(check, dict):
        return f"step {step}: a check is not an object"
    cid, kind = check.get("id"), check.get("kind")
    if not cid or kind not in CHECK_KINDS or not check.get("covers"):
        return f"step {step}: a check needs id, covers and kind in {', '.join(CHECK_KINDS)}"
    need = {
        "http": ("url",),
        "workflow_run": ("repo", "workflow"),
        "board_probe": ("probe",),
    }[kind]
    missing = [k for k in need if not check.get(k)]
    return f"step {step} check {cid}: missing {', '.join(missing)}" if missing else ""


def validate_setting(setting: dict[str, Any]) -> str:
    """Empty when the setting can drive a report, else the first problem in plain words."""
    missing = [k for k in SETTING_REQUIRED if setting.get(k) in (None, "", [])]
    if missing:
        return f"the overlay lacks {', '.join(missing)}"
    if setting["date_source"] not in DATE_SOURCES:
        return f"date_source must be one of {', '.join(DATE_SOURCES)}"
    if setting["blocking_work_kind"] not in BLOCKING_KINDS:
        return f"blocking_work_kind must be one of {', '.join(BLOCKING_KINDS)}"
    steps = setting["steps"]
    if not isinstance(steps, list) or not all(
        isinstance(s, dict) and s.get("id") and s.get("name") for s in steps
    ):
        return "every step needs an id and a name"
    checks = 0
    for step in steps:
        listed = step.get("checks") or []
        if not isinstance(listed, list):
            return f"step {step['id']}: checks must be a list"
        if not listed and not step.get("not_built"):
            return f"step {step['id']} names no checks and is not marked not_built"
        for check in listed:
            problem = _check_problem(step["id"], check)
            if problem:
                return problem
        checks += len(listed)
    return "" if checks else "the overlay names no checks"


def _is_yaml(text: str) -> bool:
    try:
        yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    return True


def load_milestone_setting(
    explicit: Path | None, env: dict[str, str]
) -> tuple[dict[str, Any] | None, str, str]:
    """(setting, path read, problem). A problem is a sentence; the setting is None when there is one."""
    if explicit is None and env.get(MILESTONE_OVERLAY_ENV):
        explicit = Path(env[MILESTONE_OVERLAY_ENV])
    roots = [r for r in env.get(ROOTS_ENV, "").split(os.pathsep) if r.strip()]
    candidates = (
        [explicit]
        if explicit is not None
        else [Path(r) / MILESTONE_OVERLAY / "overlay.yaml" for r in roots]
    )
    found = next((p for p in candidates if p.is_file()), None)
    if found is None:
        tried = (
            ", ".join(str(p) for p in candidates)
            or f"nothing ({ROOTS_ENV} and {MILESTONE_OVERLAY_ENV} are unset)"
        )
        return None, "", f"no {MILESTONE_OVERLAY} overlay found; tried {tried}"
    try:
        text = found.read_text(encoding="utf-8")
        try:
            setting = parse_overlay(text)
        except OverlayError as error:
            # `onex settings set` rewrites an overlay's local file with a YAML dump (indented block style), which the strict
            # reader refuses by name; a file that is valid YAML still loads. A file that is neither reports the strict error.
            loaded = yaml.safe_load(text) if _is_yaml(text) else None
            if not isinstance(loaded, dict):
                raise error from None
            setting = loaded
    except (OSError, UnicodeError, OverlayError) as error:
        return None, str(found), f"{found} is unreadable: {error}"
    problem = validate_setting(setting)
    return (
        (None, str(found), f"{found}: {problem}")
        if problem
        else (setting, str(found), "")
    )


def http_fetch(url: str, timeout: float) -> tuple[int, str, str]:
    """One read-only GET. (status, body, error): a refused status keeps its body, a dead connection has status 0."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "standup-facts", "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return (
                response.status,
                response.read(1_000_000).decode("utf-8", "replace"),
                "",
            )
    except urllib.error.HTTPError as error:
        return error.code, error.read(1_000_000).decode("utf-8", "replace"), ""
    except (urllib.error.URLError, OSError, ValueError) as error:
        return 0, "", str(getattr(error, "reason", error))


def ledger_runner(
    reader: list[str], grep: str, kind: str = "RULING"
) -> tuple[int, str, str]:
    """The newest rows of ``kind`` naming ``grep``, through the caller's own ledger reader (never the ledger's storage)."""
    command = [
        *reader,
        "query",
        "--kind",
        kind,
        "--grep",
        grep,
        "--limit",
        "20",
        "--cut",
        "4000",
    ]
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, "", str(error)
    return done.returncode, done.stdout, done.stderr


def linear_ancestry(tickets: list[str], env: dict[str, str]) -> dict[str, list[str]]:
    """Each ticket's chain of identifiers (itself first), read through the Linear snapshot node, the one node that asks Linear."""
    command = [
        sys.executable,
        "-B",
        "-m",
        "omnimarket.nodes.node_linear_snapshot_effect",
        "--ancestry",
        ",".join(tickets),
    ]
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env={**os.environ, **env},
        )
        chains = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise LinearUnavailableError(str(error)) from error
    if not isinstance(chains, dict):
        raise LinearUnavailableError(
            done.stderr.strip()[-300:] or f"exit {done.returncode}"
        )
    return {str(t): [str(i) for i in chain] for t, chain in chains.items()}


def _json_path(data: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return None
    return data


def _result(check: Item, state: str, reason: str, read_at: str, **extra: Any) -> Item:
    return dict(
        id=check["id"],
        kind=check["kind"],
        covers=check["covers"],
        state=state,
        reason=reason,
        read_at=read_at,
        **extra,
    )


def _check_http(check: Item, fetch: Fetch, read_at: str) -> Item:
    status, body, error = fetch(check["url"], float(check.get("timeout") or 15))
    if status == 0:
        return _result(
            check, "error", f"{check['url']} could not be read: {error}", read_at
        )
    expected = check.get("expect_status") or [200]
    wrong: list[str] = []
    if status not in expected:
        wrong.append(f"answered {status}, expected {'/'.join(map(str, expected))}")
    parsed: Any = None
    if check.get("expect_json"):
        try:
            parsed = json.loads(body)
        except ValueError:
            wrong.append("the answer is not JSON")
    for want in check.get("expect_json") or []:
        if parsed is not None and _json_path(parsed, want["path"]) != want["equals"]:
            wrong.append(
                f"{want['path']} is {_json_path(parsed, want['path'])!r}, expected {want['equals']!r}"
            )
    if not wrong:
        return _result(check, "works", f"answered {status}", read_at)
    details = [
        f"{p}: {_json_path(parsed, p)}"
        for p in check.get("reason_paths") or []
        if parsed is not None and _json_path(parsed, p) not in (None, "", True)
    ]
    plain = check.get("plain_fail") or "the check did not pass"
    return _result(check, "fails", f"{plain} ({'; '.join(wrong + details)})", read_at)


def _check_workflow(check: Item, runner: Runner, now: datetime, read_at: str) -> Item:
    base_query = f"status=completed&per_page=5&branch={check.get('branch') or 'dev'}"
    event = check.get("event")
    path = f"repos/{check['repo']}/actions/workflows/{check['workflow']}/runs"
    code, out, error = runner(
        ["api", f"{path}?{base_query}" + (f"&event={event}" if event else "")]
    )
    if code and "404" in error:
        return _result(
            check,
            "not_built",
            f"workflow {check['workflow']} does not exist in {check['repo']}",
            read_at,
        )
    if code:
        return _result(
            check,
            "error",
            f"workflow runs unread: {error.splitlines()[0] if error else code}",
            read_at,
        )
    try:
        runs = json.loads(out)["workflow_runs"]
    except (ValueError, KeyError, TypeError):
        return _result(
            check, "error", "workflow runs unreadable: not the expected JSON", read_at
        )
    hand_run = False
    if not runs and event:
        # The declared event lists nothing: a hand run (workflow_dispatch) is
        # invisible to the filter, so read the branch's newest run without it.
        code, out, error = runner(["api", f"{path}?{base_query}"])
        if code:
            return _result(
                check,
                "error",
                f"workflow runs unread: {error.splitlines()[0] if error else code}",
                read_at,
            )
        try:
            runs = json.loads(out)["workflow_runs"]
        except (ValueError, KeyError, TypeError):
            return _result(
                check,
                "error",
                "workflow runs unreadable: not the expected JSON",
                read_at,
            )
        hand_run = True
    if not runs:
        return _result(
            check,
            "not_built",
            f"workflow {check['workflow']} has no completed run on the branch",
            read_at,
        )
    run = runs[0]
    try:
        at = datetime.fromisoformat(str(run["created_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return _result(check, "error", "the newest run carries no time", read_at)
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    limit = timedelta(hours=float(check.get("max_age_hours") or 12))
    if now - at > limit:
        return _result(
            check,
            "error",
            f"newest run at {stamp} is older than {check.get('max_age_hours') or 12} hours",
            read_at,
            run_at=stamp,
        )
    if hand_run:
        # Only a failure is a reading; a hand run that passed is not the
        # declared event's run, so it never makes the step work.
        ran = f"{run.get('event') or 'unknown'} run at {stamp}"
        if run.get("conclusion") == "success":
            return _result(
                check,
                "not_built",
                f"workflow {check['workflow']} has no completed {event} run on the branch"
                f" (newest run is a {ran} and passed)",
                read_at,
                run_at=stamp,
            )
        plain = check.get("plain_fail") or "the check did not pass"
        return _result(
            check,
            "fails",
            f"{plain} (no {event} run yet; newest run is a {ran}: {run.get('conclusion')})",
            read_at,
            run_at=stamp,
        )
    if run.get("conclusion") == "success":
        return _result(
            check, "works", f"newest run passed at {stamp}", read_at, run_at=stamp
        )
    plain = check.get("plain_fail") or "the check did not pass"
    return _result(
        check,
        "fails",
        f"{plain} (newest run {run.get('conclusion')} at {stamp})",
        read_at,
        run_at=stamp,
    )


def _check_board(check: Item, probes: dict[str, Any], read_at: str) -> Item:
    if not probes:
        return _result(
            check, "error", "the beta board's probe states were not read", read_at
        )
    probe = probes.get(check["probe"])
    if probe is None:
        return _result(
            check,
            "not_built",
            f"the board has no probe named {check['probe']}",
            read_at,
        )
    state, plain = (
        probe.get("state"),
        check.get("plain_fail") or "the check did not pass",
    )
    last = probe.get("last_ok")
    if state == "green":
        return _result(check, "works", f"green, last passed {last}", read_at)
    if state == "red":
        return _result(check, "fails", f"{plain} (red; last passed {last})", read_at)
    return _result(
        check, "error", f"probe state {state!r} is neither green nor red", read_at
    )


def _step_state(results: list[Item]) -> str:
    if not results:
        return "not_built"
    states = {r["state"] for r in results}
    if "fails" in states:
        return "fails"
    if "error" in states:
        return "error"
    return "not_built" if "not_built" in states else "works"


def read_milestone_date(
    setting: dict[str, Any], ledger: ModelLedgerReading | None
) -> Item:
    """Where the milestone's date lives. A RULING with ``milestone=<key>`` and ``date=YYYY-MM-DD`` is the recorded date.

    A date is never required (RULING 2026-12-06T21:01:36Z, amended): with none recorded the report says what works,
    what does not and what is being done, and states no date.
    """
    source = setting["date_source"]
    if source == "linear_target_date":
        return {
            "source": source,
            "ref": setting.get("date_ref") or setting["blocking_work_ref"],
            "value": "",
            "note": "the target date of that Linear project or milestone is read with the Linear tools; none is required",
        }
    key = setting["milestone_key"]
    if ledger is None:
        return {
            "source": source,
            "ref": key,
            "value": "",
            "error": "rulings unread: the caller gave no ledger reading",
        }
    fault = next(
        (line for line in ledger.out.splitlines() if line.startswith("fault:")), ""
    )
    if ledger.code or fault:
        return {
            "source": source,
            "ref": key,
            "value": "",
            "error": f"rulings unread: {fault or ledger.error.strip() or ledger.code}",
        }
    best: tuple[str, str] | None = None
    for line in ledger.out.splitlines():
        row = LEDGER_ROW_RE.search(line)
        if row is None or f"milestone={key}" not in row[2].split():
            continue
        match = re.search(r"(?:^|[ |])date=(\d{4}-\d{2}-\d{2})\b", " " + row[2])
        if match and (best is None or row[1] >= best[0]):
            best = (row[1], match[1])
    if best is None:
        return {
            "source": source,
            "ref": key,
            "value": "",
            "note": "no date is recorded; the report need not state one",
        }
    return {"source": source, "ref": key, "value": best[1], "ruling": best[0]}


def link_work(
    setting: dict[str, Any],
    request: ModelStandupMilestoneRequest,
    linear: LinearFetch,
    env: dict[str, str],
    errors: list[str],
) -> Item:
    """The merged changes of the window whose ticket sits under the milestone's blocking roots.

    Only that work is the milestone's own; factory work is not the beta, so a standup groups nothing else. Each cited
    ticket is read with its ancestors from Linear; a ticket the read could not answer is counted as not linked.
    """
    roots = [
        r.strip() for r in str(setting["blocking_work_ref"]).split(",") if r.strip()
    ]
    work: Item = {
        "read": False,
        "kind": setting["blocking_work_kind"],
        "roots": roots,
        "merged_total": request.merged_total,
        "linked_changes": 0,
        "linked_tickets": {},
        "unread_tickets": [],
        "error": "",
    }
    tickets = sorted(
        t
        for t, n in request.merged_by_ticket.items()
        if n > 0 and TICKET_ID_RE.fullmatch(t)
    )
    key = env.get(LINEAR_KEY_ENV, "")
    if tickets and not key:
        work["error"] = (
            f"{LINEAR_KEY_ENV} is not set: the merged changes under the milestone's blocking work were not read"
        )
        errors.append(f"milestone work: {work['error']}")
        return work
    linked: dict[str, str] = {}
    unread: list[str] = []
    for start in range(0, len(tickets), LINEAR_CHUNK):
        chunk = tickets[start : start + LINEAR_CHUNK]
        try:
            chains = linear(chunk, env)
        except LinearUnavailableError as error:
            work["error"] = f"Linear did not answer ({error})"
            errors.append(f"milestone work: {work['error']}")
            return work
        for ticket in chunk:
            chain = chains.get(ticket, [])
            hit = next((c for c in chain if c in roots), None)
            if hit:
                linked[ticket] = hit
            elif not chain or len(chain) > ANCESTOR_DEPTH:
                unread.append(ticket)
    work.update(
        read=True,
        linked_tickets=linked,
        unread_tickets=unread,
        linked_changes=sum(request.merged_by_ticket[t] for t in linked),
    )
    if unread:
        errors.append(
            f"milestone work: Linear could not place {', '.join(unread)}; they are not counted as the milestone's"
        )
    return work


def classify_blockers(readings: list[dict[str, Any]], errors: list[str]) -> list[Item]:
    """The live state of each pull request a draft would name under 'Still blocked', from the caller's readings.

    Blocking means: open, and a required check failed, changes were requested, the branch conflicts, or a review is
    requested of someone the reading names. A pending required check is not a blocker; a merged or closed change is
    not. People are named only from the reading (requested reviewers), never guessed. A reading the caller could not
    take is an error entry, and the draft then names nothing about that change.
    """
    out: list[Item] = []
    for reading in readings:
        ref = str(reading.get("ref", ""))
        match = re.fullmatch(r"(?:([\w.-]+)/)?([\w.-]+)#(\d+)", ref)
        if match is None:
            errors.append(f"blocker {ref}: expected owner/repo#number or repo#number")
            continue
        repo, number = match[2], int(match[3])
        source = f"blocker {ORG}/{repo}#{number}"
        if reading.get("refusal"):
            errors.append(
                f"{source}: PR-STATE REFUSED: {reading['refusal']} (no GitHub read is made)"
            )
            continue
        state = str(reading.get("state", ""))
        item: Item = {
            "repo": repo,
            "number": number,
            "url": f"https://github.com/{ORG}/{repo}/pull/{number}",
            "state": state,
            "blocking": False,
            "reason": "",
            "failing_required": [],
            "pending_required": [],
            "named_people": [],
        }
        if state != "OPEN":
            item["reason"] = f"already {state.lower()}; nothing waits on it"
            out.append(item)
            continue
        by_name = {row[0]: row for row in reading.get("rows") or []}
        required = reading.get("required") or []
        item["failing_required"] = sorted(
            n
            for n in required
            if n in by_name and str(by_name[n][2]).upper() in FAILURES
        )
        item["pending_required"] = sorted(
            n
            for n in required
            if n not in by_name
            or str(by_name[n][1]).lower() != "completed"
            or not by_name[n][2]
        )
        review = reading.get("review") or {}
        decision, merge_state = review.get("decision"), review.get("merge_state")
        people = sorted(str(r) for r in review.get("requested") or [])
        if item["failing_required"]:
            item["blocking"] = True
            item["reason"] = (
                f"required checks failing: {', '.join(item['failing_required'])}"
            )
        elif decision == "CHANGES_REQUESTED":
            item["blocking"], item["reason"] = True, "changes were requested"
        elif merge_state == "DIRTY":
            item["blocking"], item["reason"] = (
                True,
                "the branch conflicts with its base",
            )
        elif decision == "REVIEW_REQUIRED" and people:
            item["blocking"] = True
            item["reason"] = f"a review is requested of {', '.join(people)}"
            item["named_people"] = people
        elif item["pending_required"]:
            item["reason"] = (
                f"waiting on automatic checks ({', '.join(item['pending_required'])}); a pending check is not a blocker"
            )
        else:
            item["reason"] = "nothing waits on a person"
        if not review:
            item["reason"] += (
                f" (review state not read: {reading.get('why_review') or 'no reading'})"
            )
        out.append(item)
    return out


def render_lines(
    current: Item, work: Item, blockers: list[Item], p0: Item | None = None
) -> list[str]:
    """The lines of the lead of every report: the P0 list, the milestone, each step of its path, the work linked to it, the blockers."""
    lines: list[str] = render_p0_lines(p0) if p0 is not None else []
    say = lines.append
    if not current.get("configured"):
        say(f"current milestone: SETTING MISSING, {current['problem']}")
        say(
            "  the report cannot lead with a milestone; the checker fails every draft until the setting is declared"
        )
        return lines
    say(
        f"current milestone: {current['name']} ({current['milestone_key']}): {str(current['overall']).upper()}"
    )
    for step in current["steps"]:
        say(f"  step {step['id']} {step['name']}: {step['state']}")
        if step.get("reason"):
            say(f"    {step['reason']}")
        for check in step["checks"]:
            say(f"    {check['state']}: {check['covers']} -- {check['reason']}")
    blocking = current["blocking_work"]
    say(f"  blocking work: {blocking['kind']} {blocking['ref']}")
    date = current["date"]
    say(
        f"  date: {date['value'] or 'none recorded (none is required)'} ({date['source']} {date['ref']})"
        + (f"; {date['note']}" if date.get("note") else "")
        + (f"; ERROR {date['error']}" if date.get("error") else "")
    )
    if work.get("read"):
        say(
            f"  milestone work: {work['linked_changes']} of {work['merged_total']} merged changes sit under the blocking work "
            f"({len(work['linked_tickets'])} tickets); the other changes are not the milestone's and are not grouped"
        )
    else:
        say(
            f"  milestone work: NOT READ, {work.get('error') or 'no merged changes were given'}; no groups can be written"
        )
    for blocker in blockers:
        who = (
            f"; names {', '.join(blocker['named_people'])}"
            if blocker["named_people"]
            else ""
        )
        say(
            f"blocker {blocker['repo']}#{blocker['number']}: "
            f"{'BLOCKING' if blocker['blocking'] else 'not blocking'}, {blocker['state']}, {blocker['reason']}{who}"
        )
    return lines


def unbound_rsd_versions(
    request: ModelStandupMilestoneRequest, now: datetime
) -> list[str]:
    """The RSD version lines of a handler the container did not bind a reader to: unread, never "no row"."""
    return ["rsd versions: unread, no reader is bound"]


def read_p0(
    setting: dict[str, Any] | None,
    env: dict[str, str],
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
) -> Item:
    """The P0 list: from ``setting`` (an overlay file already parsed) when given, else the settings store, then the overlay file.

    Items carry no live state yet; ``with_states`` adds it from the milestone's checks (OMN-27788).
    """
    if setting is not None:
        try:
            document = ModelStandupMilestoneOverlay.model_validate(setting)
        except ValidationError as error:
            return unconfigured(invalid_problem(error))
        return {**p0_of_document(document), "source": "the overlay file given"}
    try:
        document = load_structured_overlay(
            OVERLAY_ID, ModelStandupMilestoneOverlay, env, store=store
        )
    except (NodeOverlayNotFoundError, NodeOverlayError) as error:
        return unconfigured(str(error))
    return {
        **p0_of_document(document),
        "source": "the settings store, else the overlay file",
    }


class HandlerStandupMilestone:
    """The node's one operation: read the milestone setting, its checks, its linked work and its blockers."""

    def __init__(
        self,
        runner: Runner | None = None,
        fetch: Fetch | None = None,
        linear: LinearFetch | None = None,
        ledger: LedgerFetch | None = None,
        rsd_versions: RsdVersions | None = None,
    ) -> None:
        self._runner = runner or gh_runner
        self._fetch = fetch or http_fetch
        self._linear = linear or linear_ancestry
        self._ledger = ledger or ledger_runner
        self._rsd_versions = rsd_versions or unbound_rsd_versions

    def _rulings(
        self, request: ModelStandupMilestoneRequest, setting: dict[str, Any]
    ) -> ModelLedgerReading | None:
        """The ledger reading the caller gave, else the newest RULING rows for the milestone's key from its reader."""
        if request.ledger_rulings is not None or not request.ledger_reader:
            return request.ledger_rulings
        code, out, error = self._ledger(
            list(request.ledger_reader), f"milestone={setting['milestone_key']}"
        )
        return ModelLedgerReading(code=code, out=out, error=error)

    def _read_check(
        self,
        check: Item,
        request: ModelStandupMilestoneRequest,
        now: datetime,
        read_at: str,
    ) -> Item:
        """One check's reading, by its kind: a read-only GET, a workflow's newest run, or a board probe."""
        if check["kind"] == "http":
            return _check_http(check, self._fetch, read_at)
        if check["kind"] == "workflow_run":
            return _check_workflow(check, self._runner, now, read_at)
        return _check_board(check, request.board_probes, read_at)

    def handle(
        self, request: ModelStandupMilestoneRequest
    ) -> ModelStandupMilestoneResult:
        env = dict(request.env)
        now = (
            datetime.fromisoformat(request.now.replace("Z", "+00:00"))
            if request.now
            else datetime.now(UTC)
        )
        read_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        errors: list[str] = []
        blockers = classify_blockers(list(request.pr_readings), errors)
        setting, source, problem = load_milestone_setting(
            Path(request.overlay) if request.overlay else None, env
        )
        if setting is None:
            errors.insert(0, f"MILESTONE SETTING MISSING: {problem}")
            current: Item = {
                "configured": False,
                "problem": problem,
                "overall": "unconfigured",
                "steps": [],
            }
            work: Item = {
                "read": False,
                "error": "the milestone setting is missing",
                "linked_changes": 0,
                "merged_total": request.merged_total,
                "linked_tickets": {},
            }
            p0 = unconfigured(
                f"the milestone setting is missing, so no check can read the P0 items: {problem}"
            )
            errors.insert(1, f"P0 LIST UNREAD: {p0['problem']}")
            return ModelStandupMilestoneResult(
                p0=p0,
                current_milestone=current,
                milestone_work=work,
                blockers=blockers,
                errors=errors,
                lines=[
                    *render_lines(current, work, blockers, p0),
                    *self._rsd_versions(request, now),
                ],
            )
        steps = []
        for step in setting["steps"]:
            results = []
            for check in step.get("checks") or []:
                result = self._read_check(check, request, now, read_at)
                if result["state"] == "error":
                    errors.append(
                        f"milestone step {step['id']}: {check['id']}: {result['reason']}"
                    )
                results.append(result)
            entry: Item = {
                "id": step["id"],
                "name": step["name"],
                "state": _step_state(results),
                "checks": results,
            }
            if not results:
                entry["reason"] = (
                    step.get("not_built") or "no check exists for this step"
                )
            steps.append(entry)
        states = {s["state"] for s in steps}
        overall = (
            "fails"
            if states & {"fails", "not_built"}
            else "unread"
            if "error" in states
            else "works"
        )
        current = {
            "configured": True,
            "source": source,
            "name": setting["name"],
            "summary": setting.get("summary", ""),
            "milestone_key": setting["milestone_key"],
            "overall": overall,
            "steps": steps,
            "blocking_work": {
                "kind": setting["blocking_work_kind"],
                "ref": setting["blocking_work_ref"],
            },
            "date": read_milestone_date(setting, self._rulings(request, setting)),
            "read_at": read_at,
        }
        work = link_work(setting, request, self._linear, env, errors)
        p0_read = read_p0(
            setting if request.overlay or env.get(MILESTONE_OVERLAY_ENV) else None,
            env,
        )
        step_check_ids = {c["id"] for s in steps for c in s["checks"]}
        p0_results = []
        for check in p0_read.get("checks") or []:
            result = self._read_check(check, request, now, read_at)
            if check["id"] in step_check_ids:
                result = _result(
                    check,
                    "error",
                    f"the id {check['id']} is also a check of a milestone step",
                    read_at,
                )
            if result["state"] == "error":
                errors.append(f"P0 check {check['id']}: {result['reason']}")
            p0_results.append(result)
        p0 = with_states(p0_read, steps, p0_results)
        if not p0["configured"]:
            errors.append(f"P0 LIST UNREAD: {p0['problem']}")
        for item in p0["items"]:
            if item["state"] == "error":
                errors.append(f"P0 item {item['id']}: {item['reason']}")
        return ModelStandupMilestoneResult(
            p0=p0,
            current_milestone=current,
            milestone_work=work,
            blockers=blockers,
            errors=errors,
            lines=[
                *render_lines(current, work, blockers, p0),
                *self._rsd_versions(request, now),
            ],
        )
