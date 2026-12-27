# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 (OMN-19331): for a changed contract, the readers outside its node are listed as a report.

The shadow check lists, for each contract a pull request changes, the lines outside the contract's
node that name the node or one of its topics: in the pull request's own tree, and in the files the
other open pull requests of the repository change. The report changes no verdict and holds no merge.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.models.model_code_graph import (
    EnumShadowOutcome,
    ModelContractReader,
    ModelShadowCommand,
    ModelShadowPullRequest,
    ModelShadowResult,
    ModelShadowVerdict,
)
from omnimarket.nodes.node_code_graph_effect.adapters.pull_request_sources import (
    InMemoryPullRequestSource,
)
from omnimarket.nodes.node_code_graph_effect.adapters.repo_sources import (
    GitRepoSource,
    InMemoryRepoSource,
)
from omnimarket.nodes.node_code_graph_effect.handlers.shadow_check import (
    CodeGraphShadowCheck,
    load_shadow_topics,
    shadow_events_of,
)
from tests.nodes.node_code_graph_effect.code_graph_support import (
    APP,
    CORE,
    HOST,
    REF,
    RUN_AT,
    _git,
    commit,
    make_clone,
    overlay,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.example.a-done.v1"
CONTRACT = "src/example_app/nodes/node_a/contract.yaml"
NODE_B = "src/example_app/nodes/node_b/contract.yaml"


def _contract(topic: str, extra: str = "") -> str:
    return APP[CONTRACT] + f"publish_topics:\n  - {topic}\n{extra}"


BASE: dict[str, str] = {
    **APP,
    CONTRACT: _contract(TOPIC),
    # Line 3 names node_a's topic.
    NODE_B: f"name: node_b\nsubscribe_topics:\n  - {TOPIC}\n",
    # Line 1 names the node; line 2 names another node whose name only starts the same.
    "src/example_app/reader.py": (
        "from example_app.nodes.node_a import handler\nOTHER = 'node_a_two'\n"
    ),
}
CHANGE = {CONTRACT: _contract(TOPIC, "description: changed\n")}
# A second open pull request that adds a reader on line 3.
LATE = {"src/example_app/late_reader.py": f'"""Late."""\n\nTOPIC = "{TOPIC}"\n'}
CHANGE_SHA = "1" * 40
LATE_SHA = "2" * 40
MISSING_SHA = "9" * 40


def _pull(number: int, sha: str) -> ModelShadowPullRequest:
    return ModelShadowPullRequest(
        repo="example_app",
        number=number,
        base_ref=REF,
        head_ref=f"pr-{number}",
        head_sha=sha,
    )


def _source(heads: Mapping[str, Mapping[str, str]]) -> InMemoryRepoSource:
    refs: dict[str, tuple[str, Mapping[str, str]]] = {REF: ("a" * 40, BASE)}
    for sha, files in heads.items():
        refs[sha] = (sha, {**BASE, **files})
    return InMemoryRepoSource(
        {"example_core": {REF: ("c" * 40, CORE)}, "example_app": refs}
    )


def _run(
    source: InMemoryRepoSource | GitRepoSource, *pulls: ModelShadowPullRequest
) -> ModelShadowResult:
    handler = CodeGraphShadowCheck(
        overlay=overlay(),
        host=HOST,
        source=source,
        pull_requests=InMemoryPullRequestSource(pulls),
        appender=None,
        clock=lambda: RUN_AT,
    )
    return handler.handle(ModelShadowCommand(correlation_id="readers-1", write=False))


def _verdict(result: ModelShadowResult, number: int) -> ModelShadowVerdict:
    return next(v for v in result.verdicts if v.number == number)


def _places(readers: tuple[ModelContractReader, ...]) -> list[tuple[int, str, int]]:
    return [(r.pull_request, r.path, r.line) for r in readers]


def _two_pulls() -> ModelShadowResult:
    return _run(
        _source({CHANGE_SHA: CHANGE, LATE_SHA: LATE}),
        _pull(21, CHANGE_SHA),
        _pull(22, LATE_SHA),
    )


def test_readers_in_the_change_are_listed_with_file_and_line() -> None:
    (report,) = _verdict(_two_pulls(), 21).outside_readers

    assert report.contract == CONTRACT
    assert _places(report.in_change) == [
        (21, "pyproject.toml", 4),
        (21, NODE_B, 3),
        (21, "src/example_app/reader.py", 1),
    ]
    assert [r.names for r in report.in_change] == ["node_a", TOPIC, "node_a"]


def test_readers_in_other_open_pull_requests_are_listed_with_file_and_line() -> None:
    (report,) = _verdict(_two_pulls(), 21).outside_readers

    assert _places(report.in_other_pull_requests) == [
        (22, "src/example_app/late_reader.py", 3)
    ]
    assert report.unread == ()


def test_a_pull_request_that_changes_no_contract_has_no_report() -> None:
    verdict = _verdict(_two_pulls(), 22)

    assert verdict.outside_readers == ()
    assert verdict.readers_unread == ""


def test_readers_of_a_topic_the_change_removes_are_still_listed() -> None:
    removed = {CONTRACT: _contract("onex.evt.example.a-done.v2")}
    result = _run(_source({CHANGE_SHA: removed}), _pull(21, CHANGE_SHA))
    (report,) = _verdict(result, 21).outside_readers

    assert (21, NODE_B, 3) in _places(report.in_change)


def test_the_report_refuses_nothing() -> None:
    result = _two_pulls()

    assert result.status == "completed"
    assert result.holds_merge is False
    assert _verdict(result, 21).outcome is EnumShadowOutcome.WOULD_PASS


def test_an_unreadable_other_pull_request_is_named_and_not_read_as_empty() -> None:
    result = _run(
        _source({CHANGE_SHA: CHANGE}),
        _pull(21, CHANGE_SHA),
        _pull(23, MISSING_SHA),
    )
    (report,) = _verdict(result, 21).outside_readers

    assert report.in_other_pull_requests == ()
    assert [entry.split(":")[0] for entry in report.unread] == ["#23"]
    assert _verdict(result, 21).outcome is EnumShadowOutcome.WOULD_PASS


def test_the_report_is_carried_on_the_pull_request_event() -> None:
    events = shadow_events_of(_two_pulls(), load_shadow_topics())
    bodies = {body.get("number"): body for _, body in events}

    (report,) = bodies[21]["outside_readers"]
    assert report["contract"] == CONTRACT
    assert report["in_other_pull_requests"][0]["line"] == 3


def test_a_stale_branch_is_judged_from_its_merge_base(tmp_path: Path) -> None:
    make_clone(tmp_path, "example_core", CORE)
    make_clone(tmp_path, "example_app", BASE)
    app = tmp_path / "example_app"
    _git(app, "checkout", "-q", "-b", "pr")
    head = commit(app, {"src/example_app/reader_two.py": "X = 1\n"}, "pr")
    _git(app, "checkout", "-q", "main")
    moved = commit(app, CHANGE, "the base branch changes the contract")
    _git(app, "update-ref", "refs/remotes/origin/main", moved)

    result = _run(GitRepoSource(tmp_path, max_file_bytes=2_000_000), _pull(31, head))

    assert _verdict(result, 31).outside_readers == ()
    assert _verdict(result, 31).readers_unread == ""
