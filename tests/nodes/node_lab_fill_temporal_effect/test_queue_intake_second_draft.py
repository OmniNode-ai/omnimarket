# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Queue intake holds a line that would open a second draft over its fix-site file (OMN-28003 AC18).

The load runs whole: the gateway's answer is a fake, and the files come from a real clone. Every name is invented.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.scm import scm_cli
from omnimarket.models.model_github_gateway_io import (
    ModelOpenPrFact,
    ModelOpenPrFactsResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-9001"
DRAFT = "omnimarket#41"
SITE = "src/reader.py"


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-1")


def _git(clone: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    return subprocess.run(
        ["git", "-C", str(clone), *who, *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(clone: Path, path: str, text: str) -> str:
    (clone / path).parent.mkdir(parents=True, exist_ok=True)
    (clone / path).write_text(text, encoding="utf-8")
    _git(clone, "add", path)
    _git(clone, "commit", "-qm", path)
    return _git(clone, "rev-parse", "HEAD")


@pytest.fixture
def head(tmp_path: Path) -> str:
    """A clone whose dev holds the fix site, and the head of a draft that changes it."""
    clone = tmp_path / "omnimarket"
    clone.mkdir()
    _git(clone, "init", "-q")
    _commit(clone, SITE, "one\n")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    return _commit(clone, SITE, "two\n")


class _Gateway:
    def __init__(self, *prs: ModelOpenPrFact, truncated: bool = False) -> None:
        self.result = ModelOpenPrFactsResult(
            repo="OmniNode-ai/omnimarket", prs=list(prs), truncated=truncated
        )

    def read(self, repo: str) -> ModelOpenPrFactsResult:
        return self.result


def _draft(head_sha: str, **over: Any) -> ModelOpenPrFact:
    fields: dict[str, Any] = {
        "number": 41,
        "head_ref": "omn-9001-first",
        "head_sha": head_sha,
        "base_ref": "dev",
        "title": f"fix({TICKET}): the reader",
        "draft": True,
    }
    return ModelOpenPrFact(**{**fields, **over})


def _serve(monkeypatch: pytest.MonkeyPatch, gateway: _Gateway) -> None:
    monkeypatch.setattr(
        scm_cli, "gateway_open_prs_source", lambda _opts, _timeout: gateway
    )


def _load(
    root: Path, *, pr: str = "-", cell: str = "own-pr=new", site: str = SITE
) -> dict[str, Any]:
    brief = "\\n".join(
        (
            "Read at: 2026-01-02T03:04:05Z",
            "kind: code",
            cell,
            f"fix-site: omnimarket@dev:{site}",
            "proves: AC1",
            f"ticket-criteria: {TICKET}",
            "> - [ ] AC1: the reader answers -- falsifier: uv run pytest tests/a.py -q",
            "Repair the reader named in the ticket.",
        )
    )
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=600,
    )
    answer, _ = fill.load_text(
        fill.load_queue_config(str(root)),
        queue,
        {"OMNI_HOME": str(root)},
        lambda: datetime.now(UTC),
        "\t".join(("a-line", TICKET, "omnimarket", "lab", pr, brief, "")) + "\n",
    )
    return answer


@pytest.mark.parametrize(
    "cell",
    ["own-pr=new", f"cites-pr={DRAFT}", f"supersedes-pr={DRAFT}"],
)
def test_queue_intake_holds_second_draft_on_same_file(
    tmp_path: Path, head: str, monkeypatch: pytest.MonkeyPatch, cell: str
) -> None:
    _serve(monkeypatch, _Gateway(_draft(head)))

    answer = _load(tmp_path, cell=cell)

    assert answer["stored_names"] == []
    reason = answer["refused"][0]["reason"]
    assert f"SECOND-DRAFT {DRAFT}" in reason
    assert f"continues-pr={DRAFT}" in reason


def test_queue_intake_holds_second_draft_on_same_file_found_in_a_cut_list(
    tmp_path: Path, head: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository with more open changes than the gateway lists still holds on a draft it did list."""
    _serve(monkeypatch, _Gateway(_draft(head), truncated=True))

    answer = _load(tmp_path)

    assert answer["stored_names"] == []
    assert f"SECOND-DRAFT {DRAFT}" in answer["refused"][0]["reason"]


def test_queue_intake_holds_second_draft_on_same_file_but_stores_its_continuation(
    tmp_path: Path, head: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, _Gateway(_draft(head)))

    answer = _load(tmp_path, pr=DRAFT, cell=f"continues-pr={DRAFT}")

    assert answer["stored_names"] == ["a-line"]


@pytest.mark.parametrize(
    ("over", "site"),
    [
        ({}, "src/other.py"),
        ({"draft": False}, SITE),
        ({"title": "fix(OMN-90010): another", "head_ref": "omn-90010-x"}, SITE),
    ],
    ids=["another-file", "not-a-draft", "another-ticket"],
)
def test_queue_intake_holds_second_draft_on_same_file_and_no_other_line(
    tmp_path: Path,
    head: str,
    monkeypatch: pytest.MonkeyPatch,
    over: dict[str, Any],
    site: str,
) -> None:
    _serve(monkeypatch, _Gateway(_draft(head, **over)))

    answer = _load(tmp_path, site=site)

    assert answer["stored_names"] == ["a-line"]


@pytest.mark.parametrize(
    "gateway",
    [_Gateway(truncated=True), _Gateway(_draft("0" * 40))],
    ids=["cut-list", "head-absent"],
)
def test_queue_intake_holds_second_draft_on_same_file_only_on_what_it_read(
    tmp_path: Path,
    head: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    gateway: _Gateway,
) -> None:
    _serve(monkeypatch, gateway)

    answer = _load(tmp_path)

    assert answer["stored_names"] == ["a-line"]
    assert "not all read" in caplog.text
