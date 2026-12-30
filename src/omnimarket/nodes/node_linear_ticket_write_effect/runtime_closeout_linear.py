# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's Linear read and write by command, for a headless session (OMN-26653).

dod-closeout-sweep reached Linear through the interactive ``linear-server`` tool. A headless
``claude -p`` session on a lab host holds no such tool, so the closer found nothing to enumerate
and ended ``BUNDLE_FAILED`` (measured 2026-12-14). These commands give it the same reads and
writes through the nodes that own them, with no interactive tool:

* ``read OMN-n``, ``comment OMN-n --body-file F`` and ``transition OMN-n --state Done`` run a
  typed request through ``node_linear_ticket_write_effect``, which owns the guards, the lane
  identity and the replay record.
* ``enumerate`` lists the team's tickets in the named states through ``node_ticket_query`` (the
  node that replaces the ``list_issues`` tool). That node returns at most ``--limit`` tickets and
  has no cursor, so a full page is a read that may be cut: it exits non-zero and says so, and is
  never printed as a complete list.

Every command prints one JSON value and exits non-zero when the work did not happen: a failed
read or write is never an exit-0 reply the closer reads as done.

Usage::

    cd "$OMNI_HOME/omnimarket" && env -u PYTHONPATH uv run --frozen python -m \\
        omnimarket.nodes.node_linear_ticket_write_effect.runtime_closeout_linear \\
        --workspace "$OMNI_HOME" enumerate
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import click

WRITE_NODE = "node_linear_ticket_write_effect"
QUERY_NODE = "node_ticket_query"
TICKET_ID = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
DEFAULT_STATES = ("In Progress", "In Review", "Backlog")
DEFAULT_LIMIT = 250
DEFAULT_LANE = "dod-closeout-sweep"

NodeRunner = Callable[[str, Path], subprocess.CompletedProcess[str]]


class CloseoutLinearError(RuntimeError):
    """The Linear read or write did not happen; the command exits non-zero."""


def terminal_object(node: str, stdout: str) -> dict[str, Any]:
    """The node's own result: the last JSON object it printed, unwrapped from its receipt.

    A run that printed none, or whose receipt says it did not succeed, is a failed run.
    """
    found: dict[str, Any] | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                found = value
    if found is None:
        raise CloseoutLinearError(f"{node} printed no result object")
    if found.get("status") not in (None, "success"):
        raise CloseoutLinearError(f"{node} receipt status={found.get('status')}")
    inner = found.get("result")
    return inner if isinstance(inner, dict) else found


def run_node(
    node: str, request: Mapping[str, Any], runner: NodeRunner | None
) -> dict[str, Any]:
    """Send one request through ``onex node`` and return its result; raise when it failed."""
    if runner is None:
        raise CloseoutLinearError("no node runner given")
    with tempfile.TemporaryDirectory(prefix="closeout-linear-") as scratch:
        path = Path(scratch) / "request.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        done = runner(node, path)
    if done.returncode != 0:
        raise CloseoutLinearError(
            f"{node} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"
        )
    result = terminal_object(node, done.stdout)
    if result.get("outcome") == "failed":
        raise CloseoutLinearError(
            f"{node} refused: {result.get('reason', 'no reason given')}"
        )
    return result


def _onex_runner(home: str) -> NodeRunner:
    """The default runner: ``onex node`` under the workspace root the caller passed."""
    if not home:
        raise CloseoutLinearError("--workspace is required to run a node")

    def run(node: str, request_file: Path) -> subprocess.CompletedProcess[str]:
        return _onex_node(home, node, request_file)

    return run


def _onex_node(
    home: str, node: str, request_file: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(Path(home) / "omnibase_infra/scripts/onex"),
            "node",
            node,
            "--input",
            str(request_file),
            "--output",
            "receipt",
            "--state-root",
            str(Path(home) / ".onex_state"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )


def build_request(
    operation: str, ticket: str, lane: str, *, body: str = "", state: str = ""
) -> dict[str, Any]:
    """The typed ``ModelTicketWriteRequest`` for one operation, replay-keyed by its content."""
    if not TICKET_ID.match(ticket):
        raise CloseoutLinearError(f"{ticket!r} is not a ticket id")
    if operation == "comment" and not body.strip():
        raise CloseoutLinearError("comment needs a non-empty body")
    if operation == "transition" and not state.strip():
        raise CloseoutLinearError("transition needs a state name")
    digest = hashlib.sha256(
        f"{operation}|{ticket}|{body}|{state}".encode()
    ).hexdigest()[:16]
    request: dict[str, Any] = {
        "operation": operation,
        "ticket_id": ticket,
        "correlation_id": str(uuid4()),
        "idempotency_key": f"{lane}-{operation}-{ticket}-{digest}",
        "requested_by_lane": lane,
    }
    if body:
        request["body"] = body
    if state:
        request["state"] = state
    return request


def enumerate_open(
    team: str,
    states: tuple[str, ...] = DEFAULT_STATES,
    limit: int = DEFAULT_LIMIT,
    runner: NodeRunner | None = None,
) -> list[dict[str, Any]]:
    """Every ticket of the team in each named state, each ticket once.

    ``node_ticket_query`` has no cursor: a state that returns ``limit`` tickets may hold more,
    so it is an error, never a short list.
    """
    rows: dict[str, dict[str, Any]] = {}
    for state in states:
        result = run_node(
            QUERY_NODE,
            {"filters": {"team": team, "state": state}, "limit": limit},
            runner,
        )
        issues = result.get("issues")
        if not isinstance(issues, list):
            raise CloseoutLinearError(f"{QUERY_NODE} returned no issues list")
        if len(issues) >= limit:
            raise CloseoutLinearError(
                f"{QUERY_NODE} returned {len(issues)} {state} tickets, its limit: "
                "the read may be cut and the node has no cursor"
            )
        for issue in issues:
            ident = str(issue.get("identifier") or "")
            if ident and ident not in rows:
                rows[ident] = {
                    "id": ident,
                    "state": str(issue.get("state") or state),
                    "sources": ["backlog" if state == "Backlog" else "started"],
                    "title": str(issue.get("title") or ""),
                }
    return list(rows.values())


def main(argv: list[str] | None = None, *, runner: NodeRunner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace",
        default="",
        help="workspace root holding the onex executable (the caller passes its own)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    enum = sub.add_parser("enumerate")
    enum.add_argument("--team", default="Omninode")
    enum.add_argument("--state", action="append", dest="states")
    enum.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    for name in ("read", "comment", "transition"):
        item = sub.add_parser(name)
        item.add_argument("ticket")
        item.add_argument("--lane", default=DEFAULT_LANE)
    sub.choices["comment"].add_argument("--body-file", required=True, type=Path)
    sub.choices["transition"].add_argument("--state", required=True)
    args = parser.parse_args(argv)
    try:
        runner = runner or _onex_runner(args.workspace)
        if args.command == "enumerate":
            states = tuple(args.states) if args.states else DEFAULT_STATES
            rows = enumerate_open(args.team, states, args.limit, runner)
            click.echo(json.dumps(rows))
            return 0
        body = (
            args.body_file.read_text(encoding="utf-8")
            if args.command == "comment"
            else ""
        )
        state = args.state if args.command == "transition" else ""
        request = build_request(
            args.command, args.ticket, args.lane, body=body, state=state
        )
        click.echo(json.dumps(run_node(WRITE_NODE, request, runner)))
        return 0
    except (CloseoutLinearError, OSError, ValueError) as exc:
        click.echo(f"closeout linear {args.command}: FAILED: {exc}", err=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
