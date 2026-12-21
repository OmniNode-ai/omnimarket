# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_rsd_arm_facts_compute: the merge facts and the reopen facts the RSD arm outcomes report reads (OMN-28005, the plan's T3 and T4).

The fixtures are recorded: ``recorded_watcher_state.json`` is an excerpt of the PR watcher's state file of 2026-12-21 (merges, the last check read of a head, the
base branch's protection as read), ``recorded_handoff_rows.txt`` the ledger's hand-off and hand-merge rows of the same pull requests. Authors and bodies are not in them.
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_rsd_arm_facts_compute import NodeRsdArmFactsCompute
from omnimarket.nodes.node_rsd_arm_facts_compute.adapters.readers import (
    read_json,
    watcher_facts,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.handlers.handler_rsd_arm_facts import (
    HandlerRsdArmFacts,
    parse_ledger_facts,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.models.model_rsd_arm_facts import (
    EnumMergeClass,
    EnumMergeMechanism,
    ModelBaseProtection,
    ModelCheckRun,
    ModelHeadChecks,
    ModelRsdArmFactsRequest,
    ModelRsdArmFactsResult,
    ModelTicketChange,
    ModelTicketHistory,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.runtime_rsd_arm_facts import main

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
NODE_DIR = Path(
    importlib.util.find_spec(
        "omnimarket.nodes.node_rsd_arm_facts_compute"
    ).submodule_search_locations[0]  # type: ignore[union-attr, index]
)
ROOT = NODE_DIR.parents[3]
NOW = datetime(2026, 12, 21, 3, 30, tzinfo=UTC)
COVERS = datetime(2026, 9, 1, tzinfo=UTC)
# the keys of the consumer's ModelPrSource, ModelPrFact, ModelReopenSource and ModelReopenFact (node_rsd_arm_outcomes_compute): it forbids extras
PR_SOURCE_KEYS = {"read_at", "basis", "covers_from", "pull_requests"}
PR_FACT_KEYS = {
    "repository",
    "number",
    "tickets",
    "merged_at",
    "required_green_at_merge",
    "reds_after_handoff",
}
REOPEN_SOURCE_KEYS = {"read_at", "basis", "tickets"}
REOPEN_FACT_KEYS = {"ticket", "reopened_at"}


def _request(
    *,
    history: ModelTicketHistory | None = None,
    rows: tuple[str, ...] | None = None,
    covers: datetime | None = COVERS,
    edit_protections: object = None,
    edit_checks: object = None,
) -> ModelRsdArmFactsRequest:
    state = read_json(FIXTURES / "recorded_watcher_state.json")
    read_at, merged, open_prs, checks, protections = watcher_facts(state, NOW)
    if callable(edit_protections):
        protections = tuple(edit_protections(p) for p in protections)
    if callable(edit_checks):
        checks = tuple(edit_checks(c) for c in checks)
    return ModelRsdArmFactsRequest(
        now=NOW,
        watcher_read_at=read_at,
        watcher_basis="recorded watcher excerpt",
        merged=merged,
        open_prs=open_prs,
        checks=checks,
        protections=protections,
        rows=rows
        if rows is not None
        else tuple((FIXTURES / "recorded_handoff_rows.txt").read_text().splitlines()),
        rows_covers_from=covers,
        history=history,
    )


def _by_pr(result: ModelRsdArmFactsResult) -> dict[str, object]:
    return {f"{c.repository}#{c.number}": c for c in result.classifications}


def _fact(result: ModelRsdArmFactsResult, key: str):  # type: ignore[no-untyped-def]
    return next(
        f
        for f in result.pull_requests.pull_requests
        if f"{f.repository}#{f.number}" == key
    )


def test_every_recorded_merge_naming_a_ticket_is_classified_with_its_evidence() -> None:
    result = HandlerRsdArmFacts().handle(_request())
    assert result.named_merged == 37
    assert result.green == 37
    assert result.red == 0
    assert result.unknown == 0
    assert result.classified_share == 1.0
    assert all(c.evidence for c in result.classifications)
    # a merge read through the runs and one read through the protected path say which they were
    by_runs = _by_pr(result)["omnimarket#8373"]
    assert "every one of 30 required contexts green on the head" in by_runs.evidence  # type: ignore[attr-defined]
    by_protection = _by_pr(result)["omnimarket#8250"]
    assert "protected path: dev enforces 30 required contexts" in by_protection.evidence  # type: ignore[attr-defined]
    assert "head checks not read" in by_protection.evidence  # type: ignore[attr-defined]


def test_the_output_has_exactly_the_keys_the_outcomes_node_reads() -> None:
    history = ModelTicketHistory(
        read_at=NOW, basis="recorded", tickets_read=("OMN-27927",), changes=()
    )
    result = HandlerRsdArmFacts().handle(_request(history=history))
    dumped = json.loads(result.pull_requests.model_dump_json())
    assert set(dumped) == PR_SOURCE_KEYS
    assert {frozenset(f) for f in dumped["pull_requests"]} == {frozenset(PR_FACT_KEYS)}
    assert result.reopens is not None
    reopens = json.loads(result.reopens.model_dump_json())
    assert set(reopens) == REOPEN_SOURCE_KEYS
    assert {frozenset(t) for t in reopens["tickets"]} == {frozenset(REOPEN_FACT_KEYS)}


def test_the_outcomes_node_accepts_what_this_node_writes() -> None:
    consumer = (
        "omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes"
    )
    if (
        importlib.util.find_spec("omnimarket.nodes.node_rsd_arm_outcomes_compute")
        is None
    ):
        # the outcomes node is not in this tree yet: the key-set test above pins the shape it reads, and the lab proof runs the two together
        return
    module = importlib.import_module(consumer)
    history = ModelTicketHistory(
        read_at=NOW, basis="recorded", tickets_read=("OMN-27927",), changes=()
    )
    result = HandlerRsdArmFacts().handle(_request(history=history))
    module.ModelPrSource.model_validate_json(result.pull_requests.model_dump_json())
    assert result.reopens is not None
    module.ModelReopenSource.model_validate_json(result.reopens.model_dump_json())


def test_a_merge_with_a_required_context_red_on_its_head_is_red() -> None:
    def redden(checks: ModelHeadChecks) -> ModelHeadChecks:
        if (checks.repository, checks.number) != ("omnimarket", 8373):
            return checks
        runs = tuple(
            run.model_copy(update={"conclusion": "failure"})
            if run.name == "CI Summary"
            else run
            for run in checks.runs
        )
        # a read taken after the merge: its latest run of the context is the one the merge passed over
        return checks.model_copy(
            update={"runs": runs, "read_at": checks.read_at + timedelta(hours=1)}
        )

    result = HandlerRsdArmFacts().handle(_request(edit_checks=redden))
    row = _by_pr(result)["omnimarket#8373"]
    assert row.merge_class is EnumMergeClass.RED  # type: ignore[attr-defined]
    assert "CI Summary" in row.evidence  # type: ignore[attr-defined]
    assert _fact(result, "omnimarket#8373").required_green_at_merge is False


def test_a_red_read_before_the_merge_is_not_called_a_red_merge() -> None:
    def redden(checks: ModelHeadChecks) -> ModelHeadChecks:
        if (checks.repository, checks.number) != ("omnimarket", 8373):
            return checks
        runs = tuple(
            run.model_copy(update={"conclusion": "failure"})
            if run.name == "CI Summary"
            else run
            for run in checks.runs
        )
        return checks.model_copy(
            update={"runs": runs}
        )  # read_at stays before the merge: a rerun may have passed after it

    result = HandlerRsdArmFacts().handle(_request(edit_checks=redden))
    row = _by_pr(result)["omnimarket#8373"]
    assert row.merge_class is EnumMergeClass.GREEN  # type: ignore[attr-defined]
    assert "protected path" in row.evidence  # type: ignore[attr-defined]


def test_an_unprotected_base_branch_is_unknown_never_green() -> None:
    def unprotect(item: ModelBaseProtection) -> ModelBaseProtection:
        return item.model_copy(
            update={"protected": False, "contexts": (), "enforce_admins": False}
        )

    result = HandlerRsdArmFacts().handle(
        _request(
            edit_protections=unprotect,
            edit_checks=lambda c: c.model_copy(
                update={"sha": "0" * 40}
            ),  # no head evidence either
        )
    )
    assert result.green == 0
    assert result.unknown == result.named_merged
    assert all(
        f.required_green_at_merge is None
        for f in result.pull_requests.pull_requests
        if f.merged_at
    )
    assert "unprotected" in result.classifications[0].evidence


def test_a_branch_that_lets_administrators_bypass_is_unknown_unless_the_runs_show_green() -> (
    None
):
    def lenient(item: ModelBaseProtection) -> ModelBaseProtection:
        return item.model_copy(update={"enforce_admins": False})

    result = HandlerRsdArmFacts().handle(_request(edit_protections=lenient))
    by_pr = _by_pr(result)
    assert by_pr["omnimarket#8373"].merge_class is EnumMergeClass.GREEN  # type: ignore[attr-defined]  # its runs show every required context green
    assert by_pr["omnimarket#8250"].merge_class is EnumMergeClass.UNKNOWN  # type: ignore[attr-defined]
    assert "bypass" in by_pr["omnimarket#8250"].evidence  # type: ignore[attr-defined]


def test_a_protection_that_was_not_read_is_unknown() -> None:
    result = HandlerRsdArmFacts().handle(
        _request(
            edit_protections=lambda p: p.model_copy(update={"readable": False}),
            edit_checks=lambda c: c.model_copy(update={"sha": "0" * 40}),
        )
    )
    assert result.unknown == result.named_merged
    assert "protection not read" in result.classifications[0].evidence


def test_a_hand_merge_row_labels_the_mechanism_and_a_queue_merge_does_not_have_one() -> (
    None
):
    result = HandlerRsdArmFacts().handle(_request())
    by_pr = _by_pr(result)
    assert by_pr["omnimarket#8286"].mechanism is EnumMergeMechanism.HAND_MERGE  # type: ignore[attr-defined]
    assert by_pr["omnimarket#8373"].mechanism is EnumMergeMechanism.PROTECTED_PATH  # type: ignore[attr-defined]


def test_reds_after_the_first_hand_off_are_counted_and_a_missing_read_is_unread() -> (
    None
):
    handoffs, _ = parse_ledger_facts(
        tuple((FIXTURES / "recorded_handoff_rows.txt").read_text().splitlines())
    )
    handed = handoffs[("omnimarket", 8373)]
    assert handed == datetime(2026, 12, 21, 0, 5, 30, tzinfo=UTC)

    def red_after(checks: ModelHeadChecks) -> ModelHeadChecks:
        if (checks.repository, checks.number) != ("omnimarket", 8373):
            return checks
        extra = (
            ModelCheckRun(
                name="Some Optional Job",
                status="completed",
                conclusion="failure",
                at=handed + timedelta(minutes=5),
            ),
            ModelCheckRun(
                name="Another Optional Job",
                status="completed",
                conclusion="timed_out",
                at=handed - timedelta(minutes=5),  # before the hand-off: not after it
            ),
        )
        return checks.model_copy(update={"runs": (*checks.runs, *extra)})

    result = HandlerRsdArmFacts().handle(_request(edit_checks=red_after))
    assert _fact(result, "omnimarket#8373").reds_after_handoff == 1
    # a hand-off with no read of its head is unread, never zero
    unread = HandlerRsdArmFacts().handle(
        _request(edit_checks=lambda c: c.model_copy(update={"sha": "0" * 40}))
    )
    assert _fact(unread, "omnimarket#8373").reds_after_handoff is None


def test_no_hand_off_row_is_zero_reds_only_when_the_rows_cover_the_merge() -> None:
    covered = HandlerRsdArmFacts().handle(_request())
    assert _by_pr(covered)["omnimarket#8250"].handed_off_at is None  # type: ignore[attr-defined]
    assert _fact(covered, "omnimarket#8250").reds_after_handoff == 0
    late = HandlerRsdArmFacts().handle(
        _request(covers=datetime(2026, 12, 20, tzinfo=UTC))
    )
    assert _fact(late, "omnimarket#8250").reds_after_handoff is None
    never = HandlerRsdArmFacts().handle(_request(covers=None))
    assert _fact(never, "omnimarket#8250").reds_after_handoff is None


def test_open_pull_requests_are_listed_unmerged_and_closed_ones_are_not_listed() -> (
    None
):
    result = HandlerRsdArmFacts().handle(_request())
    listed = {
        f"{f.repository}#{f.number}": f for f in result.pull_requests.pull_requests
    }
    assert listed["omnimarket#5003"].merged_at is None
    assert listed["omnimarket#5003"].required_green_at_merge is None
    assert "omnimarket#8106" not in listed  # closed unmerged: neither open nor merged
    # no merged pull request is listed twice
    assert len(listed) == len(result.pull_requests.pull_requests)


def test_covers_from_is_the_earliest_merge_the_watcher_holds() -> None:
    result = HandlerRsdArmFacts().handle(_request())
    assert result.pull_requests.covers_from == datetime(
        2026, 12, 19, 13, 21, 54, tzinfo=UTC
    )


def _history(*changes: ModelTicketChange, read: tuple[str, ...]) -> ModelTicketHistory:
    return ModelTicketHistory(
        read_at=NOW, basis="recorded state changes", tickets_read=read, changes=changes
    )


def test_a_ticket_moved_out_of_completed_after_its_merge_is_reopened_at_the_first_such_move() -> (
    None
):
    merged = datetime(2026, 12, 21, 3, 3, 23, tzinfo=UTC)  # omnimarket#8373, OMN-28003
    history = _history(
        ModelTicketChange(
            ticket="OMN-28003",
            at=merged - timedelta(hours=2),
            from_type="completed",
            to_type="started",
        ),  # before the merge: not a reopen of merged work
        ModelTicketChange(
            ticket="OMN-28003",
            at=merged + timedelta(hours=3),
            from_type="completed",
            to_type="started",
        ),
        ModelTicketChange(
            ticket="OMN-28003",
            at=merged + timedelta(hours=9),
            from_type="completed",
            to_type="unstarted",
        ),
        ModelTicketChange(
            ticket="OMN-27992",
            at=merged + timedelta(hours=1),
            from_type="started",
            to_type="completed",
        ),  # a close is no reopen
        ModelTicketChange(
            ticket="OMN-27474",
            at=merged + timedelta(hours=1),
            from_type="completed",
            to_type="canceled",
        ),  # a cancel is no reopen
        read=("OMN-28003", "OMN-27992", "OMN-27474", "OMN-27589"),
    )
    result = HandlerRsdArmFacts().handle(_request(history=history))
    assert result.reopens is not None
    facts = {t.ticket: t.reopened_at for t in result.reopens.tickets}
    assert (
        facts
        == {
            "OMN-28003": merged + timedelta(hours=3),
            "OMN-27992": None,
            "OMN-27474": None,
            "OMN-27589": None,
        }
    )  # read and not reopened is listed with None; a ticket not read (OMN-27999) is not listed
    assert result.reopens.read_at == NOW
    assert result.reopens.basis == "recorded state changes"


def test_a_ticket_with_no_merge_is_never_reopened_and_no_history_is_unread() -> None:
    history = _history(
        ModelTicketChange(
            ticket="OMN-1",
            at=NOW,
            from_type="completed",
            to_type="started",
        ),
        read=("OMN-1",),
    )
    result = HandlerRsdArmFacts().handle(_request(history=history))
    assert result.reopens is not None
    assert [t.reopened_at for t in result.reopens.tickets] == [None]
    nothing = HandlerRsdArmFacts().handle(_request())
    assert nothing.reopens is None
    assert "reopen facts: unread" in nothing.lines[1]


def test_the_sample_prints_the_newest_merges_with_their_evidence() -> None:
    result = HandlerRsdArmFacts().handle(
        _request().model_copy(update={"sample_size": 5})
    )
    assert len(result.lines) == 2 + 5
    assert result.lines[2].startswith(
        "omnimarket#8373 OMN-28003 merged 2026-12-21T03:03:23Z green"
    )
    assert "handoff=2026-12-21T00:05:30Z" in result.lines[2]
    assert result.lines[0].startswith(
        "merge facts: 37 merged pull requests name a ticket"
    )
    assert "lower bound" in result.lines[0]


def test_the_same_inputs_give_byte_identical_output() -> None:
    first = HandlerRsdArmFacts().handle(_request())
    second = NodeRsdArmFactsCompute().handle(_request())
    assert first.model_dump_json() == second.model_dump_json()


def test_the_command_writes_both_source_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    history = tmp_path / "history.json"
    history.write_text(
        _history(read=("OMN-28003",)).model_dump_json(), encoding="utf-8"
    )
    pr_out, reopen_out = tmp_path / "prs.json", tmp_path / "reopens.json"
    code = main(
        [
            "--watcher-state",
            str(FIXTURES / "recorded_watcher_state.json"),
            "--rows",
            str(FIXTURES / "recorded_handoff_rows.txt"),
            "--rows-covers-from",
            "2026-09-01T00:00:00Z",
            "--history",
            str(history),
            "--pr-facts-out",
            str(pr_out),
            "--reopens-out",
            str(reopen_out),
            "--now",
            "2026-12-21T03:30:00Z",
            "--sample",
            "3",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("merge facts: 37 merged pull requests name a ticket")
    prs = json.loads(pr_out.read_text())
    assert set(prs) == PR_SOURCE_KEYS
    assert {t["ticket"] for t in json.loads(reopen_out.read_text())["tickets"]} == {
        "OMN-28003"
    }


def test_an_input_that_cannot_be_read_exits_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "state.json"
    bad.write_text("not json", encoding="utf-8")
    out = tmp_path / "prs.json"
    code = main(
        [
            "--watcher-state",
            str(bad),
            "--rows",
            str(FIXTURES / "recorded_handoff_rows.txt"),
            "--rows-covers-from",
            "2026-09-01T00:00:00Z",
            "--pr-facts-out",
            str(out),
        ]
    )
    assert code == 2
    assert "cannot read an input" in capsys.readouterr().err
    assert not out.exists()


def test_the_command_refuses_rows_with_no_coverage_and_a_reopen_file_with_no_history() -> (
    None
):
    with pytest.raises(SystemExit) as no_cover:
        main(
            [
                "--watcher-state",
                str(FIXTURES / "recorded_watcher_state.json"),
                "--rows",
                str(FIXTURES / "recorded_handoff_rows.txt"),
            ]
        )
    assert no_cover.value.code == 2
    with pytest.raises(SystemExit) as no_history:
        main(
            [
                "--watcher-state",
                str(FIXTURES / "recorded_watcher_state.json"),
                "--rows",
                str(FIXTURES / "recorded_handoff_rows.txt"),
                "--rows-covers-from",
                "2026-09-01T00:00:00Z",
                "--reopens-out",
                "/nonexistent/reopens.json",
            ]
        )
    assert no_history.value.code == 2


def test_the_node_is_registered_and_its_contract_names_its_handler() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert (
        pyproject["project"]["entry-points"]["onex.nodes"]["node_rsd_arm_facts_compute"]
        == "omnimarket.nodes.node_rsd_arm_facts_compute"
    )
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["name"] == "node_rsd_arm_facts_compute"
    assert contract["handler"]["class"] == "HandlerRsdArmFacts"
    assert contract["node_type"] == "COMPUTE_GENERIC"
