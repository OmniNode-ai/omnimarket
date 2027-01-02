# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command the lab dev build runs first: poll, decide, write the shell answer (OMN-27641)."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.lab_dev_build_reads import (
    LABEL_BASE,
    LABEL_EXTRAS,
    LABEL_HEAD,
    commit_request,
    parse_commit_time,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    HandlerLabDevBuildDecision,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.runtime_lab_dev_build_decide import (
    EXIT_HOLD,
    EXIT_REFUSED,
    main,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
BASE = "20261219T011818Z-7eb306d3"
NOW = datetime(2026, 12, 19, 10, 30, 0, tzinfo=UTC)
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_dev_build_decision_compute/contract.yaml"
)


class FakeRegistry:
    def __init__(
        self, runtime: dict[str, dict[str, str]], api: tuple[str, ...]
    ) -> None:
        self._runtime = runtime
        self._api = api

    def tags(self, repository: str) -> tuple[str, ...]:
        return tuple(self._runtime) if repository == "ns/runtime" else self._api

    def image_labels(self, repository: str, tag: str) -> Mapping[str, str]:
        return self._runtime[tag]


def _run(
    tmp_path: Path,
    *,
    head: str = HEAD,
    now: datetime = NOW,
    args: tuple[str, ...] = (),
    extras: str = "",
    runtime: dict[str, dict[str, str]] | None = None,
    api: tuple[str, ...] = (BASE,),
) -> tuple[int, str, Path]:
    extras_file = tmp_path / "extras.txt"
    extras_file.write_text(extras, encoding="utf-8")
    out = tmp_path / "decision.env"
    printed: list[str] = []
    code = main(
        [
            "--git-url",
            "https://git.invalid/repo.git/git-upload-pack",
            "--branch",
            "dev",
            "--registry-url",
            "http://registry.invalid:5000",
            "--runtime-repository",
            "ns/runtime",
            "--api-repository",
            "ns/api",
            "--timeout-seconds",
            "5",
            "--extras-file",
            str(extras_file),
            "--out",
            str(out),
            *args,
        ],
        fetch_head=lambda _branch, **_kw: head,
        registry_factory=lambda _url, _fetch: FakeRegistry(
            runtime if runtime is not None else {BASE: {}}, api
        ),
        clock=lambda: now,
        write=printed.append,
    )
    return code, "".join(printed), out


def test_a_new_head_writes_a_build_answer_and_one_json_line(tmp_path: Path) -> None:
    code, printed, out = _run(tmp_path)
    assert code == 0
    assert out.read_text(encoding="utf-8").splitlines()[0] == "ACTION=build"
    line = json.loads(printed)
    assert line["action"] == "build"
    assert line["tag"] == f"20261219T103000Z-{HEAD[:8]}"


def test_a_head_already_built_writes_a_skip_answer(tmp_path: Path) -> None:
    built = "20261219T100000Z-aaaaaaaa"
    runtime = {
        BASE: {},
        built: {LABEL_HEAD: HEAD, LABEL_EXTRAS: "-", LABEL_BASE: BASE},
    }
    code, _, out = _run(tmp_path, runtime=runtime, now=NOW + timedelta(hours=4))
    assert code == 0
    assert out.read_text(encoding="utf-8").splitlines()[0] == "ACTION=skip"


def test_a_base_without_an_api_image_exits_hold_and_names_it(tmp_path: Path) -> None:
    code, printed, out = _run(tmp_path, api=())
    assert code == EXIT_HOLD
    assert "onex-api" in json.loads(printed)["reason"]
    assert out.read_text(encoding="utf-8").splitlines()[0] == "ACTION=hold"


def test_a_malformed_extras_file_is_refused_and_writes_no_answer(
    tmp_path: Path,
) -> None:
    code, _, out = _run(tmp_path, extras="not a pin line\n")
    assert code == EXIT_REFUSED
    assert not out.exists()


def test_a_live_pin_is_carried_into_the_answer(tmp_path: Path) -> None:
    extra = "c" * 40
    _, printed, out = _run(tmp_path, extras=f"{extra} 2026-12-19T12:50:58Z\n")
    assert json.loads(printed)["extras"] == [extra]
    assert f"EXTRAS={extra}" in out.read_text(encoding="utf-8").splitlines()


def test_the_command_answers_with_the_node_handlers_decision(tmp_path: Path) -> None:
    from omnimarket.models.lab_dev_build import ModelLabDevBuildDecisionRequest

    request = ModelLabDevBuildDecisionRequest(
        head=HEAD,
        extras=(),
        base_tag=BASE,
        newest_build=None,
        api_tags=(BASE,),
        now=NOW,
    )
    decision = HandlerLabDevBuildDecision().handle(request)
    _, printed, _ = _run(tmp_path)
    line = json.loads(printed)
    assert (line["action"], line["tag"], line["reason"]) == (
        decision.action.value,
        decision.tag,
        decision.reason,
    )


def test_the_contract_names_the_handler_class_and_compute_type() -> None:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert loaded["node_type"] == "compute"
    assert loaded["handler"]["class"] == "HandlerLabDevBuildDecision"
    assert loaded["terminal_event"] == "onex.evt.omnimarket.lab-dev-build-decided.v1"
    assert loaded["terminal_event"] in loaded["event_bus"]["publish_topics"]


def test_the_commit_time_is_read_from_a_git_servers_own_answer(tmp_path: Path) -> None:
    """``git upload-pack`` answers the request the way the HTTPS endpoint does."""
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@invalid",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@invalid",
        "GIT_COMMITTER_DATE": "2026-12-19T10:30:00Z",
        "GIT_PROTOCOL": "version=2",
    }
    repo = tmp_path / "repo"

    def git(*args: str, body: bytes = b"") -> bytes:
        return subprocess.run(
            ["git", *args],
            input=body,
            env=scrub_git_location_env(env),
            check=True,
            capture_output=True,
        ).stdout

    git("init", "-q", str(repo))
    git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", "one")
    oid = git("-C", str(repo), "rev-parse", "HEAD").decode().strip()
    answer = git(
        "-c",
        "uploadpack.allowFilter=true",
        "upload-pack",
        "--stateless-rpc",
        str(repo),
        body=commit_request(oid),
    )

    assert parse_commit_time(answer) == datetime(2026, 12, 19, 10, 30, tzinfo=UTC)


def _runtime() -> dict[str, dict[str, str]]:
    return {
        BASE: {},
        "20261219T100000Z-bbbbbbbb": {
            LABEL_HEAD: "b" * 40,
            LABEL_EXTRAS: "-",
            LABEL_BASE: BASE,
        },
    }


def test_build_on_request_uses_the_contract_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes import node_lab_dev_build_decision_compute as policy

    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["build_interval_hours"] == 4
    assert timedelta(hours=contract["build_interval_hours"]) == policy.BUILD_INTERVAL
    monkeypatch.setattr(policy, "BUILD_INTERVAL", timedelta(hours=2))
    due = NOW + timedelta(minutes=90)
    for now, action in ((due - timedelta(seconds=1), "wait"), (due, "build")):
        code, line, _ = _run(tmp_path, now=now, runtime=_runtime())
        assert code == 0
        assert json.loads(line)["action"] == action


def test_build_on_request_three_merges_wait_for_the_four_hour_tick(
    tmp_path: Path,
) -> None:
    runtime = _runtime()
    start = NOW - timedelta(minutes=30)
    heads = ("1" * 40, "2" * 40, "3" * 40)
    for minute, head in zip((5, 25, 55), heads, strict=True):
        code, line, out = _run(
            tmp_path, runtime=runtime, head=head, now=start + timedelta(minutes=minute)
        )
        assert code == 0
        assert json.loads(line)["action"] == "wait"
        # A skip can be promoted to a build by later source steps. A wait cannot.
        assert out.read_text().splitlines()[0] == "ACTION=wait"

    due = start + timedelta(hours=4)
    _, line, _ = _run(
        tmp_path, runtime=runtime, head=heads[-1], now=due - timedelta(seconds=1)
    )
    assert json.loads(line)["action"] == "wait"
    code, line, out = _run(tmp_path, runtime=runtime, head=heads[-1], now=due)
    assert code == 0
    assert json.loads(line)["tag"] == "20261219T140000Z-33333333"
    assert "scheduled" in json.loads(line)["reason"]
    assert out.read_text().splitlines()[:2] == ["ACTION=build", f"HEAD={heads[-1]}"]


def test_build_on_request_an_infra_merge_alone_starts_no_build(
    tmp_path: Path,
) -> None:
    """The CronJob's later steps promote a skip to a build when the infra runtime base moved, never a wait.

    Unchanged inputs therefore answer wait until the interval is over or a build is asked for.
    """
    runtime = {
        BASE: {},
        "20261219T100000Z-aaaaaaaa": {
            LABEL_HEAD: HEAD,
            LABEL_EXTRAS: "-",
            LABEL_BASE: BASE,
        },
    }
    due = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)
    ask = ("--build-request", json.dumps({"source": "lab-update", "head": HEAD}))
    cases: tuple[tuple[datetime, tuple[str, ...], str], ...] = (
        (NOW, (), "wait"),
        (due - timedelta(seconds=1), (), "wait"),
        (due, (), "skip"),
        (NOW, ask, "skip"),
    )
    for now, args, action in cases:
        code, line, out = _run(tmp_path, runtime=runtime, now=now, args=args)
        assert code == 0
        assert json.loads(line)["action"] == action
        assert out.read_text().splitlines()[0] == f"ACTION={action}"


@pytest.mark.parametrize("source", ["lab-update", "runtime-image-change"])
def test_build_on_request_only_for_the_requested_head_once(
    tmp_path: Path, source: str
) -> None:
    args = ("--build-request", json.dumps({"source": source, "head": HEAD}))
    runtime = _runtime()
    code, line, out = _run(tmp_path, runtime=runtime, args=args)
    decision = json.loads(line)
    assert code == 0
    assert decision["action"] == "build"
    assert source in decision["reason"]
    assert out.read_text().splitlines()[0] == "ACTION=build"

    runtime[decision["tag"]] = {LABEL_HEAD: HEAD, LABEL_EXTRAS: "-", LABEL_BASE: BASE}
    _, again, _ = _run(tmp_path, runtime=runtime, args=args)
    assert json.loads(again)["action"] == "skip"
    _, late, _ = _run(tmp_path, runtime=runtime, head="d" * 40, args=args)
    assert json.loads(late)["action"] == "wait"
    code, line, _ = _run(tmp_path, runtime=runtime, api=(), args=args)
    assert code == EXIT_HOLD
    assert json.loads(line)["action"] == "hold"


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "{}",
        '{"source":"lab-update"}',
        json.dumps({"source": "merge", "head": HEAD}),
        json.dumps({"source": "lab-update", "head": HEAD * 2}),
        json.dumps({"source": "lab-update", "head": HEAD, "force": True}),
    ],
)
def test_build_on_request_refuses_invalid_demand(tmp_path: Path, payload: str) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(tmp_path, args=("--build-request", payload))
    assert exc.value.code == EXIT_REFUSED
    assert not (tmp_path / "decision.env").exists()


def test_build_on_request_registry_failure_produces_no_decision(tmp_path: Path) -> None:
    args = ("--build-request", json.dumps({"source": "lab-update", "head": HEAD}))
    code, line, out = _run(tmp_path, args=args, runtime={})
    assert code == EXIT_REFUSED
    assert line == ""
    assert not out.exists()


@pytest.mark.parametrize("age_hours", [None, 6])
def test_build_on_request_late_request_is_not_a_scheduled_tick(
    tmp_path: Path, age_hours: int | None
) -> None:
    args = ("--build-request", json.dumps({"source": "lab-update", "head": "d" * 40}))
    runtime = None if age_hours is None else _runtime()
    code, line, out = _run(
        tmp_path, args=args, runtime=runtime, now=NOW + timedelta(hours=age_hours or 0)
    )
    assert code == 0
    assert json.loads(line)["action"] == "wait"
    assert out.read_text().splitlines()[0] == "ACTION=wait"


@pytest.mark.parametrize(
    "flags",
    [
        ("--infra-branch", "dev"),
        (
            "--infra-branch",
            "dev",
            "--infra-git-url",
            "https://git.invalid",
            "--infra-base-repository",
            "infra",
        ),
    ],
)
def test_build_on_request_refuses_incomplete_infra_read(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(tmp_path, args=flags)
    assert exc.value.code == EXIT_REFUSED
    assert not (tmp_path / "decision.env").exists()
