# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick [--probe]`` (OMN-27013).

The host installer's tick form of the lane PR opener. One pass reads the last 48 hours of ledger rows
through the ledger reader node (never the ledger file) and picks the rows that name a branch with no pull
request: TERMINAL rows with ``outcome=needs-pr-open`` or ``pr-state=unknown`` and MSG rows with
``needs=pr-open``, each with ``repo=`` and ``branch=`` cells, or ``unknown-repo=`` and
``unknown-branch=`` (comma-joined) cells. A row with no readable ``body=`` file is opened with a body the
tick writes under its state directory. A row whose repo and branch already
have a PR in any state, or whose body file is unreadable on this host, is answered and skipped; every other
row goes to ``HandlerLanePrOpen``. Each row is answered once: an ACK (opened, already open, skipped) or a
FRICTION row (the opener refused or failed, with its output, so a PR-DUPLICATE-REFUSED names the overlapping
PRs once). A row already answered by this tick's lane is not answered again.

A pass spends the contract's ``pass_budget``, below the unit's run limit (OMN-28069): requests are taken oldest
first, a request the pass has no time for is left unanswered for the next one, and ``last-run.json`` under the
state directory records the requests handled and deferred and the wall time of each ``onex scm`` call.

``--probe`` makes the same rows read and prints ``PROBE ok`` only when it answers (exit 1 when it is unreadable); it writes nothing.
``--omni-home`` and ``--state-dir`` are the installer's tick arguments. Exit codes: 0 the pass ran,
1 a read or an append failed, 3 a deployment fact (the host name or the bus append command) is missing.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import shlex
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.declared_repositories import UndeclaredRepositoryError
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.ledger_append_via_node import append_row_via_bus
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_via_node
from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_lane_pr_open_effect.handlers.handler_lane_pr_open import (
    HandlerLanePrOpen,
    row_cells,
)
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenPassBudget,
    ModelLanePrOpenReceipt,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
    ModelScmCall,
)
from omnimarket.nodes.node_lane_pr_open_effect.protocols import ProtocolPrOpener
from omnimarket.nodes.node_lane_pr_open_effect.protocols.onex_scm_pr_opener import (
    OnexScmPrOpener,
    scm_argv,
)

TICK_LANE = "lane-pr-open-tick"
WINDOW_HOURS = 168
#: The ticket that owns the tick; a FRICTION row names an existing ticket and a cost.
OWNER_TICKET = "OMN-27013"
#: The append identity of this host; never the name the rows read is made under.
LEDGER_READER_ENV = "ONEX_LEDGER_HOST_NAME"
#: The reader the work ledger reader node's overlay names in ``moved_readers`` for this tick.
LEDGER_READER = "lane-pr-open"
BUS_APPEND_COMMAND_ENV = "ONEX_LEDGER_BUS_APPEND_COMMAND"
_SEPARATOR = " | "
_ANSWERED = (EnumLanePrOpenOutcome.OPENED, EnumLanePrOpenOutcome.ALREADY_OPEN)


@dataclass(frozen=True)
class TickReport:
    opened: int
    skipped: int
    failed: int
    requests_handled: int = 0
    requests_deferred: int = 0


class PassBudgetSpentError(subprocess.SubprocessError):
    """An ``onex scm`` call was asked for after the pass budget ran out."""


class PassClock:
    """One pass's time budget; ``run_scm`` is ``subprocess.run`` cut to it and timed."""

    def __init__(self, budget: ModelLanePrOpenPassBudget) -> None:
        self.budget = budget
        self.calls: list[ModelScmCall] = []
        self._started = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def remaining(self) -> float:
        return self.budget.budget_s - self.elapsed()

    def can_start_request(self) -> bool:
        return self.remaining() >= self.budget.request_reserve_s

    def run_scm(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        remaining = self.remaining()
        if remaining <= 0:
            raise PassBudgetSpentError("the pass budget is spent")
        kwargs["timeout"] = min(self.budget.scm_call_timeout_s, remaining)
        at = argv.index("scm")
        began, outcome = time.monotonic(), "error"
        try:
            done: subprocess.CompletedProcess[str] = subprocess.run(argv, **kwargs)
            outcome = "ok" if done.returncode == 0 else f"rc={done.returncode}"
            return done
        except subprocess.TimeoutExpired:
            outcome = "timeout"
            raise
        finally:
            self.calls.append(
                ModelScmCall(
                    verb=argv[at + 1],
                    repo=argv[at + 2],
                    wall_s=round(time.monotonic() - began, 3),
                    outcome=outcome,
                )
            )


def _load_settled(path: Path) -> set[str]:
    """The targets an earlier, deferred pass already saw a PR for."""
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (FileNotFoundError, ValueError):
        return set()


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def _row_id(raw: str, kind: str, cells: Mapping[str, str]) -> str:
    """The id an answer's ``re=`` names: a MSG's own id, else ``<timestamp>-<lane>``."""
    if cells.get("id"):
        return cells["id"]
    stamp = raw.split(_SEPARATOR, 1)[0].strip()
    return f"{stamp}-{cells.get('lane') or cells.get('from', kind)}"


def _wants_pr(kind: str, cells: Mapping[str, str]) -> bool:
    if kind == "TERMINAL":
        return (
            cells.get("outcome") == "needs-pr-open"
            or cells.get("pr-state") == "unknown"
        )
    return kind == "MSG" and cells.get("needs") == "pr-open"


def _as_msg(raw: str, kind: str, cells: Mapping[str, str]) -> str:
    """The row as the handler reads it: a needs=pr-open MSG with the asking lane, repo, branch, body and ticket cells.

    Always built from ``cells``: the tick puts one repository, one branch and a body this host can read there, and a MSG
    passed on as it came lost all three, so a body file of another host refused the row (OMN-27013).
    """
    parts = ["needs=pr-open", f"from={cells.get('lane') or cells.get('from', '')}"] + [
        f"{key}={cells[key]}"
        for key in ("repo", "branch", "body", "ticket", "base", "title")
        if cells.get(key)
    ]
    stamp = raw.split(_SEPARATOR, 1)[0].strip()
    return _SEPARATOR.join([stamp, "MSG", *parts, "from the lane closeout"])


def _answer_lane(re_id: str) -> str:
    """The ``from=`` of the answer to ``re_id``: the tick's lane and a digest of the request answered.

    The ledger host takes an id only as ``<row stamp>-<from cell>`` and refuses a second row with an id it holds, and one
    pass answers many requests under one stamp (OMN-28072), so the digest that keeps ids apart goes in ``from=``. Every
    reader that needs the tick's own answers matches the ``lane-pr-open-tick`` prefix.
    """
    digest = hashlib.sha256(re_id.encode("utf-8")).hexdigest()[:8]
    return f"{TICK_LANE}-{digest}"


def _answer_id(stamp: str, re_id: str) -> str:
    """The id of the answer to ``re_id``; the same stamp and request always yield the same id."""
    return f"{stamp}-{_answer_lane(re_id)}"


def _one_line(text: str) -> str:
    """``text`` on one line with no cell separator: the ledger host refuses an unindented second line."""
    return " ".join(text.split()).replace("|", "/")


def _reported(text: str) -> str:
    """Another program's words in double quotes, so the ledger grammar does not read them as this row's own."""
    words = _one_line(text).replace('"', "'")
    return f'"{words}"'


def _answer_row(
    *,
    now: datetime,
    re_id: str,
    to: str,
    cells: Mapping[str, str],
    result: ModelLanePrOpenResult | None,
    note: str,
) -> str:
    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    subject = f"{cells.get('repo', '')}#{cells.get('branch', '')}"
    detail = " ".join(note.split())[:300]
    if result is not None and result.outcome in _ANSWERED:
        return _SEPARATOR.join([
            stamp, "ACK", f"from={_answer_lane(re_id)}", f"id={_answer_id(stamp, re_id)}", f"to={to}",
            f"re={re_id}", f"ticket={OWNER_TICKET}", f"{subject}: {result.outcome.value}",
        ])  # fmt: skip
    if result is None:
        return _SEPARATOR.join([
            stamp, "ACK", f"from={_answer_lane(re_id)}", f"id={_answer_id(stamp, re_id)}", f"to={to}",
            f"re={re_id}", f"ticket={OWNER_TICKET}", f"{subject}: skipped, {detail}",
        ])  # fmt: skip
    return _SEPARATOR.join([
        stamp, "FRICTION", f"lane={TICK_LANE}", f"existing={OWNER_TICKET}",
        "cost=~0.01 lane-hours of a lane that must be re-dispatched", f"re={re_id}", f"to={to}",
        f"{subject}: {result.outcome.value}: {_reported(result.detail or detail)}",
    ])  # fmt: skip


def _listing_failure_row(now: datetime, repo: str, detail: str) -> str:
    """The row that records one repository's failed pr-list; it names no ``re=``, so the next tick tries that row again."""
    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return _SEPARATOR.join([
        stamp, "FRICTION", f"lane={TICK_LANE}", f"existing={OWNER_TICKET}",
        "cost=~0.01 lane-hours of a lane that must be re-dispatched", f"repo={repo}",
        f"pr-list failed for {repo}: {_reported(detail)}",
    ])  # fmt: skip


def _free_text(raw: str) -> str:
    """The row's free text: the parts after the k=v cells."""
    parts = raw.strip().split(_SEPARATOR)[2:]
    for index, part in enumerate(parts):
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_-]*=", part):
            return _SEPARATOR.join(parts[index:])
    return ""


def _split_cell(value: str) -> list[str]:
    """The comma-joined entries of one cell, trimmed, empty ones dropped."""
    return [part.strip() for part in value.split(",") if part.strip()]


def _targets(cells: Mapping[str, str]) -> list[tuple[str, str]]:
    """The (repo, branch) pairs a row names: its repo and branch cells, else the unknown-* cells.

    Either pair of cells may join several entries with commas (a closeout that left one branch in two repositories
    names both repositories in one cell). Each repository is one target, so ``onex scm`` is asked about one
    OWNER/REPO at a time (OMN-28098). Equal counts pair by position; one branch goes to every repository; several
    branches in one repository stay with the first repository.
    """
    if cells.get("repo") and cells.get("branch"):
        repos, branches = _split_cell(cells["repo"]), _split_cell(cells["branch"])
    else:
        repos = _split_cell(cells.get("unknown-repo", ""))
        branches = _split_cell(cells.get("unknown-branch", ""))
    if not branches or not repos:
        return []
    if len(repos) == len(branches):
        return list(zip(repos, branches, strict=True))
    if len(branches) == 1:
        return [(repo, branches[0]) for repo in repos]
    return [(repos[0], branch) for branch in branches]


def _generated_body(
    state_dir: Path, raw: str, cells: Mapping[str, str], repo: str, branch: str
) -> Path:
    """Write the body the tick opens with when the row names none or its file is unreadable here."""
    directory = state_dir / "bodies"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (re.sub(r"[^A-Za-z0-9._-]", "_", f"{repo}-{branch}") + ".md")
    path.write_text(
        "\n".join([
            f"Ticket: {cells.get('ticket', '')}",
            f"Lane: {cells.get('lane') or cells.get('from', '')}",
            f"Branch: {branch}",
            "",
            _free_text(raw),
            "",
            "opened by the pr-open tick",
            "",
        ])
    )  # fmt: skip
    return path


def run_tick(
    *,
    rows: Sequence[str],
    pr_exists: Callable[[str, str], bool],
    open_pr: Callable[[str], ModelLanePrOpenResult],
    append: Callable[[str], str],
    now: datetime,
    state_dir: Path,
    can_start_request: Callable[[], bool] = lambda: True,
) -> TickReport:
    """One pass over ``rows``; ``append`` returns an error text, empty when the row landed."""
    answered: set[str] = set()
    for raw in rows:
        kind, cells = row_cells(raw)
        if kind in ("ACK", "FRICTION") and TICK_LANE in raw and cells.get("re"):
            answered.add(cells["re"])
    opened = skipped = failed = handled = deferred = 0
    settled_path = state_dir / "deferred-targets.json"
    settled = _load_settled(settled_path)
    seen: set[tuple[str, str]] = set()
    unlisted: dict[str, str] = {}
    # Oldest first, so a request left by one pass is ahead of every newer one in the next.
    for raw in sorted(rows, key=lambda row: row.split(_SEPARATOR, 1)[0]):
        kind, cells = row_cells(raw)
        if not _wants_pr(kind, cells):
            continue
        re_id = _row_id(raw, kind, cells)
        if re_id in answered:
            continue
        named = _targets(cells)
        targets = [t for t in named if t not in seen]
        if named and not targets:
            continue
        if not can_start_request():
            deferred += 1
            continue
        seen.update(targets)
        to = cells.get("lane") or cells.get("from", "orchestrator")
        results: list[ModelLanePrOpenResult] = []
        note = "" if named else "the row names no repo or branch"
        done_targets: list[str] = []
        cut = ""
        for repo, branch in targets:
            if repo in unlisted:
                continue
            key = f"{repo}#{branch}"
            try:
                exists = key in settled or pr_exists(repo, branch)
            except (subprocess.TimeoutExpired, PassBudgetSpentError) as exc:
                cut = str(exc)
                break
            except UndeclaredRepositoryError as exc:
                results.append(
                    ModelLanePrOpenResult(
                        outcome=EnumLanePrOpenOutcome.REFUSED,
                        repo=repo,
                        branch=branch,
                        detail=str(exc),
                    )
                )
                continue
            except RuntimeError as exc:
                unlisted[repo] = " ".join(str(exc).split())[:300]
                if append(_listing_failure_row(now, repo, unlisted[repo])):
                    failed += 1
                failed += 1
                continue
            if exists:
                done_targets.append(key)
                note = "a PR for this repo and branch exists already"
                continue
            body = cells.get("body", "")
            if not (body and Path(body).is_file()):
                body = str(_generated_body(state_dir, raw, cells, repo, branch))
            one = {**cells, "repo": repo, "branch": branch, "body": body}
            try:
                results.append(open_pr(_as_msg(raw, kind, one)))
            except (subprocess.TimeoutExpired, PassBudgetSpentError) as exc:
                cut = str(exc)
                break
            if results[-1].outcome in _ANSWERED:
                done_targets.append(key)
        if cut:
            # No answer: the request stays for the next pass, which skips the targets already settled.
            deferred += 1
            opened += sum(r.outcome == EnumLanePrOpenOutcome.OPENED for r in results)
            if done_targets:
                settled.update(done_targets)
                _write_atomically(settled_path, json.dumps(sorted(settled)))
            sys.stderr.write(f"{re_id} left to the next pass: {_one_line(cut)}\n")
            continue
        if not results and any(repo in unlisted for repo, _ in targets):
            continue  # unanswered: the next tick lists that repository again
        # One answer per row: the first refusal or failure speaks for it, else the first result.
        bad = next((r for r in results if r.outcome not in _ANSWERED), None)
        result = bad or (results[0] if results else None)
        for r in results:
            if r.outcome == EnumLanePrOpenOutcome.OPENED:
                opened += 1
            elif r.outcome == EnumLanePrOpenOutcome.ALREADY_OPEN:
                skipped += 1
            else:
                failed += 1
        if result is None:
            skipped += 1
        subject = {**cells}
        if targets:
            subject["repo"] = targets[0][0]
            subject["branch"] = ",".join(b for _, b in targets)
        error = append(
            _answer_row(
                now=now, re_id=re_id, to=to, cells=subject, result=result, note=note
            )
        )
        if error:
            sys.stderr.write(f"answer to {re_id} not appended: {error}\n")
            failed += 1
        else:
            handled += 1
    return TickReport(
        opened=opened,
        skipped=skipped,
        failed=failed,
        requests_handled=handled,
        requests_deferred=deferred,
    )


def _append_environ(environ: Mapping[str, str]) -> Mapping[str, str]:
    """``environ`` with a bus append command that names the ``append`` subcommand.

    A host unit's command carries it. A CronJob's single-program command forwards only what follows its first
    argument, so without the word it drops ``--lane`` and every answer is refused (OMN-27013).
    """
    command = environ[BUS_APPEND_COMMAND_ENV]
    if "append" in shlex.split(command):
        return environ
    return {**environ, BUS_APPEND_COMMAND_ENV: f"{command} append"}


def scm_pr_exists(
    repo: str,
    branch: str,
    onex: Sequence[str] = ("onex",),
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> bool:
    """True when ``onex scm`` lists a PR (open) or a merged head for the branch; an unread answer raises."""
    for verb, extra in (
        ("pr-list", ["--limit", "300"]),
        ("pr-heads", ["--branch", branch]),
    ):
        done = (run or subprocess.run)(
            scm_argv(onex, verb, repo, "dev", *extra),
            capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        if done.returncode != 0:
            raise RuntimeError(f"{verb} rc={done.returncode}: {done.stderr[-300:]}")
        line = next(
            (ln for ln in reversed(done.stdout.splitlines()) if ln.startswith("{")), ""
        )
        if f'"{branch}"' in line and branch in json.dumps(
            json.loads(line).get("result", {})
        ):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lane-pr-open-tick", description=__doc__)
    parser.add_argument("--omni-home", default="")
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    environ = dict(process_environment())
    host = environ.get(LEDGER_READER_ENV, "").strip()
    if not args.probe and (
        not host or not environ.get(BUS_APPEND_COMMAND_ENV, "").strip()
    ):
        sys.stderr.write(
            f"{LEDGER_READER_ENV} and {BUS_APPEND_COMMAND_ENV} must be set\n"
        )
        return 3
    clock = PassClock(
        ModelLanePrOpenPassBudget.model_validate(
            load_packaged_contract_section("node_lane_pr_open_effect", "pass_budget")
        )
    )
    ran_at = datetime.now(UTC).isoformat()
    state_dir = Path(args.state_dir or ".")

    def write_receipt(report: TickReport) -> None:
        receipt = ModelLanePrOpenReceipt(
            ran_at=ran_at,
            budget_s=clock.budget.budget_s,
            elapsed_s=round(clock.elapsed(), 3),
            scm_calls=tuple(clock.calls),
            **report.__dict__,
        )
        _write_atomically(state_dir / "last-run.json", receipt.model_dump_json())

    try:
        rows = read_ledger_rows_via_node(
            LEDGER_READER, WINDOW_HOURS, timeout_s=clock.budget.budget_s
        )
    except LedgerRowsUnreadableError as exc:
        sys.stderr.write(f"ledger rows unreadable: {exc}\n")
        if not args.probe:
            write_receipt(TickReport(opened=0, skipped=0, failed=1))
        return 1
    if args.probe:
        sys.stdout.write("PROBE ok\n")
        return 0
    container = ModelONEXContainer()
    # The protocol is the container's lookup key; it is never instantiated.
    key: type[Any] = ProtocolPrOpener
    if container.get_service_optional(key) is None:
        # The handler resolves its opener from the container: register the one whose calls the pass times and cuts.
        asyncio.run(
            container.service_registry.register_instance(
                key, OnexScmPrOpener(run=clock.run_scm)
            )
        )
    handler = HandlerLanePrOpen(container)
    append_environ = _append_environ(environ)

    def append(row: str) -> str:
        ok, message = append_row_via_bus(
            row, lane=TICK_LANE, request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"onex:{TICK_LANE}:{row}"),
            command_env=BUS_APPEND_COMMAND_ENV, environ=append_environ,
            timeout_s=clock.budget.append_timeout_s,
        )  # fmt: skip
        return "" if ok else message

    report = run_tick(
        rows=rows,
        pr_exists=lambda repo, branch: scm_pr_exists(repo, branch, run=clock.run_scm),
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=append,
        now=datetime.now(UTC),
        state_dir=state_dir,
        can_start_request=clock.can_start_request,
    )
    write_receipt(report)
    sys.stdout.write(json.dumps(report.__dict__) + "\n")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
