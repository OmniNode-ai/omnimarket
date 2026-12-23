# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Advisory reds are grouped by cause, never by the ticket or evidence item id (OMN-28193).

The refusal lines are the shapes the verifier and the reusable gate print; the
repository names are placeholders, because the node takes every name from the
watcher state.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_advisory_red_alarm_compute.handlers.handler_advisory_red_alarm import (
    HandlerAdvisoryRedAlarm,
)
from omnimarket.nodes.node_advisory_red_alarm_compute.models import (
    ModelAdvisoryRedAlarmRequest,
    ModelAdvisoryRedAlarmResult,
    ModelAdvisoryRedRow,
)
from omnimarket.nodes.node_advisory_red_alarm_compute.runtime_advisory_red_alarm import (
    main,
)

pytestmark = pytest.mark.unit

CHECK = "repo-evidence / dod-verify"

CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_advisory_red_alarm_compute/contract.yaml"
)

RECORDED = [
    (
        "unsigned_binding",
        "AC_BINDING_SELF_ACCEPTED: 2 acceptance-criterion binding(s) for OMN-101 "
        "were accepted by the lane that authored them, or by no one (AC1, AC2).",
    ),
    (
        "nothing_bound",
        "control refused: zero bound checks; nothing is bound, so nothing can fail",
    ),
    (
        "no_contract_of_its_own",
        "pull request cites OMN-102 but carries no contracts/OMN-102.yaml",
    ),
    (
        "no_contract_of_its_own",
        "refused: every bound check is carried unchanged from the merge base's "
        "contract; this pull request binds no evidence of its own",
    ),
    (
        "no_contract_of_its_own",
        "pull request title must cite at least one OMN-[0-9]+ ticket",
    ),
    (
        "runner_database",
        "could not reach the Postgres service on localhost or the default "
        "gateway, port 5432: connection refused",
    ),
    (
        "runner_database",
        "the PostgreSQL 16 server tools are absent from this runner and cannot "
        "be installed",
    ),
    (
        "time_budget",
        "DISPATCH_BUDGET_EXHAUSTED: 3 of 9 checks ran, 6 did not, for OMN-103",
    ),
    ("base_contract_unparsed", "YAML parse error in contracts/OMN-104.yaml: x"),
    (
        "old_verifier",
        "contracts/OMN-105.yaml: INVALID_CHECK_VALUE_NOT_A_COMMAND: not a command",
    ),
    (
        "unprovable_binding",
        "NO_ACCEPTANCE_CHECKS: OMN-106 declares 1 acceptance criterion that no "
        "dod_evidence item binds through binds_ac (AC3).",
    ),
    (
        "unprovable_binding",
        "refused: [dod-omn107-x] bound test also passes at the control: the "
        "control did not fail (always-pass)",
    ),
    ("unprovable_binding", "refused: [dod-omn108-x] the control could not run"),
    ("unprovable_binding", "control refused: no test-side change"),
    ("own_check_fails", "EVIDENCE_CHECK_FAILED: dod-omn109-a: exit 1"),
]


def _row(
    number: int,
    text: str,
    *,
    repo: str = "repo-alpha",
    check: str = CHECK,
    required: bool = False,
) -> ModelAdvisoryRedRow:
    return ModelAdvisoryRedRow(
        repo=repo, pr=number, check=check, required=required, refusal_text=text
    )


def _run(rows: list[ModelAdvisoryRedRow], threshold: int = 3):
    return HandlerAdvisoryRedAlarm().handle(
        ModelAdvisoryRedAlarmRequest(rows=tuple(rows), threshold=threshold)
    )


@pytest.mark.parametrize(("cause", "text"), RECORDED)
def test_each_recorded_line_lands_in_its_rule_cause(cause: str, text: str) -> None:
    result = _run([_row(1, text)], threshold=1)
    assert [(g.check, g.cause, g.count) for g in result.groups] == [(CHECK, cause, 1)]


def test_different_ticket_ids_are_one_group_and_one_finding() -> None:
    rows = [
        _row(n, f"DISPATCH_BUDGET_EXHAUSTED: 1 of {n} checks ran, for OMN-{n}00")
        for n in (1, 2)
    ] + [_row(3, "DISPATCH_BUDGET_EXHAUSTED: for OMN-999", repo="repo-private-b")]
    result = _run(rows)
    assert len(result.groups) == 1
    (finding,) = result.findings
    assert (finding.cause, finding.count) == ("time_budget", 3)
    assert finding.pull_requests == (
        "repo-alpha#1",
        "repo-alpha#2",
        "repo-private-b#3",
    )


def test_unmatched_lines_group_without_ticket_item_or_number() -> None:
    rows = [
        _row(1, "OMN-111: dod-omn111-shape refused the file for #41"),
        _row(2, "OMN-22222: dod-omn22222-other-name refused the file for #7"),
        _row(3, "OMN-3: dod-003 refused the file for #900"),
    ]
    result = _run(rows)
    assert len(result.groups) == 1
    cause = result.groups[0].cause
    assert "refused the file" in cause
    for leaked in ("OMN", "dod", "#"):
        assert leaked not in cause
    assert result.findings[0].count == 3


def test_a_group_under_the_threshold_is_no_finding() -> None:
    text = "EVIDENCE_CHECK_FAILED: dod-omn1-a: exit 1"
    result = _run([_row(1, text), _row(2, text)])
    assert result.groups[0].count == 2
    assert result.findings == ()


def test_required_reds_are_not_advisory() -> None:
    result = _run([_row(n, "x", required=True) for n in (1, 2, 3)])
    assert result.groups == ()
    assert result.required_rows == 3


def test_checks_are_not_merged_and_a_repeated_pull_request_counts_once() -> None:
    text = "DISPATCH_BUDGET_EXHAUSTED: x"
    result = _run(
        [_row(1, text), _row(1, text), _row(2, text, check="verify / dod-verify")]
    )
    assert [(g.check, g.count) for g in result.groups] == [
        (CHECK, 1),
        ("verify / dod-verify", 1),
    ]


def test_a_red_with_no_text_is_grouped_as_unread() -> None:
    result = _run([_row(n, "") for n in (1, 2, 3)])
    assert [(f.cause, f.count) for f in result.findings] == [("unread", 3)]


def _protection(contexts: list[str], rule_contexts: list[str]) -> dict[str, object]:
    return {
        "protection": "protected",
        "rules_read": True,
        "contexts": contexts,
        "rule_contexts": rule_contexts,
    }


def _pull(repo: str, number: int, red: list[str], **facts: str) -> dict[str, object]:
    return {
        "facts": {
            "repo": repo,
            "number": number,
            "base": "dev",
            "state": "OPEN",
            **facts,
        },
        "ci": {"red": red},
    }


def test_main_reads_reds_and_required_contexts_from_the_watcher_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = {
        "schema": 1,
        "settings": {
            "repo-alpha": {
                "branches": {"dev": _protection(["CI Summary"], ["deploy-gate"])}
            },
            "repo-private-b": {"branches": {"dev": _protection([], [])}},
        },
        "prs": {
            "repo-alpha#1": _pull(
                "repo-alpha", 1, [CHECK, "CI Summary", "deploy-gate"]
            ),
            "repo-private-b#2": _pull("repo-private-b", 2, [CHECK]),
            "repo-private-b#3": _pull("repo-private-b", 3, [CHECK], state="MERGED"),
            "repo-unread#4": _pull("repo-unread", 4, [CHECK]),
        },
    }
    rows = [
        {"repo": repo, "pr": n, "check": CHECK, "refusal_text": text}
        for repo, n, text in (
            ("repo-alpha", 1, "DISPATCH_BUDGET_EXHAUSTED: a"),
            ("owner/repo-private-b", 2, "DISPATCH_BUDGET_EXHAUSTED: b"),
        )
    ]
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(state))
    rows_file = tmp_path / "rows.json"
    rows_file.write_text(json.dumps(rows))

    code = main(
        ["--state-file", str(state_file), "--rows", str(rows_file), "--threshold", "2"]
    )

    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["result"]["findings"] == [
        {
            "check": CHECK,
            "cause": "time_budget",
            "count": 2,
            "pull_requests": ["repo-alpha#1", "repo-private-b#2"],
        }
    ]
    assert out["result"]["required_rows"] == 2
    assert out["unjudged"] == ["repo-unread#4"]


def test_main_refuses_a_state_file_it_cannot_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--state-file", str(tmp_path / "absent.json")])
    assert code == 69
    assert capsys.readouterr().out == ""


def test_the_rules_and_threshold_default_to_the_contract() -> None:
    request = ModelAdvisoryRedAlarmRequest()
    assert request.threshold == 5
    assert [rule.cause for rule in request.causes][:2] == [
        "unsigned_binding",
        "nothing_bound",
    ]


@pytest.mark.asyncio
async def test_a_request_on_the_bus_is_answered_on_the_terminal_topic() -> None:
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    (command_topic,) = contract["event_bus"]["subscribe_topics"]
    terminal_topic = contract["terminal_event"]
    assert terminal_topic == "onex.evt.omnimarket.advisory-red-alarm-completed.v1"
    assert contract["event_bus"]["publish_topics"] == [terminal_topic]

    bus = EventBusInmemory()
    await bus.start()

    async def answer(message: object) -> None:
        request = ModelAdvisoryRedAlarmRequest.model_validate_json(message.value)
        result = HandlerAdvisoryRedAlarm().handle(request)
        await bus.publish(terminal_topic, None, result.model_dump_json().encode())

    await bus.subscribe(command_topic, on_message=answer, group_id="alarm-chain")
    request = ModelAdvisoryRedAlarmRequest(
        rows=tuple(_row(n, "") for n in (1, 2)), threshold=2
    )
    await bus.publish(command_topic, None, request.model_dump_json().encode())

    (message,) = await bus.get_event_history(topic=terminal_topic)
    result = ModelAdvisoryRedAlarmResult.model_validate_json(message.value)
    assert [(f.cause, f.count) for f in result.findings] == [("unread", 2)]
    await bus.close()
