# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's Linear read and write by command works with no interactive tool (OMN-26653).

Exemplar: the closer's other runtime tests here, which inject their reader.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_linear_ticket_write_effect import (
    runtime_closeout_linear as cl,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _no_lane_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_LANE", raising=False)


def _runner(
    stdout: str, returncode: int = 0, seen: list[dict[str, Any]] | None = None
) -> Callable[[str, Path], subprocess.CompletedProcess[str]]:
    def run(_node: str, path: Path) -> subprocess.CompletedProcess[str]:
        if seen is not None:
            seen.append(json.loads(path.read_text()))
        return subprocess.CompletedProcess(
            [], returncode, stdout, "boom" if returncode else ""
        )

    return run


def _query_runner(
    by_state: dict[str, list[dict[str, Any]]], seen: list[dict[str, Any]]
) -> Callable[[str, Path], subprocess.CompletedProcess[str]]:
    def run(node: str, path: Path) -> subprocess.CompletedProcess[str]:
        request = json.loads(path.read_text())
        seen.append({"node": node, **request})
        issues = by_state[request["filters"]["state"]]
        out = json.dumps({"status": "success", "result": {"issues": issues}})
        return subprocess.CompletedProcess([], 0, out, "")

    return run


def _issue(ident: str, state: str) -> dict[str, Any]:
    return {"identifier": ident, "title": "t", "state": state}


def test_enumerate_queries_each_state_and_counts_each_ticket_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[dict[str, Any]] = []
    runner = _query_runner(
        {
            "In Progress": [_issue("OMN-1", "In Progress")],
            "In Review": [],
            "Backlog": [_issue("OMN-2", "Backlog"), _issue("OMN-1", "Backlog")],
        },
        seen,
    )
    assert cl.main(["enumerate"], runner=runner) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [s["node"] for s in seen] == ["node_ticket_query"] * 3
    assert [(r["id"], r["sources"]) for r in rows] == [
        ("OMN-1", ["started"]),
        ("OMN-2", ["backlog"]),
    ]


def test_enumerate_refuses_a_full_page_it_cannot_prove_complete(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A read at the node's limit may be cut and has no cursor: non-zero, never a short list."""
    seen: list[dict[str, Any]] = []
    full = [_issue(f"OMN-{n}", "Backlog") for n in range(3)]
    runner = _query_runner({"Backlog": full}, seen)
    assert (
        cl.main(["enumerate", "--state", "Backlog", "--limit", "3"], runner=runner) == 1
    )
    captured = capsys.readouterr()
    assert "no cursor" in captured.err
    assert captured.out == ""
    # Positive control: one fewer ticket than the limit is a complete read.
    runner = _query_runner({"Backlog": full[:2]}, seen)
    assert (
        cl.main(["enumerate", "--state", "Backlog", "--limit", "3"], runner=runner) == 0
    )


def test_comment_sends_the_typed_write_request_and_prints_the_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = tmp_path / "body.md"
    body.write_text("actor: dod-closeout-sweep (sonnet)\nclosed")
    seen: list[dict[str, Any]] = []
    out = '{"outcome": "completed", "operation": "comment"}'
    assert (
        cl.main(
            ["comment", "OMN-5", "--body-file", str(body)],
            runner=_runner(out, seen=seen),
        )
        == 0
    )
    request = seen[0]
    assert (request["operation"], request["ticket_id"], request["body"]) == (
        "comment",
        "OMN-5",
        "actor: dod-closeout-sweep (sonnet)\nclosed",
    )
    assert request["idempotency_key"].startswith("dod-closeout-sweep-comment-OMN-5-")
    assert json.loads(capsys.readouterr().out)["outcome"] == "completed"


def test_transition_names_the_state(capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[dict[str, Any]] = []
    out = '{"outcome": "completed"}'
    assert (
        cl.main(
            ["transition", "OMN-5", "--state", "Done"], runner=_runner(out, seen=seen)
        )
        == 0
    )
    assert (seen[0]["operation"], seen[0]["state"]) == ("transition", "Done")


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [
        ('{"outcome": "failed", "reason": "guard refused"}', 0),
        ("no object here", 0),
        ('{"outcome": "completed"}', 1),
    ],
    ids=["typed-refusal-exit-zero", "no-result-object", "node-exit-nonzero"],
)
def test_a_write_that_did_not_happen_exits_non_zero(
    stdout: str, returncode: int, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cl.main(
        ["transition", "OMN-5", "--state", "Done"], runner=_runner(stdout, returncode)
    )
    assert code == 1
    assert "FAILED" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["omn-5", "5", "OMN-5; rm", ""])
def test_a_malformed_ticket_id_is_refused_before_any_node_call(bad: str) -> None:
    with pytest.raises(cl.CloseoutLinearError):
        cl.build_request("read", bad, "lane")
