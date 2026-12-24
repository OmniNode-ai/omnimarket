# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The milestone the standup leads with is a declared setting, read live (OMN-26999). Offline: no network, no gh."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.nodes.node_standup_milestone_effect.container.container_standup_milestone_effect import (
    create_handler_standup_milestone,
)
from omnimarket.nodes.node_standup_milestone_effect.handlers import (
    handler_standup_milestone as node,
)
from omnimarket.nodes.node_standup_milestone_effect.models import (
    ModelLedgerReading,
    ModelStandupMilestoneRequest,
    ModelStandupMilestoneResult,
)
from omnimarket.nodes.node_standup_milestone_effect.runtime_standup_milestone import (
    main,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 21, 0, tzinfo=UTC)
NOW_TEXT = "2026-12-06T21:00:00Z"
FIXTURES = Path(__file__).parent / "fixtures"


def no_gh(args: list[str]) -> tuple[int, str, str]:
    return 1, "", "gh is not used in these tests"


def no_linear(tickets: list[str], env: dict[str, str]) -> dict[str, list[str]]:
    raise node.LinearUnavailableError("Linear is not used in these tests")


def fetcher(answers: dict[str, tuple[int, str, str]]) -> Any:
    return lambda url, _timeout: answers.get(url, (0, "", "no answer"))


def step(sid: str, name: str, *checks: dict[str, Any]) -> str:
    return "- " + json.dumps({"id": sid, "name": name, "checks": list(checks)})


def http(cid: str, url: str, **more: Any) -> dict[str, Any]:
    return {
        "id": cid,
        "kind": "http",
        "url": url,
        "covers": f"{cid} answers",
        "plain_fail": f"{cid} does not answer",
        **more,
    }


P0_ITEMS = (
    "p0_items:\n"
    '- {"id": "prod", "name": "Delegation works in production", "keywords": ["production"], '
    '"not_built": "no check reads production yet"}\n'
)


def overlay(tmp_path: Path, name: str, steps: list[str], extra: str = P0_ITEMS) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(
        f"overlay_version: 1\nname: {name}\nmilestone_key: {name.lower().replace(' ', '-')}\n"
        "blocking_work_kind: linear_issue_roots\nblocking_work_ref: OMN-1,OMN-2\ndate_source: ledger_ruling\n"
        + extra
        + "steps:\n"
        + "\n".join(steps)
        + "\n",
        encoding="utf-8",
    )
    return path


def read(
    path: Path | None,
    *,
    runner: Any = no_gh,
    fetch: Any = None,
    linear: Any = no_linear,
    env: dict[str, str] | None = None,
    **request: Any,
) -> ModelStandupMilestoneResult:
    handler = create_handler_standup_milestone(runner, fetch or fetcher({}), linear)
    return handler.handle(
        ModelStandupMilestoneRequest(
            overlay=str(path) if path else None,
            env=env or {},
            now=NOW_TEXT,
            **request,
        )
    )


# --- the setting is the only source ---------------------------------------------------------


def test_milestone_setting_missing_is_loud(tmp_path: Path) -> None:
    """No overlay found is an error entry first, an unconfigured reading and a line that says so."""
    result = read(None, env={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)})
    assert result.current_milestone["configured"] is False
    assert result.current_milestone["overall"] == "unconfigured"
    assert result.errors[0].startswith(
        "MILESTONE SETTING MISSING: no standup_milestone overlay found"
    )
    assert any(
        line.startswith("current milestone: SETTING MISSING") for line in result.lines
    )
    assert result.milestone_work["read"] is False


def test_milestone_setting_is_found_under_the_overlay_roots(tmp_path: Path) -> None:
    root = tmp_path / "roots"
    (root / "standup_milestone").mkdir(parents=True)
    up = step("up", "Up", http("up", "https://a.test/health"))
    (root / "standup_milestone" / "overlay.yaml").write_text(
        overlay(tmp_path, "Found", [up]).read_text(encoding="utf-8"), encoding="utf-8"
    )
    result = read(
        None,
        env={"ONEX_SKILL_OVERLAY_ROOTS": str(root)},
        fetch=fetcher({"https://a.test/health": (200, "", "")}),
    )
    assert result.current_milestone["name"] == "Found"
    assert result.current_milestone["overall"] == "works"


def test_milestone_setting_naming_no_checks_is_missing(tmp_path: Path) -> None:
    path = overlay(
        tmp_path,
        "Empty",
        ['- {"id": "a", "name": "A step", "not_built": "nothing exists"}'],
    )
    result = read(path)
    assert result.current_milestone["configured"] is False
    assert "names no checks" in str(result.current_milestone["problem"])
    assert any("MILESTONE SETTING MISSING" in e for e in result.errors)


@pytest.mark.parametrize(
    ("line", "why"),
    [
        (
            '- {"id": "a", "name": "A", "checks": [{"id": "c", "kind": "ssh", "covers": "x"}]}',
            "kind",
        ),
        (
            '- {"id": "a", "name": "A", "checks": [{"id": "c", "kind": "http", "covers": "x"}]}',
            "missing url",
        ),
        ('- {"id": "a", "name": "A"}', "names no checks"),
        ("- {broken", "not valid JSON"),
    ],
)
def test_milestone_setting_bad_shapes_are_named(
    tmp_path: Path, line: str, why: str
) -> None:
    result = read(overlay(tmp_path, "Bad", [line]))
    assert result.current_milestone["configured"] is False
    assert why in str(result.current_milestone["problem"])


def test_blocking_work_kind_must_be_one_the_reader_supports(tmp_path: Path) -> None:
    path = overlay(tmp_path, "Kind", [step("a", "A", http("a", "https://a.test"))])
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "linear_issue_roots", "linear_project"
        ),
        encoding="utf-8",
    )
    assert "blocking_work_kind must be one of" in str(
        read(path).current_milestone["problem"]
    )


def test_the_offline_fixture_overlay_loads_and_parses_the_same_with_a_yaml_reader() -> (
    None
):
    setting, source, problem = node.load_milestone_setting(
        FIXTURES / "milestone_offline.yaml", {}
    )
    assert problem == ""
    assert setting is not None
    assert source.endswith("milestone_offline.yaml")
    yaml = pytest.importorskip("yaml")
    assert (
        yaml.safe_load((FIXTURES / "milestone_offline.yaml").read_text("utf-8"))
        == setting
    )


def test_swapped_milestone_changes_the_report_with_no_code_change(
    tmp_path: Path,
) -> None:
    """The same code, another overlay: another milestone with its own steps, checks and key."""
    ok = fetcher({"https://a.test/health": (200, '{"ok": true}', "")})
    first = overlay(
        tmp_path,
        "Beta launch",
        [
            step(
                "one",
                "The site is up",
                http(
                    "site",
                    "https://a.test/health",
                    expect_json=[{"path": "ok", "equals": True}],
                ),
            )
        ],
    )
    second = overlay(
        tmp_path,
        "Demo for investors",
        [
            step("a", "Login works", http("login", "https://b.test/login")),
            step("b", "Deck loads", http("deck", "https://c.test/deck")),
        ],
    )
    one = read(first, fetch=ok).current_milestone
    result_two = read(second, fetch=fetcher({"https://b.test/login": (200, "", "")}))
    two = result_two.current_milestone
    steps_one = cast(list[dict[str, Any]], one["steps"])
    steps_two = cast(list[dict[str, Any]], two["steps"])
    assert (one["name"], one["overall"], [s["id"] for s in steps_one]) == (
        "Beta launch",
        "works",
        ["one"],
    )
    assert (two["name"], [s["id"] for s in steps_two]) == (
        "Demo for investors",
        ["a", "b"],
    )
    assert two["overall"] == "unread"
    assert steps_two[1]["state"] == "error"
    assert one["milestone_key"] != two["milestone_key"]
    assert "Demo for investors" in "\n".join(result_two.lines)
    assert "Beta launch" not in "\n".join(result_two.lines)


# --- each check kind reads and never guesses -------------------------------------------------


def test_http_check_passes_fails_with_a_plain_reason_and_errors_when_unreadable(
    tmp_path: Path,
) -> None:
    check = http(
        "data",
        "https://x.test/dp",
        expect_json=[{"path": "ok", "equals": True}],
        reason_paths=["gateway.database.error"],
    )
    path = overlay(tmp_path, "Http", [step("s", "S", check)])
    body = '{"ok": false, "gateway": {"database": {"error": "name not known"}}}'
    failing = read(path, fetch=fetcher({"https://x.test/dp": (200, body, "")}))
    steps = cast(list[dict[str, Any]], failing.current_milestone["steps"])
    result = steps[0]["checks"][0]
    assert failing.current_milestone["overall"] == "fails"
    assert result["state"] == "fails"
    assert "data does not answer" in result["reason"]
    assert "name not known" in result["reason"]
    passing = read(
        path, fetch=fetcher({"https://x.test/dp": (200, '{"ok": true}', "")})
    )
    assert passing.current_milestone["overall"] == "works"
    dead = read(path)
    assert dead.current_milestone["overall"] == "unread"
    assert any(e.startswith("milestone step s: data:") for e in dead.errors)


def test_http_check_wrong_status_fails() -> None:
    result = node._check_http(
        http("p", "https://x.test", expect_status=[200]),
        fetcher({"https://x.test": (503, "", "")}),
        "t",
    )
    assert result["state"] == "fails"
    assert "answered 503" in result["reason"]


RUNS = {
    "workflow_runs": [{"created_at": "2026-12-06T18:40:13Z", "conclusion": "success"}]
}


def wf(**more: Any) -> dict[str, Any]:
    return {
        "id": "proof",
        "kind": "workflow_run",
        "repo": "OmniNode-ai/x",
        "workflow": "p.yml",
        "covers": "the proof",
        "plain_fail": "the proof fails",
        **more,
    }


def test_workflow_check_reads_the_newest_completed_run_with_its_age() -> None:
    calls: list[list[str]] = []

    def runner(args: list[str]) -> tuple[int, str, str]:
        calls.append(args)
        return 0, json.dumps(RUNS), ""

    result = node._check_workflow(wf(event="schedule"), runner, NOW, "t")
    assert result["state"] == "works"
    assert result["run_at"] == "2026-12-06T18:40:13Z"
    assert calls[0][0] == "api"
    assert "branch=dev" in calls[0][1]
    assert "event=schedule" in calls[0][1]
    stale = node._check_workflow(wf(max_age_hours=1), runner, NOW, "t")
    assert stale["state"] == "error"
    assert "older than 1 hours" in stale["reason"]
    red = {
        "workflow_runs": [
            {"created_at": "2026-12-06T20:00:00Z", "conclusion": "failure"}
        ]
    }
    failed = node._check_workflow(wf(), lambda _a: (0, json.dumps(red), ""), NOW, "t")
    assert failed["state"] == "fails"
    assert "the proof fails" in failed["reason"]


def test_workflow_check_missing_workflow_is_not_built_and_a_failed_read_is_an_error() -> (
    None
):
    gone = node._check_workflow(
        wf(), lambda _a: (1, "", "gh: Not Found (HTTP 404)"), NOW, "t"
    )
    assert gone["state"] == "not_built"
    broken = node._check_workflow(wf(), lambda _a: (1, "", "HTTP 502"), NOW, "t")
    assert broken["state"] == "error"
    empty = node._check_workflow(
        wf(), lambda _a: (0, '{"workflow_runs": []}', ""), NOW, "t"
    )
    assert empty["state"] == "not_built"


def test_board_probe_check_reads_the_published_probe_states() -> None:
    probe = {
        "id": "p",
        "kind": "board_probe",
        "probe": "c8",
        "covers": "the proof",
        "plain_fail": "the proof fails",
    }
    probes = {
        "c8": {"state": "green", "streak": 3, "last_ok": "2026-12-06T10:00:00Z"},
        "c9": {"state": "red", "streak": 0, "last_ok": "never"},
    }
    assert node._check_board(probe, probes, "t")["state"] == "works"
    assert node._check_board(dict(probe, probe="c9"), probes, "t")["state"] == "fails"
    assert (
        node._check_board(dict(probe, probe="zz"), probes, "t")["state"] == "not_built"
    )
    assert node._check_board(probe, {}, "t")["state"] == "error"


def test_a_step_marked_not_built_makes_the_milestone_not_work(tmp_path: Path) -> None:
    path = overlay(
        tmp_path,
        "Partial",
        [
            step("a", "Up", http("up", "https://a.test")),
            '- {"id": "b", "name": "Connect", "not_built": "no check exists yet"}',
        ],
    )
    result = read(path, fetch=fetcher({"https://a.test": (200, "", "")}))
    steps = cast(list[dict[str, Any]], result.current_milestone["steps"])
    assert steps[1]["state"] == "not_built"
    assert steps[1]["reason"] == "no check exists yet"
    assert result.current_milestone["overall"] == "fails"


# --- the date is read and never required -------------------------------------------------------


SETTING = {
    "date_source": "ledger_ruling",
    "milestone_key": "m-one",
    "blocking_work_ref": "OMN-1",
}


def rulings(*rows: str) -> ModelLedgerReading:
    """A ledger reading with the given RULING rows."""
    return ModelLedgerReading(
        out="ROWS n={} kinds=RULING\n{}\n".format(len(rows), "\n".join(rows))
    )


def test_the_recorded_date_is_the_newest_ruling_for_the_milestone_key() -> None:
    rows = [
        "2026-12-01T10:00:00Z | RULING | lane=a | milestone=m-one | date=2026-12-09 | words",
        "2026-12-03T10:00:00Z | RULING | lane=a | milestone=m-one | date=2026-12-12 | words",
        "2026-12-05T10:00:00Z | RULING | lane=a | milestone=other | date=2026-12-30 | words",
    ]
    assert node.read_milestone_date(SETTING, rulings(*rows))["value"] == "2026-12-12"
    linear = node.read_milestone_date(
        dict(SETTING, date_source="linear_target_date", date_ref="Some project"),
        rulings(),
    )
    assert linear["ref"] == "Some project"
    assert "Linear tools" in linear["note"]


def test_no_recorded_date_is_a_note_that_none_is_required_never_an_estimate() -> None:
    """RULING 2026-12-06T21:01:36Z, amended: no date is required, and no estimate is asked for."""
    none = node.read_milestone_date(SETTING, rulings())
    assert none["value"] == ""
    assert "error" not in none
    assert "need not state one" in none["note"]
    assert "estimate" not in json.dumps(none).lower()


def test_a_ledger_read_that_faults_or_fails_is_an_error_entry_never_no_date() -> None:
    faulted = node.read_milestone_date(
        SETTING,
        ModelLedgerReading(
            out="fault: the read node matched 9 rows and returned 0\nROWS n=0"
        ),
    )
    assert "rulings unread: fault: the read node" in faulted["error"]
    failed = node.read_milestone_date(
        SETTING, ModelLedgerReading(code=2, error="no such file")
    )
    assert "rulings unread: no such file" in failed["error"]
    unasked = node.read_milestone_date(SETTING, None)
    assert "rulings unread" in unasked["error"]


# --- groups of work come only from the milestone's own work (correction 2) ---------------------


class LinearFake:
    """The snapshot node's ancestry read: each ticket's chain, itself first; a ticket it does not know is an empty chain."""

    def __init__(self, chains: dict[str, list[str]]) -> None:
        self.chains = chains
        self.calls: list[list[str]] = []

    def __call__(self, tickets: list[str], env: dict[str, str]) -> dict[str, list[str]]:
        self.calls.append(list(tickets))
        assert env["LINEAR_API_KEY"] == "k"
        return {t: self.chains.get(t, []) for t in tickets}


def linear_answer(chains: dict[str, list[str]]) -> LinearFake:
    return LinearFake(chains)


def work_of(
    tmp_path: Path, linear: Any, merged: dict[str, int], **more: Any
) -> ModelStandupMilestoneResult:
    path = overlay(tmp_path, "Work", [step("a", "A", http("a", "https://a.test"))])
    return read(
        path,
        fetch=fetcher({"https://a.test": (200, "", "")}),
        linear=linear,
        env={"LINEAR_API_KEY": "k"},
        merged_by_ticket=merged,
        merged_total=sum(merged.values()) + more.pop("unticketed", 0),
        **more,
    )


def test_only_merged_changes_under_the_blocking_roots_count(tmp_path: Path) -> None:
    """A ticket under a root, at any depth, is the milestone's; the roots themselves are; other work is not."""
    linear = linear_answer(
        {
            "OMN-10": ["OMN-10", "OMN-5", "OMN-1"],
            "OMN-11": ["OMN-11", "OMN-2"],
            "OMN-12": ["OMN-12", "OMN-1"],
            "OMN-90": ["OMN-90", "OMN-80"],
            "OMN-91": ["OMN-91"],
        }
    )
    merged = {"OMN-10": 3, "OMN-11": 2, "OMN-12": 4, "OMN-90": 20, "OMN-91": 11}
    result = work_of(tmp_path, linear, merged, unticketed=7)
    work = result.milestone_work
    assert work["read"] is True
    assert work["roots"] == ["OMN-1", "OMN-2"]
    assert work["linked_changes"] == 9
    assert work["merged_total"] == 47
    assert work["linked_tickets"] == {
        "OMN-10": "OMN-1",
        "OMN-11": "OMN-2",
        "OMN-12": "OMN-1",
    }
    assert any("9 of 47 merged changes" in line for line in result.lines)
    assert not result.errors


def test_a_root_ticket_that_merged_work_counts(tmp_path: Path) -> None:
    result = work_of(tmp_path, linear_answer({"OMN-1": ["OMN-1"]}), {"OMN-1": 2})
    assert result.milestone_work["linked_changes"] == 2


def test_factory_work_alone_links_nothing(tmp_path: Path) -> None:
    """The 2026-12-06 test draft's groups were factory work; with only that merged, nothing is the milestone's."""
    linear = linear_answer(
        {"OMN-90": ["OMN-90", "OMN-80"], "OMN-91": ["OMN-91", "OMN-81"]}
    )
    result = work_of(tmp_path, linear, {"OMN-90": 12, "OMN-91": 10})
    assert result.milestone_work["read"] is True
    assert result.milestone_work["linked_changes"] == 0


def test_no_linear_key_is_an_unread_count_not_a_guess(tmp_path: Path) -> None:
    path = overlay(tmp_path, "Nokey", [step("a", "A", http("a", "https://a.test"))])
    result = read(path, merged_by_ticket={"OMN-10": 3}, merged_total=3)
    assert result.milestone_work["read"] is False
    assert "LINEAR_API_KEY is not set" in str(result.milestone_work["error"])
    assert any(e.startswith("milestone work:") for e in result.errors)
    assert "NOT READ" in "\n".join(result.lines)


def test_a_linear_that_does_not_answer_is_an_unread_count(tmp_path: Path) -> None:
    result = work_of(tmp_path, no_linear, {"OMN-10": 1})
    assert result.milestone_work["read"] is False
    assert "Linear did not answer (Linear is not used" in str(
        result.milestone_work["error"]
    )


def test_a_ticket_linear_cannot_place_is_named_and_not_counted(tmp_path: Path) -> None:
    linear = linear_answer({"OMN-10": ["OMN-10", "OMN-1"]})
    result = work_of(tmp_path, linear, {"OMN-10": 2, "OMN-404": 5})
    assert result.milestone_work["linked_changes"] == 2
    assert result.milestone_work["unread_tickets"] == ["OMN-404"]
    assert any("could not place OMN-404" in e for e in result.errors)


def test_nothing_merged_reads_zero_without_asking_linear(tmp_path: Path) -> None:
    result = work_of(tmp_path, no_linear, {}, unticketed=0)
    assert result.milestone_work["read"] is True
    assert result.milestone_work["linked_changes"] == 0


def test_only_ticket_ids_reach_the_query(tmp_path: Path) -> None:
    """A title-derived key is only ever an id of the form ABC-123; anything else is dropped before the query."""
    linear = linear_answer({"OMN-10": ["OMN-10", "OMN-1"]})
    work_of(tmp_path, linear, {"OMN-10": 1, 'OMN-1") { x } #': 5})
    assert linear.calls == [["OMN-10"]]


# --- Still blocked is read live ------------------------------------------------------------------


def reading(**more: Any) -> dict[str, object]:
    return {
        "ref": "alpha_service#2281",
        "state": "OPEN",
        "rows": [],
        "required": ["ci"],
        "review": None,
        **more,
    }


def blockers_of(*readings: dict[str, object]) -> list[dict[str, Any]]:
    errors: list[str] = []
    return node.classify_blockers(list(readings), errors)


def test_still_blocked_live_a_merged_change_blocks_nothing() -> None:
    [blocker] = blockers_of(
        reading(
            state="MERGED",
            rows=[["ci", "completed", "failure", "t"]],
            review={"decision": "REVIEW_REQUIRED", "requested": ["someone"]},
        )
    )
    assert blocker["blocking"] is False
    assert "already merged" in blocker["reason"]
    assert blocker["named_people"] == []


def test_still_blocked_live_a_pending_required_check_is_not_a_blocker() -> None:
    rows = [["ci", "in_progress", "", "t"], ["lint", "completed", "success", "t"]]
    [blocker] = blockers_of(
        reading(
            rows=rows,
            required=["ci", "lint"],
            review={"decision": "REVIEW_REQUIRED", "requested": []},
        )
    )
    assert blocker["blocking"] is False
    assert "not a blocker" in blocker["reason"]
    assert blocker["pending_required"] == ["ci"]


def test_still_blocked_live_only_a_required_failing_check_counts() -> None:
    rows = [["ci", "completed", "success", "t"], ["extra", "completed", "failure", "t"]]
    [fine] = blockers_of(reading(rows=rows))
    assert fine["blocking"] is False
    [red] = blockers_of(reading(rows=[["ci", "completed", "failure", "t"]]))
    assert red["blocking"] is True
    assert red["failing_required"] == ["ci"]


def test_still_blocked_live_a_review_names_only_who_the_reading_names() -> None:
    rows = [["ci", "completed", "success", "t"]]
    [waiting] = blockers_of(
        reading(
            rows=rows,
            review={"decision": "REVIEW_REQUIRED", "requested": ["reviewer-one"]},
        )
    )
    assert waiting["blocking"] is True
    assert waiting["named_people"] == ["reviewer-one"]
    [nobody] = blockers_of(
        reading(rows=rows, review={"decision": "REVIEW_REQUIRED", "requested": []})
    )
    assert nobody["blocking"] is False
    assert nobody["named_people"] == []
    [unread] = blockers_of(
        reading(rows=rows, review=None, why_review="not the operator's own PR")
    )
    assert unread["blocking"] is False
    assert "review state not read: not the operator's own PR" in unread["reason"]


def test_still_blocked_live_changes_requested_and_conflicts_block() -> None:
    rows = [["ci", "completed", "success", "t"]]
    [asked] = blockers_of(reading(rows=rows, review={"decision": "CHANGES_REQUESTED"}))
    assert asked["blocking"] is True
    assert asked["reason"] == "changes were requested"
    [dirty] = blockers_of(reading(rows=rows, review={"merge_state": "DIRTY"}))
    assert dirty["reason"] == "the branch conflicts with its base"


def test_still_blocked_live_an_unreadable_change_is_an_error_not_a_guess() -> None:
    errors: list[str] = []
    out = node.classify_blockers(
        [
            reading(ref="gone#9", refusal="gone#9 is not in the state"),
            reading(ref="not a ref"),
        ],
        errors,
    )
    assert out == []
    assert len(errors) == 2
    assert errors[0].startswith("blocker OmniNode-ai/gone#9:")
    assert "PR-STATE REFUSED" in errors[0]


def test_the_blockers_ride_through_the_handler(tmp_path: Path) -> None:
    path = overlay(tmp_path, "Rides", [step("a", "A", http("a", "https://a.test"))])
    result = read(path, pr_readings=[reading(state="MERGED")])
    assert result.blockers[0]["number"] == 2281
    assert any(line.startswith("blocker alpha_service#2281") for line in result.lines)


# --- the command line ------------------------------------------------------------------------------


def test_the_cli_reads_one_request_and_prints_one_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = overlay(
        tmp_path,
        "Cli",
        [
            step(
                "a",
                "A",
                {
                    "id": "p",
                    "kind": "board_probe",
                    "probe": "c8",
                    "covers": "the proof",
                },
            )
        ],
    )
    request = {
        "overlay": str(path),
        "now": NOW_TEXT,
        "board_probes": {"c8": {"state": "green", "last_ok": "x"}},
    }
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(request).encode()))
    )
    assert main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["current_milestone"]["overall"] == "works"
    assert set(result) == {
        "p0",
        "current_milestone",
        "milestone_work",
        "blockers",
        "errors",
        "lines",
    }


@pytest.mark.parametrize("raw", [b"not json", b'{"unknown_field": 1}', b"\xff"])
def test_the_cli_refuses_an_invalid_request(raw: bytes) -> None:
    done = subprocess.run(
        [sys.executable, "-B", "-m", "omnimarket.nodes.node_standup_milestone_effect"],
        input=raw,
        capture_output=True,
        check=False,
    )
    assert done.returncode == 2
    assert b"cannot read the request" in done.stderr
    assert b"Traceback" not in done.stderr


# --- the ledger reader and the overlay roots ------------------------------------------------------------------


def test_the_callers_ledger_reader_is_asked_for_the_milestones_key(
    tmp_path: Path,
) -> None:
    asked: list[tuple[list[str], str]] = []

    def ledger(reader: list[str], grep: str) -> tuple[int, str, str]:
        asked.append((reader, grep))
        return (
            0,
            "2026-12-03T10:00:00Z | RULING | lane=a | milestone=ledger | date=2026-12-12 | words\n",
            "",
        )

    path = overlay(tmp_path, "Ledger", [step("a", "A", http("a", "https://a.test"))])
    handler = create_handler_standup_milestone(no_gh, fetcher({}), no_linear, ledger)
    result = handler.handle(
        ModelStandupMilestoneRequest(
            overlay=str(path), now=NOW_TEXT, ledger_reader=["python3", "onex_ledger.py"]
        )
    )
    assert asked == [(["python3", "onex_ledger.py"], "milestone=ledger")]
    date = cast(dict[str, Any], result.current_milestone["date"])
    assert date["value"] == "2026-12-12"


def test_no_ledger_reader_and_no_reading_is_an_error_entry_not_no_date(
    tmp_path: Path,
) -> None:
    path = overlay(tmp_path, "Nolater", [step("a", "A", http("a", "https://a.test"))])
    date = read(path).current_milestone["date"]
    assert "rulings unread" in str(date)


def test_the_default_ledger_reader_runs_the_callers_command_with_the_query_arguments() -> (
    None
):
    code, out, error = node.ledger_runner(
        [sys.executable, "-c", "import sys; print(' '.join(sys.argv[1:]))"],
        "milestone=k",
    )
    assert code == 0, error
    assert out.strip() == "query --kind RULING --grep milestone=k --limit 20 --cut 4000"
    assert node.ledger_runner(["/no/such/reader"], "x")[0] == 1


def test_a_setting_is_only_found_through_the_named_roots(tmp_path: Path) -> None:
    """No overlay root is guessed: with none named, the setting is missing and the message names how to name one."""
    result = read(None, env={})
    assert (
        "ONEX_SKILL_OVERLAY_ROOTS and ONEX_STANDUP_MILESTONE_OVERLAY are unset"
        in str(result.current_milestone["problem"])
    )


# --- the P0 list the people decided (OMN-27788, RULING 2026-12-17T15:49:29Z) -----------------------------------


P0_TWO = (
    "p0_items:\n"
    '- {"id": "dev", "name": "Delegation works on dev", "keywords": ["on dev"], "when": "today", "check_ids": ["health"]}\n'
    '- {"id": "prod", "name": "Delegation works in production", "keywords": ["production"], "when": "tomorrow, if dev testing passes", '
    '"not_built": "no check reads production yet"}\n'
    "fast_follow:\n"
    '- {"id": "key-leak", "name": "Key-leak testing", "keywords": ["key-leak"]}\n'
)


def p0_read(
    tmp_path: Path, extra: str, status: int = 200
) -> ModelStandupMilestoneResult:
    path = overlay(
        tmp_path,
        "P0 test",
        [step("up", "Up", http("health", "https://a.test/health"))],
        extra,
    )
    return read(path, fetch=fetcher({"https://a.test/health": (status, "", "")}))


def test_p0_items_carry_the_live_state_of_the_checks_they_name(tmp_path: Path) -> None:
    result = p0_read(tmp_path, P0_TWO)
    p0 = cast(dict[str, Any], result.p0)
    assert p0["configured"] is True
    states = {i["id"]: i["state"] for i in p0["items"]}
    assert states == {"dev": "works", "prod": "not_built"}
    prod = next(i for i in p0["items"] if i["id"] == "prod")
    assert prod["reason"] == "no check reads production yet"
    assert [f["id"] for f in p0["fast_follow"]] == ["key-leak"]
    assert not result.errors


def test_a_failing_check_makes_its_p0_item_fail_with_the_checks_own_reason(
    tmp_path: Path,
) -> None:
    result = p0_read(tmp_path, P0_TWO, status=503)
    dev = next(i for i in cast(dict[str, Any], result.p0)["items"] if i["id"] == "dev")
    assert dev["state"] == "fails"
    assert "answered 503" in dev["reason"]


def test_the_report_facts_lead_with_the_p0_list_before_the_milestone(
    tmp_path: Path,
) -> None:
    lines = p0_read(tmp_path, P0_TWO).lines
    assert lines[0].startswith("P0 (decided by people;")
    assert any(
        "prod Delegation works in production (tomorrow, if dev testing passes): NOT_BUILT"
        in x
        for x in lines
    )
    assert any("fast follow, not a blocker: Key-leak testing" in x for x in lines)
    assert next(i for i, x in enumerate(lines) if x.startswith("current milestone")) > 2


def test_a_missing_p0_list_is_loud_never_an_empty_list_that_passes(
    tmp_path: Path,
) -> None:
    result = p0_read(tmp_path, "")
    assert result.p0["configured"] is False
    assert any(
        e.startswith(
            "P0 LIST UNREAD: the standup_milestone overlay declares no p0_items"
        )
        for e in result.errors
    )
    assert result.lines[0].startswith("P0 list: SETTING MISSING")


def test_a_p0_item_naming_an_undeclared_check_is_an_error(tmp_path: Path) -> None:
    extra = (
        "p0_items:\n"
        '- {"id": "dev", "name": "Delegation works on dev", "keywords": ["on dev"], "check_ids": ["nope"]}\n'
    )
    result = p0_read(tmp_path, extra)
    assert cast(dict[str, Any], result.p0)["items"][0]["state"] == "error"
    assert any(
        "names checks the milestone does not declare: nope" in e for e in result.errors
    )


def test_an_item_with_no_check_and_no_reason_is_refused(tmp_path: Path) -> None:
    extra = 'p0_items:\n- {"id": "dev", "name": "Delegation works on dev", "keywords": ["dev"]}\n'
    result = p0_read(tmp_path, extra)
    assert result.p0["configured"] is False
    assert "p0_items" in str(result.p0["problem"])


def test_the_settings_store_wins_over_the_overlay_file() -> None:
    """A store that holds the overlay is the source; the overlay file only bootstraps while the store holds no record."""
    import asyncio

    class FakeStore:
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            await asyncio.sleep(0)
            assert overlay_id == "standup_milestone"
            return {
                "document": {
                    "p0_items": [
                        {
                            "id": "prod",
                            "name": "Delegation works in production",
                            "keywords": ["production"],
                            "not_built": "no check reads production yet",
                        }
                    ]
                }
            }

    p0 = node.read_p0(None, {}, store=cast(Any, FakeStore()))
    assert p0["configured"] is True
    assert [i["id"] for i in p0["items"]] == ["prod"]


def test_the_overlay_file_the_settings_command_rewrites_still_loads(
    tmp_path: Path,
) -> None:
    """`onex settings set` rewrites an overlay's local file with a YAML dump (block style, indented); the reader keeps working."""
    import yaml

    source = overlay(
        tmp_path,
        "Rewritten",
        [step("up", "Up", http("health", "https://a.test/health"))],
        P0_TWO,
    )
    rewritten = tmp_path / "rewritten.yaml"
    rewritten.write_text(
        "# set by the settings command\n"
        + yaml.safe_dump(
            yaml.safe_load(source.read_text(encoding="utf-8")), sort_keys=False
        ),
        encoding="utf-8",
    )
    assert "\n  " in rewritten.read_text(
        encoding="utf-8"
    )  # indented, as the dump writes it
    result = read(rewritten, fetch=fetcher({"https://a.test/health": (200, "", "")}))
    assert result.current_milestone["name"] == "Rewritten"
    assert [i["id"] for i in cast(dict[str, Any], result.p0)["items"]] == [
        "dev",
        "prod",
    ]


def test_read_p0_answers_a_dict_that_does_not_pass_as_configured_without_a_list() -> (
    None
):
    from omnimarket.nodes.node_standup_milestone_effect.container.container_standup_milestone_effect import (
        read_p0,
    )

    p0 = read_p0({})
    assert isinstance(p0, dict)
    assert p0.get("configured") is not True


def hand_run_runner(conclusion: str | None, at: str = "2026-12-06T20:00:00Z") -> Any:
    """A listing empty for the declared event, holding one hand run without it."""

    def runner(args: list[str]) -> tuple[int, str, str]:
        if "event=" in args[1] or conclusion is None:
            return 0, '{"workflow_runs": []}', ""
        run = {"created_at": at, "conclusion": conclusion, "event": "workflow_dispatch"}
        return 0, json.dumps({"workflow_runs": [run]}), ""

    return runner


def test_workflow_check_hand_run_failed_dispatch_reads_fails() -> None:
    result = node._check_workflow(
        wf(event="schedule"), hand_run_runner("failure"), NOW, "t"
    )
    assert result["state"] == "fails"
    assert "workflow_dispatch" in result["reason"]
    assert "2026-12-06T20:00:00Z" in result["reason"]
    assert "the proof fails" in result["reason"]


def test_workflow_check_hand_run_passed_dispatch_reads_not_built() -> None:
    result = node._check_workflow(
        wf(event="schedule"), hand_run_runner("success"), NOW, "t"
    )
    assert result["state"] == "not_built"
    assert "workflow_dispatch" in result["reason"]


def test_workflow_check_hand_run_empty_branch_reads_not_built() -> None:
    result = node._check_workflow(wf(event="schedule"), hand_run_runner(None), NOW, "t")
    assert result["state"] == "not_built"


def test_workflow_check_hand_run_failed_but_older_than_max_age_reads_error() -> None:
    result = node._check_workflow(
        wf(event="schedule", max_age_hours=1),
        hand_run_runner("failure", "2026-12-06T18:00:00Z"),
        NOW,
        "t",
    )
    assert result["state"] == "error"
    assert "older than 1 hours" in result["reason"]


# --- the P0 items' own checks, declared as a setting (OMN-28115) -------------------------------------------------

P0_CHECKS = (
    "p0_items:\n"
    '- {"id": "staging", "name": "Delegation works on staging", "keywords": ["staging"], "check_ids": ["staging-delegation"]}\n'
    '- {"id": "production", "name": "Delegation works in production", "keywords": ["production"], "check_ids": ["prod-deploy"]}\n'
    "p0_checks:\n"
    '- {"id": "staging-delegation", "kind": "workflow_run", "repo": "OmniNode-ai/x", "workflow": "staging.yml", "event": "schedule", '
    '"covers": "a delegation through the staging gateway reaches its routing record", "plain_fail": "a delegation on staging does not complete"}\n'
    '- {"id": "prod-deploy", "kind": "board_probe", "probe": "deploy-onex-prod", '
    '"covers": "the cloud is deployed on production", "plain_fail": "the cloud is not deployed on production"}\n'
)


def p0_checks_read(
    tmp_path: Path, conclusion: str, probes: dict[str, Any] | None = None
) -> ModelStandupMilestoneResult:
    path = overlay(
        tmp_path,
        "P0 checks",
        [step("up", "Up", http("health", "https://a.test/health"))],
        P0_CHECKS,
    )
    run = {"created_at": "2026-12-06T20:00:00Z", "conclusion": conclusion}

    def runner(args: list[str]) -> tuple[int, str, str]:
        return 0, json.dumps({"workflow_runs": [run]}), ""

    return read(
        path,
        runner=runner,
        fetch=fetcher({"https://a.test/health": (200, "", "")}),
        board_probes=probes
        if probes is not None
        else {"deploy-onex-prod": {"state": "red", "last_ok": "2026-09-19"}},
    )


def test_a_p0_item_takes_its_state_from_a_declared_p0_check(tmp_path: Path) -> None:
    p0 = cast(dict[str, Any], p0_checks_read(tmp_path, "failure").p0)
    by_id = {i["id"]: i for i in p0["items"]}
    assert by_id["staging"]["state"] == "fails"
    assert "a delegation on staging does not complete" in by_id["staging"]["reason"]
    assert "newest run failure at 2026-12-06T20:00:00Z" in by_id["staging"]["reason"]
    assert by_id["production"]["state"] == "fails"
    assert "the cloud is not deployed on production" in by_id["production"]["reason"]
    assert "last passed 2026-09-19" in by_id["production"]["reason"]


def test_a_passing_p0_check_makes_its_item_work_with_what_it_covers(
    tmp_path: Path,
) -> None:
    result = p0_checks_read(
        tmp_path,
        "success",
        {"deploy-onex-prod": {"state": "green", "last_ok": "2026-12-06"}},
    )
    items = {i["id"]: i for i in cast(dict[str, Any], result.p0)["items"]}
    assert items["staging"]["state"] == "works"
    assert (
        items["staging"]["reason"]
        == "a delegation through the staging gateway reaches its routing record"
    )
    assert items["production"]["state"] == "works"
    assert not result.errors


def test_a_p0_check_never_changes_the_milestones_own_state(tmp_path: Path) -> None:
    result = p0_checks_read(tmp_path, "failure")
    assert result.current_milestone["overall"] == "works"
    assert [s["id"] for s in result.current_milestone["steps"]] == ["up"]


def test_a_p0_check_that_shares_an_id_with_a_step_check_is_an_error(
    tmp_path: Path,
) -> None:
    extra = (
        "p0_items:\n"
        '- {"id": "dev", "name": "Delegation works on dev", "keywords": ["on dev"], "check_ids": ["health"]}\n'
        "p0_checks:\n"
        '- {"id": "health", "kind": "board_probe", "probe": "x", "covers": "a probe"}\n'
    )
    result = p0_read(tmp_path, extra)
    assert any(
        "the id health is also a check of a milestone step" in e for e in result.errors
    )


def test_read_p0_carries_the_checks_of_the_store_document() -> None:
    import asyncio

    class FakeStore:
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            await asyncio.sleep(0)
            return {
                "document": {
                    "p0_items": [
                        {
                            "id": "production",
                            "name": "Delegation works in production",
                            "keywords": ["production"],
                            "check_ids": ["prod-deploy"],
                        }
                    ],
                    "p0_checks": [
                        {
                            "id": "prod-deploy",
                            "kind": "board_probe",
                            "probe": "deploy-onex-prod",
                            "covers": "the cloud is deployed on production",
                        }
                    ],
                }
            }

    p0 = node.read_p0(None, {}, store=cast(Any, FakeStore()))
    assert [c["id"] for c in p0["checks"]] == ["prod-deploy"]
    assert p0["checks"][0]["probe"] == "deploy-onex-prod"


# --- the newest RSD version row ends the lines (OMN-28205) ------------------------------------


def _rsd_row(at: str, share: str) -> str:
    return (
        f"{at} | STATUS | lane=rsd-arm-outcomes | state=rsd-versions "
        f"| version rsd=2 tickets=1; share={share} | rsd versions verdict; verdict=none; needed | req=x"
    )


def _rsd_lines(
    tmp_path: Path, answer: tuple[int, str, str] | None, *, configured: bool = True
) -> list[str]:
    asked: list[str] = []

    def rows(reader: list[str], grep: str, since: str) -> tuple[int, str, str]:
        asked.append(f"{grep} {since}")
        assert answer is not None
        return answer

    handler = create_handler_standup_milestone(
        no_gh, fetcher({}), no_linear, lambda _r, _g: (0, "", ""), rsd_rows=rows
    )
    up = step("a", "A", http("a", "https://a.test"))
    result = handler.handle(
        ModelStandupMilestoneRequest(
            overlay=str(overlay(tmp_path, "Rsd", [up])) if configured else None,
            now=NOW_TEXT,
            ledger_reader=[] if answer is None else ["reader"],
        )
    )
    if answer is not None:
        assert asked == ["state=rsd-versions 2026-12-05T19:00:00Z"]
    return result.lines


@pytest.mark.parametrize("configured", [True, False])
def test_rsd_versions_newest_row_ends_the_lines(
    tmp_path: Path, configured: bool
) -> None:
    out = "\n".join(
        (
            "ROWS n=3",
            _rsd_row("2026-12-05T20:00:00Z", "0.1000"),
            _rsd_row("2026-12-06T20:00:00Z", "0.2000"),
            # a row that only quotes the state is not a version row
            "2026-12-06T20:30:00Z | MSG | from=x | text about state=rsd-versions",
        )
    )
    lines = _rsd_lines(tmp_path, (0, out, ""), configured=configured)
    assert lines[-3:] == [
        "rsd versions, row of 2026-12-06T20:00:00Z:",
        "  rsd=2 tickets=1; share=0.2000",
        "  rsd versions verdict; verdict=none; needed",
    ]


def test_rsd_versions_says_when_none_was_written_in_26_hours(tmp_path: Path) -> None:
    old = _rsd_row("2026-12-05T18:59:59Z", "0.1000")  # 26 hours and a second before NOW
    for out in (old, "ROWS n=0"):
        lines = _rsd_lines(tmp_path, (0, out, ""))
        assert lines[-1] == "rsd versions: no row was written in the last 26 hours"
    just = _rsd_row("2026-12-05T19:00:00Z", "0.3000")
    assert "  rsd=2 tickets=1; share=0.3000" in _rsd_lines(tmp_path, (0, just, ""))


def test_rsd_versions_unread_ledger_is_not_reported_as_no_row(tmp_path: Path) -> None:
    for answer in ((1, "", "boom"), (0, "fault: no source", ""), None):
        assert _rsd_lines(tmp_path, answer)[-1].startswith("rsd versions: unread, ")


def test_rsd_versions_default_read_asks_for_the_writers_lane_and_window(
    tmp_path: Path,
) -> None:
    kept = tmp_path / "argv.txt"
    script = f"import sys, pathlib; pathlib.Path({str(kept)!r}).write_text(' '.join(sys.argv[1:]))"
    handler = create_handler_standup_milestone(no_gh, fetcher({}), no_linear)
    handler.handle(
        ModelStandupMilestoneRequest(
            env={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)},
            now=NOW_TEXT,
            ledger_reader=[sys.executable, "-c", script],
        )
    )
    writer = yaml.safe_load(
        (
            Path(node.__file__).parents[2]
            / "node_rsd_arm_outcomes_compute"
            / "contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert kept.read_text(encoding="utf-8") == (
        f"query --kind STATUS --lane {writer['ledger_append']['lane']} --grep state=rsd-versions "
        "--since 2026-12-05T19:00:00Z --limit 20 --cut 4000"
    )
