# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the whole-line verdict a fill producer asks before it writes a queue line."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    batch_verdicts,
    park_key,
    row_verdict,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T10:00:00Z"
HOUR_AGO = "2026-12-17T09:00:00Z"
TWO_DAYS_AGO = "2026-12-15T09:00:00Z"
TREE = frozenset({"src/pkg/mod.py", "src/pkg/sub/other.py"})
CRITERIA = frozenset(
    {"AC1: the door refuses an unsited row -- falsifier: pytest -k door"}
)
QUOTE_ONLY = (
    "ticket-criteria: OMN-1\n"
    "> AC1: the  door refuses an unsited row -- falsifier: pytest -k door"
)
QUOTE = QUOTE_ONLY + "\nproves: AC1"
SITE = "fix-site: pkg@dev:src/pkg/mod.py"
LAB_NODE = "node_lab_" + "fill_effect"
LAB_HOST = "h" + "2" + "02"


def _tree(repo: str, base: str) -> frozenset[str]:
    return TREE


def _kw(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "live_criteria": CRITERIA,
        "base_tree": _tree,
        "public_repos": frozenset({"pubrepo"}),
        "parked": {},
        "now": NOW,
    }
    kw.update(over)
    return kw


def _verdict(
    brief: str, ticket: str = "OMN-1", repo: str = "pkg", **over: Any
) -> tuple[str, ...]:
    return row_verdict(ticket, repo, "-", brief, **_kw(**over))


def _has(result: tuple[str, ...], code: str) -> bool:
    return any(item.startswith(code) for item in result)


def test_fill_line_site_door_read_only_row_needs_marker() -> None:
    brief = "Read the lane report and summarise it."
    assert _has(_verdict(brief), "SITE-UNDECLARED")
    assert _verdict("kind: analysis\n" + brief) == ()


def test_fill_line_site_door_code_row_with_site_and_criteria_passes() -> None:
    assert _verdict(f"{SITE}\n{QUOTE}\nfix it") == ()


def test_fill_line_site_declared_path_must_exist_at_base() -> None:
    result = _verdict(f"fix-site: pkg@dev:src/pkg/missing.py\n{QUOTE}")
    assert _has(result, "SITE-UNDECLARED")


def test_fill_line_site_declared_creates_needs_parent_directory() -> None:
    assert (
        _verdict(f"creates: pkg@dev:src/pkg/sub/new.py\nSearch: src/pkg; NEW\n{QUOTE}")
        == ()
    )
    assert _has(
        _verdict(f"creates: pkg@dev:src/nowhere/new.py\n{QUOTE}"), "SITE-UNDECLARED"
    )


def test_fill_line_site_declared_criteria_must_match_live_text() -> None:
    edited = f"{SITE}\nticket-criteria: OMN-1\n> AC1: edited"
    assert _has(_verdict(edited), "CRITERIA-UNQUOTED")
    assert _has(_verdict(SITE), "CRITERIA-UNQUOTED")
    assert _has(
        _verdict(f"{SITE}\n{QUOTE}", live_criteria=frozenset()), "NEEDS-CRITERIA"
    )


def test_fill_line_site_parked_ticket_row_parks_once_and_edit_unparks() -> None:
    brief = "Fix the thing the ticket describes.\n" + QUOTE
    assert _has(_verdict(brief), "SITE-UNDECLARED")
    key = park_key("OMN-1", "-", brief)
    parked = {key: HOUR_AGO}
    second = _verdict(brief, parked=parked)
    assert len(second) == 1
    assert second[0].startswith("PARKED ")
    assert "SITE-UNDECLARED" in second[0]
    edited = _verdict(brief + "\nmore text", parked=parked)
    assert _has(edited, "SITE-UNDECLARED")
    assert not _has(edited, "PARKED")
    assert _has(_verdict(brief, parked={key: TWO_DAYS_AGO}), "SITE-UNDECLARED")
    assert not _has(_verdict(brief, parked={key: TWO_DAYS_AGO}), "PARKED")
    assert key != park_key("OMN-2", "-", brief)


def test_fill_line_site_parked_key_ignores_line_name() -> None:
    key = park_key("OMN-1", "-", "brief")
    assert len(key) == 40
    kw = _kw(parked={key: HOUR_AGO})
    for name in ("q-a", "q-b"):
        rows = [[name, "OMN-1", "pkg", "-", "-", "brief", "sonnet"]]
        result = batch_verdicts(rows, **kw)
        assert result[0][1][0].startswith("PARKED ")


def test_fill_line_site_door_public_repo_lab_names() -> None:
    quote = f"AC1: the door refuses an unsited row {LAB_NODE}"
    brief = (
        f"fix-site: pubrepo@dev:src/pkg/{LAB_NODE}/mod.py\n"
        f"ticket-criteria: OMN-1\n> {quote}\nproves: AC1"
    )
    kw: dict[str, Any] = {
        "repo": "pubrepo",
        "base_tree": lambda _r, _b: frozenset({f"src/pkg/{LAB_NODE}/mod.py"}),
        "live_criteria": frozenset({quote}),
    }
    assert _verdict(brief, **kw) == ()
    assert _has(_verdict(brief + f"\nrun it on {LAB_NODE}", **kw), "PUBLIC-LAB")
    assert _has(_verdict(brief + f"\nrun it on {LAB_HOST}", **kw), "PUBLIC-LAB")
    # a private repo may name them
    assert not _has(_verdict(f"{SITE}\n{QUOTE}\non {LAB_HOST}"), "PUBLIC-LAB")


def test_fill_line_site_door_umbrella_ticket_refused_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-19998")
    result = _verdict(f"{SITE}\n{QUOTE}", ticket="OMN-19998")
    assert any("umbrella ticket OMN-19998" in item for item in result)


def test_fill_line_site_door_every_problem_in_one_call() -> None:
    result = _verdict(f"fix it\nrun on {LAB_HOST}", repo="pubrepo")
    assert _has(result, "SITE-UNDECLARED")
    assert _has(result, "CRITERIA-UNQUOTED")
    assert _has(result, "PUBLIC-LAB")


def test_fill_line_site_door_scratch_path_is_mac_bound() -> None:
    path = "/scratch/work/reports/report.md"
    assert _has(_verdict(f"{SITE}\n{QUOTE}\nsee {path}"), "MAC-BOUND")
    quoted = frozenset({f"AC1: see {path}"})
    brief = f"{SITE}\nticket-criteria: OMN-1\n> AC1: see {path}\nproves: AC1"
    assert not _has(_verdict(brief, live_criteria=quoted), "MAC-BOUND")


def test_fill_line_site_door_batch_returns_one_pair_per_row() -> None:
    good = f"{SITE}\n{QUOTE}".replace("\n", "\\n")
    rows: list[list[str]] = [
        ["q-1", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["q-2", "OMN-1"],
        ["", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["# comment"],
        ["q-1", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["q-3", "OMN-1", "pkg", "-", "-", "no site", "sonnet"],
        ["q-4", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        [],
    ]
    result = batch_verdicts(rows, **_kw())
    assert len(result) == len(rows) == 8
    names = [name for name, _ in result]
    assert names == ["q-1", "q-2", "", "# comment", "q-1", "q-3", "q-4", ""]
    assert result[0][1] == ()
    assert result[1][1]
    assert result[2][1]
    assert result[3][1]
    assert result[4][1] == ("DUPLICATE q-1",)
    assert _has(result[5][1], "SITE-UNDECLARED")
    assert result[6][1] == ()
    assert result[7][1]


APPEND = "onex ticket append-criteria OMN-1 --label AC2 --line-file f.txt"


def test_fit_missing_proves_is_refused() -> None:
    result = _verdict(f"{SITE}\n{QUOTE_ONLY}")
    assert len(result) == 1
    assert result[0].startswith("CRITERIA-FIT")
    for text in (
        "OMN-1",
        "proves: AC<n>",
        "`appends-criterion: ACn`",
        "onex ticket append-criteria OMN-1 --label ACn --line-file",
    ):
        assert text in result[0]


def test_fit_declared_is_accepted() -> None:
    assert _verdict(f"{SITE}\n{QUOTE}") == ()
    assert not _has(
        _verdict(f"{SITE}\n{QUOTE_ONLY}\nappends-criterion: AC2\n{APPEND}"),
        "CRITERIA-FIT",
    )
    assert _verdict("kind: analysis\n" + QUOTE_ONLY) == ()
    assert _has(
        _verdict(f"{SITE}\n{QUOTE_ONLY}\nappends-criterion: AC2"), "CRITERIA-FIT"
    )


def test_fit_unquoted_label_is_refused() -> None:
    result = _verdict(f"{SITE}\n{QUOTE_ONLY}\nproves: AC1, AC9")
    assert len(result) == 1
    assert result[0].startswith("CRITERIA-FIT")
    assert "AC9" in result[0]
    assert "not a label of the quote (AC1)" in result[0]
    assert not _has(_verdict(f"{SITE}\n{QUOTE_ONLY}\nproves: AC1"), "CRITERIA-FIT")


def test_fit_recorded_six_lines() -> None:
    texts = [f"AC{n}: criterion {n} -- falsifier: pytest -k c{n}" for n in range(1, 6)]
    quote = "ticket-criteria: OMN-1\n" + "\n".join(f"> {t}" for t in texts)

    def rows(extra: str) -> list[list[str]]:
        brief = f"{SITE}\n{quote}{extra}".replace("\n", "\\n")
        return [[f"q-{n}", "OMN-1", "pkg", "-", "-", brief, "sonnet"] for n in range(6)]

    kw = _kw(live_criteria=frozenset(texts))
    bare = batch_verdicts(rows(""), **kw)
    assert [sum(i.startswith("CRITERIA-FIT") for i in r) for _, r in bare] == [1] * 6
    assert all(r == () for _, r in batch_verdicts(rows("\nproves: AC1"), **kw))


SCRATCH_PATH = "/scratch/work/reports/failure.md"


def test_ac1_a_lab_bound_brief_citing_a_scratch_path_is_refused_naming_the_path() -> (
    None
):
    result = row_verdict(
        "OMN-1",
        "pkg",
        "-",
        f"{SITE}\n{QUOTE}\nread {SCRATCH_PATH} first",
        host="lab",
        **_kw(),
    )
    assert _has(result, "MAC-BOUND")
    assert any(SCRATCH_PATH in item for item in result)


def test_ac2_a_lab_bound_brief_pasting_the_failure_lines_inline_is_sent() -> None:
    brief = f"{SITE}\n{QUOTE}\nfailure lines:\nAssertionError: 1 != 2"
    assert row_verdict("OMN-1", "pkg", "-", brief, host="lab", **_kw()) == ()


@pytest.mark.parametrize("host", ["mac", "Mac", "launching"])
def test_ac3_a_mac_bound_brief_citing_a_scratch_path_is_not_refused(host: str) -> None:
    brief = f"{SITE}\n{QUOTE}\nread {SCRATCH_PATH} first"
    assert row_verdict("OMN-1", "pkg", "-", brief, host=host, **_kw()) == ()


READING_AC = "- [ ] AC1: the door refuses an unsited row -- falsifier: pytest -k door"
READING = f"kind: analysis\nproves: AC1\nticket-criteria: OMN-1\n> {READING_AC}"


@pytest.mark.parametrize(
    "ask",
    [
        "Context: Merged change not yet seen running.",
        "Task: Read the change where it runs and record each reading.",
        "Task: seen running needs a run line, row or log of the changed path.",
        "Task: read whether AC1 is running on the lab.",
        "Task: read whether the criterion is running; if nothing triggers it, name the trigger.",
    ],
)
def test_reading_names_trigger_missing_is_refused(ask: str) -> None:
    [refusal] = _verdict(f"{READING}\n{ask}", live_criteria={READING_AC})
    assert refusal.startswith("READING-NO-TRIGGER OMN-1")
    assert "name the command, event or schedule" in refusal
    assert "`trigger: command|event|schedule <name>`" in refusal


@pytest.mark.parametrize(
    "trigger",
    [
        "trigger: command onex run-node node_x",
        "trigger: event onex.cmd.pkg.thing-requested.v1",
        "- trigger: schedule lab-dev-build cron",
    ],
)
def test_reading_names_trigger_declared_is_accepted(trigger: str) -> None:
    brief = f"{READING}\nContext: not yet seen running.\n{trigger}"
    assert _verdict(brief, live_criteria={READING_AC}) == ()


@pytest.mark.parametrize(
    "trigger",
    [
        "trigger: command",
        "trigger: command none",
        "trigger: schedule TBD",
        "> trigger: command onex run-node node_x",
        "```\ntrigger: command onex run-node node_x\n```",
        "Task: name the trigger to declare.",
    ],
)
def test_reading_names_trigger_empty_or_quoted_is_refused(trigger: str) -> None:
    brief = f"{READING}\nContext: not yet seen running.\n{trigger}"
    result = _verdict(brief, live_criteria={READING_AC})
    assert [r.split()[0] for r in result] == ["READING-NO-TRIGGER"]


@pytest.mark.parametrize(
    "brief",
    [
        # reads no running state
        f"{READING}\nTask: classify the refusals of the last day.",
        # names no criterion label: a multi-change reading unit
        "kind: analysis\nIntegration reading unit; NOT SEEN with the blocker.",
        "kind: analysis\nproves: each cited change reads RUN SEEN\nwhether it is seen running",
        # the running words sit only in the ticket quote
        f"{READING}\n> seen running on the lab",
        # a code line is not a reading
        f"kind: code\n{SITE}\n{QUOTE}\nnot yet seen running",
    ],
)
def test_reading_names_trigger_other_lines_are_not_refused(brief: str) -> None:
    result = _verdict(brief, live_criteria={READING_AC} | CRITERIA)
    assert not _has(result, "READING-NO-TRIGGER")


def test_reading_names_trigger_batch_load_refuses_the_stored_form() -> None:
    brief = f"{READING}\nContext: not yet seen running.".replace("\n", "\\n")
    rows = [["q-1", "OMN-1", "pkg", "-", "-", brief, "sonnet"]]
    [(_, refusals)] = batch_verdicts(rows, **_kw(live_criteria={READING_AC}))
    assert [r.split()[0] for r in refusals] == ["READING-NO-TRIGGER"]


REPORT = "five-whys-fix-lines-door-refused-2026-12-17.md"
CODE_NEW_PR = f"kind: code\nown-pr=new\n{SITE}\n{QUOTE_ONLY}\nproves: AC1"
APPENDS_DECLARED = f"appends-criterion: AC2\n{APPEND}"


@pytest.mark.parametrize(
    "citation",
    [
        f"Context: see {REPORT}",
        "Report: reports/five-whys-*-2026-12-17.md",
        "Roots: docs/fivewhys-1119/roots.md",
    ],
)
def test_five_whys_appends_missing_is_refused(citation: str) -> None:
    result = _verdict(f"{CODE_NEW_PR}\n{citation}")
    assert len(result) == 1
    assert result[0].startswith("CRITERIA-FIT")
    for text in ("OMN-1", "five whys report", "`appends-criterion: ACn`"):
        assert text in result[0]


def test_five_whys_appends_declared_is_accepted() -> None:
    brief = f"{CODE_NEW_PR}\n{APPENDS_DECLARED}\nContext: see {REPORT}"
    assert _verdict(brief) == ()


@pytest.mark.parametrize(
    "brief",
    [
        # no report cited, only the words
        f"{CODE_NEW_PR}\nTask: refuse a line that cites a five whys report",
        # a five whys plan is not a report
        f"{CODE_NEW_PR}\nContext: see 2026-11-12-dev-deploy-five-whys-plan.md",
        # the report name sits in the ticket quote, not in the line's own text
        CODE_NEW_PR.replace("proves: AC1", f"> {REPORT}\nproves: AC1"),
        # not an own-pr=new line
        f"{CODE_NEW_PR.replace('own-pr=new', 'own-pr=existing')}\n{REPORT}",
        # not a code line
        f"{CODE_NEW_PR.replace('kind: code', 'kind: docs')}\n{REPORT}",
    ],
)
def test_five_whys_appends_other_lines_are_not_refused(brief: str) -> None:
    assert not _has(_verdict(brief), "CRITERIA-FIT")


def test_five_whys_appends_batch_load_refuses_the_stored_form() -> None:
    brief = f"{CODE_NEW_PR}\nContext: see {REPORT}".replace("\n", "\\n")
    rows = [["q-1", "OMN-1", "pkg", "-", "-", brief, "sonnet"]]
    [(_, refusals)] = batch_verdicts(rows, **_kw())
    assert [r.split()[0] for r in refusals] == ["CRITERIA-FIT"]


INTEGRATED_AC = "- [ ] AC1: integrated: queue-load on a running host refuses the line"
WHOLE_TREE_AC = (
    "AC1: the send runs first -- falsifier: uv run pytest tests -q -k append_first"
)
FILE_AC = (
    "AC1: the door refuses -- falsifier: uv run pytest tests/nodes/test_door.py -q"
    " -k door, failing at the merge base"
)


def _proving(criterion: str, head: str = "kind: code") -> tuple[str, ...]:
    brief = f"{head}\n{SITE}\nticket-criteria: OMN-1\n> {criterion}\nproves: AC1"
    return _verdict(brief, live_criteria=frozenset({criterion}))


@pytest.mark.parametrize(
    "criterion",
    [
        INTEGRATED_AC,
        "AC1: Integrated: at the exact head, a load stores nothing",
        WHOLE_TREE_AC,
        "AC1: red first -- falsifier: `uv run pytest tests/ -k append_first`",
        "AC1: red first -- falsifier: pytest -k append_first ./tests, failing at base",
    ],
)
def test_unprovable_in_lane_is_refused_naming_the_label(criterion: str) -> None:
    result = _proving(criterion)
    assert len(result) == 1
    assert result[0].startswith("CRITERIA-FIT OMN-1")
    for text in ("AC1", "prove a lane-provable criterion", "append one"):
        assert text in result[0]


@pytest.mark.parametrize(
    "criterion",
    [
        FILE_AC,
        "AC1: red first -- falsifier: uv run pytest tests/nodes/node_x -q -k door",
        "AC1: red first -- falsifier: uv run pytest tests/test_door.py::test_it",
        # the whole tree with no -k filter is not the shape the criterion names
        "AC1: the suite passes -- falsifier: uv run pytest tests -q",
        # the word sits in the text, not at the start of the criterion
        "AC1: the door logs integrated: true -- falsifier: pytest tests/test_a.py",
    ],
)
def test_unprovable_in_lane_pre_merge_criterion_is_accepted(criterion: str) -> None:
    assert _proving(criterion) == ()


@pytest.mark.parametrize("criterion", [INTEGRATED_AC, WHOLE_TREE_AC])
def test_unprovable_in_lane_analysis_and_undeclared_kind_are_accepted(
    criterion: str,
) -> None:
    assert _proving(criterion, head="kind: analysis") == ()
    assert _proving(criterion, head="fix it") == ()


def test_unprovable_in_lane_names_only_the_unprovable_proved_label() -> None:
    other = INTEGRATED_AC.replace("AC1", "AC2")
    brief = (
        f"kind: code\n{SITE}\nticket-criteria: OMN-1\n> {FILE_AC}\n> {other}\n"
        "proves: AC1"
    )
    live = frozenset({FILE_AC, other})
    assert _verdict(brief, live_criteria=live) == ()
    [refusal] = _verdict(f"{brief}, AC2", live_criteria=live)
    assert "names AC2," in refusal
    [with_append] = _verdict(
        f"{brief}, AC2\nappends-criterion: AC3\n{APPEND}", live_criteria=live
    )
    assert "names AC2," in with_append


def test_unprovable_in_lane_batch_load_refuses_the_stored_form() -> None:
    brief = (
        f"kind: code\n{SITE}\nticket-criteria: OMN-1\n> {WHOLE_TREE_AC}\nproves: AC1"
    )
    rows = [["q-1", "OMN-1", "pkg", "-", "-", brief.replace("\n", "\\n"), "sonnet"]]
    [(_, refusals)] = batch_verdicts(rows, **_kw(live_criteria={WHOLE_TREE_AC}))
    assert [r.split()[0] for r in refusals] == ["CRITERIA-FIT"]


# Criteria as tickets wrote them: the falsifier is a log line to read, a count or a comparison of times.
PROSE_ACS = [
    "AC1: the writer writes rows -- falsifier: the integration test asserts N rows after N workflows and no "
    '"Projection handler wrote zero rows" log line',
    "AC1: one reaper run line per run names the flagged and deletable counts, and REAPER_POLICY_MISSING when the "
    "overlay holds no policy -- falsifier: the dev runtime log read after the build holds zero lines for the node",
    "AC1: one observed automatic update: a newer omnidash commit is picked up and served with no manual action "
    "-- falsifier: the status file sha before and after differ and the later sha equals the omnidash origin tip "
    "of that branch read through the canonical clone sync, with the switch time later than the commit time",
]


@pytest.mark.parametrize("criterion", PROSE_ACS)
def test_falsifier_without_a_repo_command_alone_is_refused(criterion: str) -> None:
    [refusal] = _proving(criterion)
    assert refusal.startswith("CRITERIA-FIT OMN-1")
    for text in ("names AC1,", "no command a lane can run", "append one"):
        assert text in refusal


def test_falsifier_without_a_repo_command_is_split_from_a_runnable_one() -> None:
    other = PROSE_ACS[1].replace("AC1", "AC2")
    brief = (
        f"kind: code\n{SITE}\nticket-criteria: OMN-1\n> {FILE_AC}\n> {other}\n"
        "proves: AC1, AC2"
    )
    [refusal] = _verdict(brief, live_criteria=frozenset({FILE_AC, other}))
    assert "one code line with `proves: AC1`" in refusal
    assert "one proving line with `proves: AC2`" in refusal


@pytest.mark.parametrize(
    "falsifier",
    [
        "uv run pytest tests/test_a.py -q",
        "`uv run pytest tests/test_a.py -q`, failing at the merge base",
        "pytest tests/test_a.py",
        "env -u PYTHONPATH uv run --frozen pytest tests/test_a.py -q",
        "ONEX_STATE_DIR=/tmp/state uv run pytest tests/test_a.py",
        "python3 -m pytest tests/test_a.py -q",
        "grep -c 'ticket-criteria' src/pkg/mod.py prints 0",
        "`git diff --name-only origin/dev -- .github` prints a line",
        "bash scripts/check.sh exits non-zero",
    ],
)
def test_falsifier_without_a_repo_command_leaves_commands_accepted(
    falsifier: str,
) -> None:
    assert _proving(f"AC1: the door refuses -- falsifier: {falsifier}") == ()


def test_falsifier_without_a_repo_command_leaves_analysis_lines_accepted() -> None:
    assert _proving(PROSE_ACS[0], head="kind: analysis") == ()


# AC11: the refusal names the lines to put in the brief. AC1 and AC4 are provable, AC2 is not, AC3 is ticked.
EXACT_ACS = (
    "- [ ] AC1: the door refuses -- falsifier: uv run pytest tests/test_door.py",
    "- [ ] AC2: integrated: the door refuses on a lab host",
    "- [x] AC3: the door logs -- falsifier: uv run pytest tests/test_log.py",
    "- [ ] AC4: the door exits 65 -- falsifier: uv run pytest tests/test_exit.py",
)
EXACT_BRIEF = f"kind: code\n{SITE}\nticket-criteria: OMN-1\n" + "\n".join(
    f"> {item}" for item in EXACT_ACS
)
EXACT_APPENDS = "appends-criterion: AC5"
EXACT_STEP = "onex ticket append-criteria OMN-1 --label AC5 --line-file <f>"
EXACT_PROVES = "proves: AC1, AC4"
FIVE_WHYS_CITE = "own-pr=new\nfrom five-whys-door-2026-12-22.md"


def _exact(brief: str, live: tuple[str, ...] = EXACT_ACS) -> tuple[str, ...]:
    return _verdict(brief, live_criteria=frozenset(live))


@pytest.mark.parametrize("extra", ["", "\nproves: AC9", "\nproves: AC2"])
def test_refusal_names_the_exact_line_and_each_named_line_clears_it(
    extra: str,
) -> None:
    [refusal] = _exact(EXACT_BRIEF + extra)
    assert refusal.startswith("CRITERIA-FIT ")
    for line in (EXACT_APPENDS, EXACT_STEP, EXACT_PROVES):
        assert f"`{line}`" in refusal
    assert _exact(f"{EXACT_BRIEF}\n{EXACT_APPENDS}\n{EXACT_STEP}") == ()
    assert _exact(f"{EXACT_BRIEF}\n{EXACT_PROVES}") == ()


@pytest.mark.parametrize("extra", ["", "\nproves: AC1", "\nproves: AC2"])
def test_five_whys_refusal_names_the_exact_line_without_proves(extra: str) -> None:
    brief = f"{EXACT_BRIEF}\n{FIVE_WHYS_CITE}"
    [refusal] = _exact(brief + extra)
    assert f"`{EXACT_APPENDS}`" in refusal
    assert f"`{EXACT_STEP}`" in refusal
    assert "`proves: AC1" not in refusal
    assert _exact(f"{brief}\n{EXACT_APPENDS}\n{EXACT_STEP}") == ()


def test_refusal_names_the_exact_line_above_every_live_label() -> None:
    unquoted = "- [ ] AC9: a later criterion -- falsifier: uv run pytest tests/a.py"
    [refusal] = _exact(EXACT_BRIEF, (*EXACT_ACS, unquoted))
    assert "`appends-criterion: AC10`" in refusal
    assert f"`{EXACT_PROVES}`" in refusal


def test_refusal_names_the_exact_line_only_when_the_labels_are_known() -> None:
    result = _verdict(SITE + "\nkind: code", live_criteria=frozenset())
    [refusal] = [item for item in result if item.startswith("CRITERIA-FIT ")]
    assert "lines to put in the brief" not in refusal
