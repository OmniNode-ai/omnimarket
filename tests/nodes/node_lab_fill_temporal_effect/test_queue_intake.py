# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27594: a queue line the runner's brief check is sure to refuse is refused at load, and takes no placement slot.

Between 18:04Z and 21:10Z on 2026-12-15 the Temporal fill leased 102 lines, and 22 ended exit 3 after a placement of 40 to
110 seconds each. The recorded lines are the ones the runner refused (and two it placed, which intake
must not refuse): the text the runner read with the private repository names and the registry folder name replaced by
public ones, the recorded refusal in each ``recorded`` cell.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    lane_queue,
    placement_brief,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_brief import (
    PlacementCheck,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    intake_problems,
)
from tests.nodes.node_lab_fill_temporal_effect.recorded_exit3_lines import RECORDED

pytestmark = pytest.mark.unit

# The recorded path sits under a Mac user's folder; the fixture holds a placeholder so no file here names a person.
MAC_USER_HOME = "/" + "Users" + "/someone"
NOW = datetime(2026, 12, 15, 21, 30, tzinfo=UTC)


def _line(lane: str, **changes: str) -> str:
    row = {**RECORDED[lane], **changes}
    brief = row["brief"].replace("{MAC_USER_HOME}", MAC_USER_HOME)
    brief += "\nkind: analysis\nRead at: 2026-12-15T21:00:00Z"
    return "\t".join(
        (
            row["lane"],
            row["ticket"],
            row["repo"],
            row["host"],
            row["pr"],
            brief.replace("\n", "\\n"),
            row["model"],
        )
    )


def test_the_umbrella_line_the_runner_refused_by_lane_kind_rule_3_is_refused_at_load() -> (
    None
):
    with pytest.raises(lane_queue.LaneQueueError) as refused:
        lane_queue.read_lines(_line("q-5wqsreaders-1830c"))
    assert "q-5wqsreaders-1830c refused at intake" in str(refused.value)
    assert "umbrella ticket OMN-17427" in str(refused.value)
    assert "child ticket" in str(refused.value)


def test_the_line_naming_a_report_path_on_the_mac_is_refused_at_load() -> None:
    with pytest.raises(lane_queue.LaneQueueError) as refused:
        lane_queue.read_lines(_line("q-5wctldispatch-1205c-frz"))
    text = str(refused.value)
    assert "LAB-INPUT-MISSING" in text
    assert f"{MAC_USER_HOME}/Code/registry/.claude_scratch/reports/" in text


def test_the_line_continuing_a_pull_request_its_pr_cell_lacks_is_refused_at_load() -> (
    None
):
    with pytest.raises(lane_queue.LaneQueueError) as refused:
        lane_queue.read_lines(_line("q-owalarm-2240r"))
    assert "declares continues-pr=omnimarket#7893 but the pr cell is -" in str(
        refused.value
    )
    assert lane_queue.read_lines(_line("q-owalarm-2240r", pr="omnimarket#7893"))


def test_the_recorded_lines_the_runner_placed_are_not_refused() -> None:
    """The path under a lab host's own home is the host's to answer; the report path under the registry's scratch folder is
    refused by the runner's own prerequisites check, which the door now asks."""
    assert list(lane_queue.read_lines(_line("q-5wsecoptional-0520c"))) == [
        "q-5wsecoptional-0520c"
    ]
    with pytest.raises(lane_queue.LaneQueueError) as refused:
        lane_queue.read_lines(_line("q-owprove1-2150c"))
    assert "LAB-INPUT-MISSING" in str(refused.value)


def test_an_umbrella_line_carrying_its_evidence_or_a_child_ticket_passes() -> None:
    plain = RECORDED["q-5wqsreaders-1830c"]["brief"] + "\nkind: analysis"
    assert intake_problems("OMN-17427", "-", plain)
    evidenced = plain + "\nUmbrella evidence: no child"
    assert intake_problems(
        "OMN-17427", "-", evidenced
    )  # lane-kind rule 3 still refuses a Sonnet line
    assert not intake_problems("OMN-17427", "-", evidenced + "\nLane kind: open-ended")
    assert intake_problems("OMN-17427", "-", plain + "\nUmbrella evidence: <reason>")
    assert not intake_problems("OMN-9", "-", plain)
    quoted = plain + "\n```\nUmbrella evidence: shown as an example\n```\n"
    assert intake_problems("OMN-17427", "-", quoted)


def test_a_fenced_example_declares_and_names_nothing() -> None:
    fenced = f"fix it\nkind: analysis\n```\ncontinues-pr=omnimarket#1\n{MAC_USER_HOME}/x/y.md\n```\n"
    assert not intake_problems("OMN-9", "-", fenced)


def test_a_load_names_every_refused_line_at_once() -> None:
    text = "\n".join(
        _line(lane)
        for lane in (
            "q-5wqsreaders-1830c",
            "q-5wctldispatch-1205c-frz",
            "q-owalarm-2240r",
        )
    )
    with pytest.raises(lane_queue.LaneQueueError) as refused:
        lane_queue.read_lines(text)
    named = str(refused.value).splitlines()
    assert [n.split(" ")[0] for n in named] == [
        "q-5wqsreaders-1830c",
        "q-5wctldispatch-1205c-frz",
        "q-owalarm-2240r",
    ]


def _run(
    argv: list[str],
    store: InMemoryFloorStateStore,
    environ: dict[str, str],
    *,
    placement_check: PlacementCheck | None = lambda _line: (),
) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(
        parser.parse_args(argv),
        store=store,
        placement_check=placement_check,
        environ=environ,
    )


def test_queue_load_stores_the_passing_lines_of_a_file_with_a_refused_line_and_says_which(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    source = tmp_path / "queue.tsv"
    source.write_text(
        _line("q-5wsecoptional-0520c") + "\n" + _line("q-5wqsreaders-1830c") + "\n",
        encoding="utf-8",
    )
    root = ["--registry-root", str(tmp_path)]
    assert _run(["queue-load", "--file", str(source), *root], store, {}) == (
        fill.EXIT_LINE_REFUSED
    )
    out, err = capsys.readouterr()
    assert "q-5wqsreaders-1830c refused at intake" in err
    assert "q-5wsecoptional-0520c" not in err
    assert [r["lane"] for r in json.loads(out)["refused"]] == ["q-5wqsreaders-1830c"]
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"queued": 1}}


def test_a_refused_line_already_in_the_store_takes_no_slot_of_the_run() -> None:
    """Lines stored before intake refused them are refused by the plan step's malformed-line path, ahead of the room."""
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: NOW, lease_ttl_seconds=600
    )
    good = lane_queue.read_lines(_line("q-5wsecoptional-0520c"))
    stored: dict[str, Any] = {
        "q-5wqsreaders-1830c": _line("q-5wqsreaders-1830c"),
        "q-5wctldispatch-1205c-frz": _line("q-5wctldispatch-1205c-frz"),
        "q-owalarm-2240r": _line("q-owalarm-2240r"),
        **good,
    }
    queue.enqueue_documents(stored)
    bounds = lane_queue.ModelLaneQueueBounds(
        shortfall_percent=25,
        max_parallel=1,
        max_attempts=3,
        max_stop_answers_in_a_row=3,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
    )
    plan = lane_queue.plan_tick(
        queue, placer="run-1", room=1, claimed=set(), now=NOW, bounds=bounds
    )
    assert plan.take == ("q-5wsecoptional-0520c",)
    assert set(plan.malformed) == {
        "q-5wqsreaders-1830c",
        "q-5wctldispatch-1205c-frz",
        "q-owalarm-2240r",
    }
    row = queue.row("q-5wqsreaders-1830c") or {}
    assert row["state"] == "refused"
    assert "umbrella ticket OMN-17427" in str(row["reason"])


QUOTE_AC1 = (
    "ticket-criteria: OMN-1\n"
    "> AC1: the door refuses an unsited row -- falsifier: pytest -k door"
)
QUOTE_AC1_TO_AC4 = "ticket-criteria: OMN-1\n" + "\n".join(
    f"> AC{n}: criterion {n} -- falsifier: pytest -k c{n}" for n in range(1, 5)
)
FIX_SITE = "fix-site: pkg@dev:src/pkg/mod.py"
APPEND_STEP = "onex ticket append-criteria OMN-1 --label AC5 --line-file f.txt"


def _fit_line(lane: str, *extra: str) -> str:
    brief = "\\n".join(
        [FIX_SITE, *QUOTE_AC1.splitlines(), *extra, "Read at: 2026-12-15T21:00:00Z"]
    )
    return "\t".join((lane, "OMN-1", "pkg", "lab", "-", brief, "sonnet"))


def test_queue_load_refuses_criteria_fit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    root = ["--registry-root", str(tmp_path)]
    bare = tmp_path / "bare.tsv"
    bare.write_text(_fit_line("q-nofit-0001c") + "\n", encoding="utf-8")
    assert _run(["queue-load", "--file", str(bare), *root], store, {}) == (
        fill.EXIT_LINE_REFUSED
    )
    out, _ = capsys.readouterr()
    refused = json.loads(out)["refused"]
    assert [r["lane"] for r in refused] == ["q-nofit-0001c"]
    assert "CRITERIA-FIT OMN-1 lists no criterion" in refused[0]["reason"]
    assert "add `proves: AC<n>` with a quoted label" in refused[0]["reason"]
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {}}
    fitted = tmp_path / "fitted.tsv"
    fitted.write_text(
        _fit_line("q-nofit-0001c", "proves: AC1") + "\n", encoding="utf-8"
    )
    assert _run(["queue-load", "--file", str(fitted), *root], store, {}) == 0
    capsys.readouterr()
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"queued": 1}}


def test_criteria_fit_matches_door_verdicts() -> None:
    def verdict(*lines: str) -> tuple[str, ...]:
        return intake_problems("OMN-1", "-", "\n".join(lines))

    none = verdict(FIX_SITE, QUOTE_AC1_TO_AC4)
    assert len(none) == 1
    assert none[0].startswith("CRITERIA-FIT OMN-1 lists no criterion")
    assert "it carries no `proves:` line and no `appends-criterion:` line" in none[0]
    assert "`appends-criterion: ACn`" in none[0]
    stray = verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "proves: AC9")
    assert len(stray) == 1
    assert (
        "`proves:` names AC9, not a label of the quote (AC1, AC2, AC3, AC4)"
        in (stray[0])
    )
    assert verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "proves: AC1") == ()
    assert verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "  - Proves: AC1, AC2") == ()
    assert verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "proves: AC1 AC2") == ()
    assert (
        verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "appends-criterion: AC5", APPEND_STEP) == ()
    )
    assert verdict(FIX_SITE, QUOTE_AC1_TO_AC4, "appends-criterion: AC5")
    assert verdict("kind: analysis", QUOTE_AC1_TO_AC4) == ()
    assert verdict(FIX_SITE, "proves: AC1")[0].count("(none)") == 1


def test_stored_line_without_proves_is_refused() -> None:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: NOW, lease_ttl_seconds=600
    )
    good = lane_queue.read_lines(_fit_line("q-fitted-0001c", "proves: AC1"))
    queue.enqueue_documents({"q-nofit-0001c": _fit_line("q-nofit-0001c"), **good})
    bounds = lane_queue.ModelLaneQueueBounds(
        shortfall_percent=25,
        max_parallel=1,
        max_attempts=3,
        max_stop_answers_in_a_row=3,
        settle_seconds=900,
        claim_grace_seconds=900,
        claim_lookback_seconds=10800,
        max_restarts=1,
    )
    plan = lane_queue.plan_tick(
        queue, placer="run-1", room=1, claimed=set(), now=NOW, bounds=bounds
    )
    assert plan.take == ("q-fitted-0001c",)
    assert set(plan.malformed) == {"q-nofit-0001c"}
    row = queue.row("q-nofit-0001c") or {}
    assert row["state"] == "refused"
    assert "CRITERIA-FIT OMN-1" in str(row["reason"])


def test_intake_placement_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC9. Only the placement reader knows the refusal and the remedy for each site."""
    fixes = {
        "shrink": "baseline only shrinks; fix: state the deletion step",
        "freeze": "frozen repository; fix: cite the ruling",
        "site": "open change at site; fix: continue pkg#12",
        "ticket": "open change on ticket; fix: continue pkg#17",
    }
    calls: list[lane_queue.ModelLaneQueueLine] = []

    def check(line: lane_queue.ModelLaneQueueLine) -> tuple[str, ...]:
        calls.append(line)
        key = line.lane.split("-")[1]
        return (fixes[key],) if key in fixes else ()

    monkeypatch.setattr(
        fill, "queue_load_readers", lambda *_args: (lambda *_: (), check)
    )
    monkeypatch.setattr(fill, "refusal_appender", lambda *_: lambda *_row: None)
    store = InMemoryFloorStateStore()
    source = tmp_path / "batch.tsv"
    rows = [
        _fit_line(f"q-{key}-0001c", "proves: AC1").replace("mod.py", f"{key}.py")
        for key in (*fixes, "allowed")
    ]
    source.write_text("\n".join(rows) + "\n", encoding="utf-8")
    root = ["--registry-root", str(tmp_path)]
    assert _run(
        ["queue-load", "--file", str(source), *root], store, {}, placement_check=None
    ) == (fill.EXIT_LINE_REFUSED)
    answer = json.loads(capsys.readouterr().out)
    assert calls == [lane_queue.parse_line(row) for row in rows]
    assert answer["stored_names"] == ["q-allowed-0001c"]
    assert answer["refused_names"] == [f"q-{key}-0001c" for key in fixes]
    reasons = {r["lane"]: r["reason"] for r in answer["refused"]}
    for key, fix in fixes.items():
        assert fix in reasons[f"q-{key}-0001c"]
    assert _run(["queue-read", *root], store, {}) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {"queued": 1}}


@pytest.mark.parametrize(
    ("code", "reply", "admitted"),
    [
        (0, {"verdict": "clear"}, True),
        (
            0,
            {
                "verdict": "clear",
                "unknowns": [{"check": "open-pr", "missing": "holders"}],
            },
            False,
        ),
        (2, {"verdict": "clear"}, False),
        (0, {"verdict": "clear", "unknowns": None}, False),
        (
            3,
            {
                "verdict": "unknown",
                "unknowns": [{"check": "open-pr", "missing": "files"}],
            },
            False,
        ),
        (
            2,
            {
                "verdict": "refused",
                "refusals": [{"check": "open-pr", "message": "fix: continue pkg#12"}],
            },
            False,
        ),
    ],
)
def test_intake_placement_parity_wire(
    tmp_path: Path, code: int, reply: dict[str, Any], admitted: bool
) -> None:
    """The checker receives the actual brief and pinned revisions. Only positive evidence admits it."""
    config = fill.load_queue_config(str(tmp_path))
    state = tmp_path / "state.json"
    _watcher(state, "OMN-2")
    env = {
        WATCHER_STATE_ENV: str(state),
        config["placement_check"]["command_env"]: "reader --stdin",
    }
    _, check = placement_brief.queue_load_readers(config, env, lambda: NOW)
    line = lane_queue.parse_line(
        _fit_line("q-proof-0001c", "proves: AC1").replace("\t-\t", "\tpkg#12\t")
    )
    with patch.object(subprocess, "run") as run:
        result = json.dumps({"refusals": [], "unknowns": [], **reply})
        run.side_effect = [
            subprocess.CompletedProcess([], 0, "mod.py\0"),
            subprocess.CompletedProcess([], code, result),
        ]
        if reply["verdict"] == "clear" and not admitted:
            with pytest.raises(placement_brief.PlacementInputError):
                check(line)
            return
        problems = check(line)
    diff, call = run.call_args_list
    assert "a" * 40 + "..." + "b" * 40 in diff.args[0]
    assert call.args[0] == ["reader", "--stdin"]
    sent = json.loads(call.kwargs["input"])
    assert sent["claim_prs"] == ["pkg#12"]
    assert sent["brief"] == line.brief
    assert sent["ticket"] == line.ticket
    assert sent["revision"] == "a" * 40
    assert sent["state_age_s"] == 4
    assert sent["pull_requests"][0]["files"] == ["mod.py"]
    assert (not problems) == admitted
    if reply.get("refusals"):
        assert problems == ("fix: continue pkg#12",)


def test_intake_placement_parity_reader_required(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "batch.tsv"
    source.write_text(
        _fit_line("q-proof-0001c", "proves: AC1") + "\n", encoding="utf-8"
    )
    args = ["queue-load", "--file", str(source), "--registry-root", str(tmp_path)]
    assert (
        _run(args, InMemoryFloorStateStore(), {}, placement_check=None)
        == fill.EXIT_INPUT_UNAVAILABLE
    )
    output = capsys.readouterr()
    assert not output.out
    assert "configure" in output.err


@pytest.mark.parametrize("override", [False, True])
def test_intake_placement_parity_one_watcher_snapshot(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    override: bool,
) -> None:
    """An undeclared open change must be caught using the same watcher read as placement."""
    config = fill.load_queue_config(str(tmp_path))
    state = Path(config["pr_state"]["watcher_state"])
    env = {config["placement_check"]["command_env"]: "reader --stdin"}
    if override:
        state = tmp_path / "selected.json"
        env[WATCHER_STATE_ENV] = str(state)
    state.parent.mkdir(parents=True, exist_ok=True)
    _watcher(state, "OMN-1")
    source = tmp_path / "batch.tsv"
    source.write_text(
        _fit_line("q-proof-0001c", "proves: AC1") + "\n", encoding="utf-8"
    )
    args = ["queue-load", "--file", str(source), "--registry-root", str(tmp_path)]
    original = Path.read_text
    reads: list[Path] = []

    def observed(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == state:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observed)
    with patch.object(fill, "refusal_appender"), patch.object(subprocess, "run") as run:
        code = _run(args, InMemoryFloorStateStore(), env, placement_check=None)
    assert code == fill.EXIT_LINE_REFUSED
    answer = json.loads(capsys.readouterr().out)
    assert answer["stored_names"] == []
    assert "continues-pr=pkg#12" in answer["refused"][0]["reason"]
    assert reads == [state]
    run.assert_not_called()


def _watcher(state: Path, ticket: str) -> None:
    state.write_text(
        json.dumps(
            {
                "operator": "op",
                "last_tick": "2026-12-15T21:29:56Z",
                "repos": {"pkg": {"default_branch": "dev"}},
                "branches": {"pkg@dev": {"sha": "a" * 40}},
                "prs": {
                    "pkg#12": {
                        "facts": {
                            "state": "OPEN",
                            "repo": "pkg",
                            "head_sha": "b" * 40,
                            "base": "dev",
                            "title": ticket,
                            "author": "op",
                            "head_ref": "other",
                            "body": "",
                            "draft": False,
                            "updated_at": "2026-12-15T21:00:00Z",
                        },
                        "queued": False,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("missing", ["operator", "facts"])
def test_intake_placement_parity_unreadable_watcher(
    tmp_path: Path, missing: str
) -> None:
    config = fill.load_queue_config(str(tmp_path))
    state = tmp_path / "state.json"
    _watcher(state, "OMN-1")
    current = json.loads(state.read_text())
    if missing == "operator":
        del current["operator"]
    else:
        del current["prs"]["pkg#12"]["facts"]
    state.write_text(json.dumps(current), encoding="utf-8")
    env = {
        WATCHER_STATE_ENV: str(state),
        config["placement_check"]["command_env"]: "reader --stdin",
    }
    with pytest.raises(placement_brief.PlacementInputError):
        placement_brief.queue_load_readers(config, env, lambda: NOW)
