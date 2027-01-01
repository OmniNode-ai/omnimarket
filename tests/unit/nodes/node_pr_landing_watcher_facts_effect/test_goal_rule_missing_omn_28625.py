# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass that finds neither the goal rule nor the ticket scope holds every pull request (OMN-28625).

Every pass runs the unit's own program over the live goal source and reads back what it left on
disk: the facts file, the event journal and the log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import bus_opener
from omnimarket.models.goal_scope_admission import (
    ModelGoalTicketRule,
    ModelTicketScope,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect import (
    runtime_watcher_facts,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.goal_admission_source import (
    LiveGoalAdmissionSource,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.pr-landing-goal-judged.v1"
WRITTEN = "onex.evt.omnimarket.pr-landing-watcher-facts-written.v1"
FAILED = "onex.evt.omnimarket.pr-landing-watcher-facts-failed.v1"
NOT_LOADED = "goal rule not loaded: neither the rule nor the ticket scope was found"
PREFIX = "OmniNode-ai/omnimemory#"
SRC = Path(__file__).resolve().parents[4] / "src"

RULE = ModelGoalTicketRule(
    roots=frozenset({"OMN-1"}),
    endpoint="https://linear.invalid/graphql",
    cache_seconds=60,
    reads_per_tick=10,
    read_timeout_seconds=5,
    max_depth=3,
)
SCOPE = ModelTicketScope(
    project_ids=frozenset({"listed"}),
    project_names=frozenset(),
    endpoint="https://linear.invalid/graphql",
    cache_seconds=60,
    reads_per_tick=10,
    read_timeout_seconds=5,
)
# OMN-2 is under the rule's root; OMN-3 is under no root and in the listed project.
TICKETS = {
    2: {"parent": {"identifier": "OMN-1"}, "project": None},
    3: {"parent": None, "project": {"id": "listed", "name": "Listed"}},
    4: {"parent": None, "project": None},
    1: {"parent": None, "project": None},
}


def _post(_query: str, variables: Mapping[str, object]) -> Mapping[str, object]:
    numbers = variables["numbers"]
    assert isinstance(numbers, list)
    return {
        "issues": {
            "nodes": [
                {"identifier": f"OMN-{n}", **TICKETS[n]}
                for n in numbers
                if n in TICKETS
            ]
        }
    }


def _entry(
    number: object,
    ticket: str = "OMN-2",
    *,
    head: object = None,
    author: str = "someone",
    bot: bool = False,
    **extra: object,
) -> dict[str, object]:
    facts: dict[str, object] = {
        "repo": "omnimemory",
        "number": number,
        "state": "OPEN",
        "head_sha": "a" * 40 if head is None else head,
        "base": "dev",
        "title": f"fix({ticket}): change",
        "body": "",
        "author": author,
        "author_is_bot": bot,
        "created_at": "2026-11-01T00:00:00Z",
        **extra,
    }
    return {"facts": facts}


@dataclass
class _Pass:
    code: int
    line: dict[str, Any]
    written_prs: set[str] | None
    held: dict[str, str]
    events: list[dict[str, Any]]
    errors: list[str]

    def judged(self) -> dict[int, str]:
        return {
            e["event"]["pr_number"]: e["event"]["verdict"]
            for e in self.events
            if e["topic"] == TOPIC
        }


class _Unit:
    """The unit's program over one folder, so passes can follow each other."""

    def __init__(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        self.root, self.monkeypatch = root, monkeypatch
        self.capsys, self.caplog = capsys, caplog

    @property
    def facts_path(self) -> Path:
        return self.root / "facts.json"

    def facts_keys(self) -> set[str] | None:
        if not self.facts_path.exists():
            return None
        return {p["pr"] for p in json.loads(self.facts_path.read_text())["prs"]}

    def run(
        self,
        entries: Mapping[str, object],
        *,
        rule: object = None,
        scope: object = None,
        topic: bool = False,
        refuse_judgments: bool = False,
        repository: str = "omnimemory",
    ) -> _Pass:
        def _read(value: object) -> Any:
            def _call() -> object:
                if isinstance(value, Exception):
                    raise value
                return value

            return _call

        def _source(**kwargs: Any) -> LiveGoalAdmissionSource:
            kwargs.update(
                post=_post,
                rule=_read(rule),
                scope=_read(scope),
                write_logins=frozenset,
            )
            return LiveGoalAdmissionSource(**kwargs)

        class _Refusing:
            async def publish(self, *_args: object) -> None:
                await asyncio.sleep(0)
                raise TimeoutError("no acknowledgement")

        @asynccontextmanager
        async def _open(**_kwargs: object) -> AsyncIterator[_Refusing]:
            yield _Refusing()

        self.monkeypatch.setattr(
            runtime_watcher_facts, "LiveGoalAdmissionSource", _source
        )
        self.monkeypatch.setattr(bus_opener, "open_lane_bus", _open)
        (self.root / "state.json").write_text(
            json.dumps(
                {
                    "last_tick": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "prs": dict(entries),
                }
            )
        )
        overlay: dict[str, object] = {
            "backend": "file",
            "repositories": [repository],
            "owner": "OmniNode-ai",
            "unclassified_red_class": "product",
            "written_topic": WRITTEN,
            "failed_topic": FAILED,
            "floor_piece": 9,
            "watcher_max_age_seconds": 900,
            "watcher_state_path": str(self.root / "state.json"),
            "facts_path": str(self.facts_path),
            "emission_journal": str(self.root / "emissions.jsonl"),
        }
        if topic:
            overlay.update(goal_judged_topic=TOPIC, goal_judged_publisher="journal")
        if refuse_judgments:
            overlay.update(
                goal_judged_publisher="bus", bootstrap_servers="broker.invalid:1"
            )
        node = self.root / "roots" / "node_pr_landing_watcher_facts_effect"
        node.mkdir(parents=True, exist_ok=True)
        (node / "overlay.yaml").write_text(yaml.safe_dump(overlay))
        self.monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(self.root / "roots"))
        journal = self.root / "watcher-facts-events.jsonl"
        journal.unlink(missing_ok=True)
        self.caplog.clear()
        self.capsys.readouterr()
        with self.caplog.at_level(logging.WARNING):
            code = runtime_watcher_facts.main([])
        line = json.loads(self.capsys.readouterr().out.strip().splitlines()[-1])
        events = (
            [json.loads(x) for x in journal.read_text().splitlines()]
            if journal.exists()
            else []
        )
        written = [e["event"] for e in events if e["topic"] == WRITTEN]
        return _Pass(
            code=code,
            line=line,
            written_prs=self.facts_keys(),
            held=written[0]["goal_held"] if written else {},
            events=events,
            errors=[
                r.getMessage()
                for r in self.caplog.records
                if r.levelno >= logging.ERROR
            ],
        )


@pytest.fixture
def unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> _Unit:
    return _Unit(tmp_path, monkeypatch, capsys, caplog)


def _keys(*numbers: int) -> set[str]:
    return {f"{PREFIX}{n}" for n in numbers}


def _missing_lines(result: _Pass) -> list[str]:
    return [e for e in result.errors if "goal rule is missing" in e]


def _unusable(result: _Pass) -> tuple[int, str]:
    """The count and names of the one log line for entries neither form can carry."""
    lines = [e for e in result.errors if "unusable" in e]
    if not lines:
        return 0, ""
    assert len(lines) == 1, lines
    found = re.match(r"(\d+) unusable .*: (.*)$", lines[0])
    assert found, lines[0]
    return int(found[1]), found[2]


def test_goal_rule_missing_holds_every_open_pull_request(unit: _Unit) -> None:
    result = unit.run(
        {
            "person": _entry(1),
            "bot": _entry(2, author="other-bot[bot]", bot=True),
        }
    )
    assert result.code == 0, result.line
    assert result.written_prs == set()
    assert result.held == {
        f"{PREFIX}1": NOT_LOADED,
        f"{PREFIX}2": "bot login other-bot[bot] is not a declared write login",
    }
    assert len(_missing_lines(result)) == 1


def test_goal_rule_missing_holds_and_says_so_with_nothing_open(unit: _Unit) -> None:
    result = unit.run({"closed": _entry(1, state="MERGED")})
    assert (result.code, result.written_prs, result.held) == (0, set(), {})
    assert len(_missing_lines(result)) == 1


def test_goal_rule_loaded_unreadable_missing_rule_only(unit: _Unit) -> None:
    result = unit.run({"a": _entry(1), "b": _entry(2, "OMN-3")}, rule=RULE)
    assert result.written_prs == _keys(1)
    assert set(result.held) == _keys(2)
    assert "under no goal root" in result.held[f"{PREFIX}2"]
    assert _missing_lines(result) == []


def test_goal_rule_loaded_unreadable_missing_scope_only(unit: _Unit) -> None:
    result = unit.run({"a": _entry(1, "OMN-3"), "b": _entry(2, "OMN-4")}, scope=SCOPE)
    assert result.written_prs == _keys(1)
    assert set(result.held) == _keys(2)
    assert NOT_LOADED not in result.held.values()
    assert _missing_lines(result) == []


def test_goal_rule_loaded_unreadable_missing_both(unit: _Unit) -> None:
    result = unit.run(
        {"a": _entry(1), "b": _entry(2, "OMN-3"), "c": _entry(3, "OMN-4")},
        rule=RULE,
        scope=SCOPE,
    )
    assert result.written_prs == _keys(1, 2)
    assert set(result.held) == _keys(3)
    assert _missing_lines(result) == []


def test_goal_rule_loaded_unreadable_missing_rule_with_nothing_open(
    unit: _Unit,
) -> None:
    result = unit.run({}, rule=RULE)
    assert (result.code, result.written_prs, result.held) == (0, set(), {})
    assert result.errors == []


def test_goal_rule_loaded_unreadable_missing_over_passes(unit: _Unit) -> None:
    entries = {"a": _entry(1)}
    first = unit.run(entries, rule=RULE)
    assert first.written_prs == _keys(1)
    unreadable = unit.run(entries, rule=ValueError("carries unknown keys"))
    assert (unreadable.code, unreadable.line["failure_reason"]) == (
        1,
        "goal_unreadable",
    )
    assert unreadable.written_prs == _keys(1)  # the older file, untouched
    assert [e["topic"] for e in unreadable.events] == [FAILED]
    gone = unit.run(entries)
    assert gone.written_prs == set()
    assert gone.held == {f"{PREFIX}1": NOT_LOADED}


@pytest.mark.parametrize("topic", [False, True])
def test_goal_rule_missing_holds_with_the_judgment_topic(
    unit: _Unit, topic: bool
) -> None:
    result = unit.run({"a": _entry(1)}, topic=topic)
    assert result.written_prs == set()
    assert result.held == {f"{PREFIX}1": NOT_LOADED}
    assert result.judged() == ({1: "held"} if topic else {})


def test_goal_rule_missing_holds_although_the_judgment_is_refused(
    unit: _Unit,
) -> None:
    first = unit.run({"a": _entry(1)}, rule=RULE, topic=True)
    assert first.written_prs == _keys(1)
    result = unit.run(
        {"a": _entry(1), "b": _entry(2)}, topic=True, refuse_judgments=True
    )
    assert (result.code, result.line["failure_reason"]) == (1, "goal_unpublished")
    assert result.written_prs == set()
    topics = [e["topic"] for e in result.events]
    assert FAILED in topics
    assert WRITTEN not in topics


def test_goal_rule_loaded_unreadable_missing_refused_judgment_keeps_the_older_file(
    unit: _Unit,
) -> None:
    unit.run({"a": _entry(1)}, rule=RULE, topic=True)
    older = unit.facts_path.read_bytes()
    # A second pull request, so a rewrite in the same second would still show.
    result = unit.run(
        {"a": _entry(1), "b": _entry(2)}, rule=RULE, topic=True, refuse_judgments=True
    )
    assert (result.code, result.line["failure_reason"]) == (1, "goal_unpublished")
    assert unit.facts_path.read_bytes() == older
    topics = [e["topic"] for e in result.events]
    assert FAILED in topics
    assert WRITTEN not in topics


@pytest.mark.parametrize("refuse", [False, True], ids=["bus-takes", "bus-refuses"])
@pytest.mark.parametrize("older", [True, False], ids=["older-file", "no-file"])
def test_goal_rule_missing_holds_names_the_older_file_when_unwritable(
    unit: _Unit, monkeypatch: pytest.MonkeyPatch, older: bool, refuse: bool
) -> None:
    if older:
        unit.run({"a": _entry(1)}, rule=RULE, topic=True)
        then = datetime.now(UTC).timestamp() - 3600
        os.utime(unit.facts_path, (then, then))

    # Imported here: the class moved with this change, and the other tests must
    # still run, and fail for their own reason, against the merge base.
    from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
        AtomicLandingFactsFile,
    )

    def _raise(*_args: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(AtomicLandingFactsFile, "write", _raise)
    result = unit.run({"a": _entry(1)}, topic=True, refuse_judgments=refuse)
    assert (result.code, result.line["failure_reason"]) == (1, "facts_unwritable")
    detail = result.line["detail"]
    assert "disk full" in detail
    if older:
        age = re.search(r"older facts file (.+) stands, written (\d+)s ago", detail)
        assert age, detail
        assert age[1] == str(unit.facts_path)
        assert 3600 <= int(age[2]) < 3660
    else:
        assert "no older facts file could be read" in detail
    assert result.judged() == {1: "held"}
    topics = [e["topic"] for e in result.events]
    assert FAILED in topics
    assert WRITTEN not in topics


@pytest.mark.parametrize("number", [None, "1", "9", True, False, 0, -4, 1.0], ids=repr)
@pytest.mark.parametrize("rule", [None, RULE], ids=["missing", "loaded"])
def test_goal_rule_missing_holds_and_lists_an_unusable_number(
    unit: _Unit, number: object, rule: ModelGoalTicketRule | None
) -> None:
    result = unit.run(
        {"good": _entry(1), "broken": _entry(number, "OMN-4")}, rule=rule, topic=True
    )
    assert result.code == 0, result.line
    if rule is None:
        assert (result.written_prs, result.held) == (set(), {f"{PREFIX}1": NOT_LOADED})
    else:
        assert (result.written_prs, result.held) == (_keys(1), {})
    assert set(result.judged()) == {1}
    count, names = _unusable(result)
    assert (count, names) == (1, "broken")
    assert len(result.written_prs or ()) + len(result.held) + count == 2


@pytest.mark.parametrize("head", ["", "abc", 7, "A" * 40, "a" * 40 + "\n"], ids=repr)
@pytest.mark.parametrize("rule", [None, RULE], ids=["missing", "loaded"])
def test_goal_rule_missing_holds_a_head_that_is_not_full(
    unit: _Unit, head: object, rule: ModelGoalTicketRule | None
) -> None:
    result = unit.run(
        {"good": _entry(1), "headless": _entry(2, head=head)}, rule=rule, topic=True
    )
    assert result.code == 0, result.line
    assert set(result.judged()) == {1}
    assert result.written_prs == (set() if rule is None else _keys(1))
    assert result.held[f"{PREFIX}2"] == "head is not a full commit id: not judged"
    assert len(result.written_prs or ()) + len(result.held) == 2


@pytest.mark.parametrize("rule", [None, RULE], ids=["missing", "loaded"])
def test_goal_rule_missing_holds_a_bad_head_never_takes_a_good_place(
    unit: _Unit, rule: ModelGoalTicketRule | None
) -> None:
    result = unit.run(
        {"good": _entry(1), "headless": _entry(1, "OMN-4", head="")}, rule=rule
    )
    assert result.written_prs == (set() if rule is None else _keys(1))
    assert result.held == ({f"{PREFIX}1": NOT_LOADED} if rule is None else {})
    assert _unusable(result) == (1, "headless")


@pytest.mark.parametrize("good_first", [True, False])
@pytest.mark.parametrize("good_ticket", ["OMN-2", "OMN-4"])
def test_goal_rule_loaded_unreadable_missing_text_number_beside_the_same_number(
    unit: _Unit, good_first: bool, good_ticket: str
) -> None:
    other = "OMN-4" if good_ticket == "OMN-2" else "OMN-2"
    pair = [("good", _entry(7, good_ticket)), ("text", _entry("7", other))]
    result = unit.run(dict(pair if good_first else pair[::-1]), rule=RULE, topic=True)
    admitted = good_ticket == "OMN-2"
    assert result.written_prs == (_keys(7) if admitted else set())
    assert set(result.held) == (set() if admitted else _keys(7))
    assert result.judged() == {7: "admitted" if admitted else "held"}
    assert _unusable(result) == (1, "text")


def test_goal_rule_missing_holds_before_any_facts_are_built(unit: _Unit) -> None:
    """A held entry's facts are never built, so one that cannot be built stops nothing."""
    result = unit.run({"a": _entry(1, created_at="never")})
    assert result.code == 0, result.line
    assert result.written_prs == set()
    assert result.held == {f"{PREFIX}1": NOT_LOADED}


@pytest.mark.parametrize("open_prs", [0, 2])
def test_integrated_goal_rule_missing_program_writes_nothing_that_may_land(
    tmp_path: Path, open_prs: int
) -> None:
    """The module as the host unit runs it, with no rule or scope anywhere it looks."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = {f"e{n}": _entry(n) for n in range(1, open_prs + 1)}
    (tmp_path / "state.json").write_text(json.dumps({"last_tick": now, "prs": entries}))
    overlay = {
        "backend": "file",
        "repositories": ["omnimemory"],
        "owner": "OmniNode-ai",
        "unclassified_red_class": "product",
        "written_topic": WRITTEN,
        "failed_topic": FAILED,
        "floor_piece": 9,
        "watcher_max_age_seconds": 900,
        "watcher_state_path": str(tmp_path / "state.json"),
        "facts_path": str(tmp_path / "facts.json"),
        "emission_journal": str(tmp_path / "emissions.jsonl"),
    }
    node = tmp_path / "roots" / "node_pr_landing_watcher_facts_effect"
    node.mkdir(parents=True)
    (node / "overlay.yaml").write_text(yaml.safe_dump(overlay))
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_pr_landing_watcher_facts_effect",
        ],
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "PYTHONPATH": str(SRC),
            "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots"),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads((tmp_path / "facts.json").read_text())["prs"] == []
    assert json.loads(run.stdout.splitlines()[-1])["goal_held"] == open_prs
    assert run.stderr.count("the goal rule is missing") == 1


def test_goal_rule_missing_holds_because_no_product_builds_the_double() -> None:
    """Only the in-memory default may say "switched off"; the program builds the live source."""
    naming = {
        path.relative_to(SRC).as_posix().rpartition("/")[2]
        for path in SRC.rglob("*.py")
        if "GoalRuleOff" in path.read_text(encoding="utf-8")
    }
    assert naming == {"watcher_facts_ports.py", "handler_pr_landing_watcher_facts.py"}
    program = Path(runtime_watcher_facts.__file__).read_text(encoding="utf-8")
    assert "goal_admission=LiveGoalAdmissionSource(" in program
