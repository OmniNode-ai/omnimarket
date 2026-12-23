# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door refuses new work in a repository the queue's settings record as frozen (OMN-23383)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLine,
    ModelLaneQueueSettings,
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    ModelFrozenRepo,
)

pytestmark = pytest.mark.unit

FROZEN = {
    "old-plugin": ModelFrozenRepo(
        destination="new-home: src/new_home/nodes/<node>/",
        stays=("plugin/hooks/", "plugin/skills/*/SKILL.md"),
    )
}
LOGIC = "fix-site: old-plugin@main:src/old/nodes/node_a/handler.py"


def _line(*said: str, repo: str = "old-plugin", pr: str = "-") -> str:
    brief = "\\n".join(
        (
            "kind: code",
            "Read at: 2026-12-23T00:00:00Z",
            "ticket-criteria: OMN-12345",
            "> - [ ] AC1: it holds",
            "proves: AC1",
            *said,
        )
    )
    return "\t".join(("q-fix", "OMN-12345", repo, "lab", pr, brief, "sonnet"))


def _door(line: str, frozen: dict[str, ModelFrozenRepo] | None = None) -> str:
    """What queue-load refuses the line for, empty when it keeps it."""
    kept, refused = split_lines(
        line, require_read_at=True, frozen_repos=FROZEN if frozen is None else frozen
    )
    assert bool(kept) != bool(refused)
    return "".join(r.reason for r in refused)


@pytest.mark.parametrize(
    "said",
    [
        (LOGIC,),
        ("fix it",),
        ("fix-site: old-plugin@main:plugin/hooks/hooks.json", LOGIC),
        (LOGIC, "patch-only=yes"),
        (LOGIC, "> patch-only=OMN-7"),
    ],
    ids=["logic", "no-site", "one-of-two-stays", "patch-names-no-ticket", "quoted"],
)
def test_new_work_in_a_frozen_repository_is_refused_with_its_destination(
    said: tuple[str, ...],
) -> None:
    reason = _door(_line(*said))
    assert "REPO-FROZEN: old-plugin takes no new work" in reason
    assert "build it at new-home: src/new_home/nodes/<node>/" in reason
    assert "patch-only=OMN-<n>" in reason


@pytest.mark.parametrize(
    "line",
    [
        _line("fix-site: old-plugin@main:plugin/hooks/hooks.json"),
        _line("fix-site: old-plugin@main:plugin/skills/alpha/SKILL.md"),
        _line(LOGIC, "patch-only=OMN-7"),
        _line(LOGIC, "continues-pr=old-plugin#7", pr="old-plugin#7"),
        _line("fix-site: new-home@dev:src/new_home/a.py", repo="new-home"),
        _line(LOGIC).replace("kind: code", "kind: analysis"),
    ],
    ids=["hook", "skill-text", "live-fault", "open-pr", "other-repo", "read-only"],
)
def test_what_stays_a_live_fault_and_an_open_change_are_kept(line: str) -> None:
    assert _door(line) == ""


def test_an_empty_setting_refuses_nothing() -> None:
    assert _door(_line(LOGIC), {}) == ""


def test_the_door_reads_the_frozen_repositories_from_the_queue_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checked: list[str] = []

    def check(line: ModelLaneQueueLine) -> tuple[str, ...]:
        checked.append(line.lane)
        return ()

    def run(verb: str, text: str) -> int:
        source = tmp_path / f"{verb}.txt"
        source.write_text(text, encoding="utf-8")
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for name in fill.VERBS:
            fill.add_arguments(sub.add_parser(name), name)
        argv = [verb, "--file", str(source), "--registry-root", str(tmp_path)]
        return fill.run_verb(
            parser.parse_args(argv), store=store, environ={}, placement_check=check
        )

    store = InMemoryFloorStateStore()
    settings = {
        "max_running_lanes": 1,
        "runner": "/runner.py",
        "place_flags": ["--p"],
        "secret_folder": "/folder",
        "secret_names": [],
    }
    assert ModelLaneQueueSettings.model_validate(settings).frozen_repos == {}
    assert run("queue-settings", json.dumps(settings)) == 0
    assert run("queue-load", _line(LOGIC)) == 0
    frozen = {name: repo.model_dump() for name, repo in FROZEN.items()}
    assert run("queue-settings", json.dumps({**settings, "frozen_repos": frozen})) == 0
    capsys.readouterr()
    second = _line(LOGIC).replace("q-fix", "q-fix-2")
    assert run("queue-load", second) == fill.EXIT_LINE_REFUSED
    said = capsys.readouterr()
    assert "REPO-FROZEN: old-plugin" in said.out + said.err
    assert checked == ["q-fix"]
