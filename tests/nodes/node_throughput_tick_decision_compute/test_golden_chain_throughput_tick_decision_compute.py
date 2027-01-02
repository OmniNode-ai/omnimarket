# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20686: the merge-throughput tick decisions, contract to bus to typed result, parity and refusals.

Parity: tests/fixtures/throughput_tick_parity.json holds cases captured by running the retired
throughput_tick.py and loops_check.py checks against on-disk fixtures (a fake launchctl and ps,
the controller's state directory, the PR watcher's state, the floors file and the landing policy),
beside the facts a caller read from the same fixtures. Golden chain: the request through the
registered contract on the in-memory bus. Error chain: a malformed request is refused with no result.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from datetime import datetime
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, TypedDict
from uuid import UUID

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

import omnimarket.nodes.node_throughput_tick_decision_compute as node_package
from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.handlers.node_overlay_reader import read_write_logins
from omnimarket.models.landing_controller_carry import ModelLandingControllerCarry
from omnimarket.models.landing_decision import (
    EnumLandingActionKind,
    ModelLandingFacts,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)
from omnimarket.nodes.node_pr_landing_decision_compute import HandlerPrLandingDecision
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_pr_landing_snapshot import (
    carry_controller_state,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect import (
    runtime_watcher_facts,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    HandlerPrLandingWatcherFacts,
    InMemoryLandingFactsSink,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_ports import (
    GoalRuleOff,
    InMemoryWatcherStateSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    ModelWatcherFactsRequest,
)
from omnimarket.nodes.node_throughput_tick_decision_compute.handlers.handler_throughput_tick_decision import (
    HandlerThroughputTickDecision,
)
from omnimarket.nodes.node_throughput_tick_decision_compute.models.model_throughput_tick_decision import (
    ModelThroughputTickRequest,
    ModelThroughputTickResult,
)
from omnimarket.nodes.node_throughput_tick_facts_effect.handlers.handler_throughput_tick_facts import (
    HandlerThroughputTickFacts,
)
from omnimarket.nodes.node_throughput_tick_facts_effect.handlers.tick_facts_ports import (
    ScriptedTickFactsSource,
)
from omnimarket.nodes.node_throughput_tick_facts_effect.models.model_throughput_tick_facts import (
    ModelThroughputTickFactsRequest,
)
from tests.nodes.node_throughput_tick_decision_compute.parity_declarations import (
    declaring_every_bot,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
NODE_DIR = Path(node_package.__file__).parent
COMMAND_TOPIC = "onex.cmd.omnimarket.throughput-tick-decision-requested.v1"
TERMINAL_TOPIC = "onex.evt.omnimarket.throughput-tick-decision-completed.v1"
PARITY = json.loads((ROOT / "tests/fixtures/throughput_tick_parity.json").read_text())
HANDLER = HandlerThroughputTickDecision()
NOW = "2026-10-09T06:00:00Z"


class _Watcher(TypedDict):
    last_tick: str
    operator: str
    prs: dict[str, dict[str, Any]]


HEALTHY_WATCHER: _Watcher = {
    "last_tick": "2026-10-09T05:58:00Z",
    "operator": "op",
    "prs": {
        **{
            f"m{i}": {
                "facts": {
                    "repo": "r/a",
                    "state": "MERGED",
                    "merged_at": f"2026-10-09T05:{10 + i}:00Z",
                }
            }
            for i in range(6)
        },
        "o1": {
            "cls": "ready",
            "facts": {"repo": "r/a", "state": "OPEN", "author": "op"},
        },
    },
}


def request(**overrides: Any) -> dict[str, Any]:
    return {
        "now": NOW,
        "launchctl": "loaded",
        "launchctl_stdout": '{ "PID" = 77; };',
        "pid_etime": "02:00",
        "ticks": [
            {"tick": 5, "ts": "2026-10-09T05:55:00Z", "mode": "act", "status": "OK"}
        ],
        "heartbeat_text": "2026-10-09T05:55:00Z\n",
        "watcher_path": "/w.json",
        "watcher_state": HEALTHY_WATCHER,
        "floors_per_repo": {"r/a": 1},
        **overrides,
    }


def _contract() -> dict[str, Any]:
    return dict(yaml.safe_load((NODE_DIR / "contract.yaml").read_text()))


def test_contract_declares_topics_models_handler_and_entry_point() -> None:
    contract = _contract()
    assert contract["node_type"] == "compute"
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND_TOPIC
    assert contract["event_bus"]["subscribe_topics"] == [
        COMMAND_TOPIC,
        "onex.intent.platform.runtime-tick.v1",
    ]
    assert contract["event_bus"]["publish_topics"] == [TERMINAL_TOPIC]
    assert contract["terminal_event"] == TERMINAL_TOPIC
    binding = contract["handler"]
    handler_type = getattr(importlib.import_module(binding["module"]), binding["class"])
    assert issubclass(node_package.NodeThroughputTickDecisionCompute, handler_type)
    for side, model in (
        ("input_model", ModelThroughputTickRequest),
        ("output_model", ModelThroughputTickResult),
    ):
        declared = getattr(
            importlib.import_module(contract[side]["module"]), contract[side]["name"]
        )
        assert declared is model
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    assert registered["node_throughput_tick_decision_compute"].load() is node_package


@pytest.mark.parametrize("case", PARITY["cases"], ids=lambda c: str(c["name"]))
def test_old_behavior_parity(case: dict[str, Any]) -> None:
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(declaring_every_bot(case["request"]))
    )
    assert result.model_dump() == case["expected"]


def test_parity_fixture_exercises_every_finding_class() -> None:
    lines = [line for c in PARITY["cases"] for line in c["expected"]["lines"]]
    for needle in (
        "MISSING controller",
        "UNKNOWN controller",
        "NOTE controller live: mode=act",
        "NOTE controller live: tick running as pid",
        "MISSING merges",
        "UNKNOWN merges",
        "NOTE merges last 60 min",
        "MISSING floor:",
        "UNKNOWN floor:",
        "UNKNOWN floors",
        "NOTE floors met",
        "NOTE floors do not count report-only",
        "MISSING escalated:",
        "NOTE escalated:",
    ):
        assert any(line.startswith(needle) for line in lines), needle
    statuses = {c["expected"]["status_line"].split(" ")[1] for c in PARITY["cases"]}
    assert statuses == {"OK", "STALL"}


def test_healthy_facts_give_an_ok_status_line() -> None:
    result = HANDLER.handle(ModelThroughputTickRequest.model_validate(request()))
    assert result.status_line == "THROUGHPUT OK checked=controller,merges,floors"
    assert result.checked == ["controller", "merges", "floors"]
    assert result.exit_code == 0
    assert result.lines[0].startswith(
        "NOTE controller live: tick running as pid 77 for 2 min"
    )


def test_a_controller_not_loaded_is_a_stall() -> None:
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(request(launchctl="not_loaded"))
    )
    assert result.exit_code == 1
    assert result.missing == ["controller"]
    assert result.status_line.startswith("THROUGHPUT STALL n=1 unknown=0: controller")


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"policy_load_error": "boom"}, "cannot load the landing policy: boom"),
        ({"policy_error": "bad file"}, "cannot read the landing policy: bad file"),
        ({"floors_per_repo": None, "floors_error": "gone"}, "per-repo floors: gone"),
        ({"watcher_path": None}, "no PR watcher state to read"),
    ],
)
def test_floors_refuse_to_guess_when_an_input_is_unreadable(
    overrides: dict[str, Any], needle: str
) -> None:
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(request(**overrides))
    )
    assert any(
        line.startswith("UNKNOWN floors") and needle in line for line in result.lines
    )
    assert "floors" in result.unknown


def test_floor_leaves_out_outside_bot() -> None:
    watcher = {
        **HEALTHY_WATCHER,
        "prs": {
            **{k: v for k, v in HEALTHY_WATCHER["prs"].items() if k != "o1"},
            "v1": {
                "cls": "ready",
                "facts": {
                    "repo": "r/a",
                    "state": "OPEN",
                    "author": "vendor-bot[bot]",
                    "author_is_bot": True,
                },
            },
        },
    }
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(
            request(
                watcher_state=watcher,
                floors_per_repo={"r/a": 10},
                land_like_operator=["vendor-bot[bot]"],
            )
        )
    )
    assert not [line for line in result.lines if line.startswith("MISSING floor:")]
    assert (
        "NOTE floors do not count bot PRs whose login the landing policy does not "
        "declare ours: r/a 1 (vendor-bot[bot])"
    ) in result.lines


def test_floor_counts_a_declared_bot_as_waiting() -> None:
    watcher = {
        **HEALTHY_WATCHER,
        "prs": {
            **{k: v for k, v in HEALTHY_WATCHER["prs"].items() if k != "o1"},
            "v1": {
                "cls": "ready",
                "facts": {
                    "repo": "r/a",
                    "state": "OPEN",
                    "author": "app/Our-Bot",
                    "author_is_bot": True,
                },
            },
        },
    }
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(
            request(
                watcher_state=watcher,
                floors_per_repo={"r/a": 10},
                our_bot_logins=["our-bot[bot]"],
            )
        )
    )
    assert any(
        line.startswith("MISSING floor:r/a") and "with 1 PRs waiting" in line
        for line in result.lines
    )


OUTSIDE_NOTE = "NOTE floors do not count bot PRs whose login the landing policy does not declare ours: "


def _open_bots(*authors: str, repo: str = "r/a") -> dict[str, Any]:
    return {
        f"{repo}{i}": {
            "cls": "ready",
            "facts": {
                "repo": repo,
                "state": "OPEN",
                "author": author,
                "author_is_bot": True,
            },
        }
        for i, author in enumerate(authors)
    }


def _floor_lines(prs: dict[str, Any], **overrides: Any) -> list[str]:
    """The floor lines when no person's pull request waits; the recorded merges stay."""
    merged = {k: v for k, v in HEALTHY_WATCHER["prs"].items() if k != "o1"}
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(
            request(
                watcher_state={**HEALTHY_WATCHER, "prs": {**merged, **prs}},
                floors_per_repo={"r/a": 10},
                **overrides,
            )
        )
    )
    return [line for line in result.lines if "floor" in line]


def _write_logins(root: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """The repository write node's document, where the default reader looks for it."""
    folder = root / "node_github_repo_write_effect"
    folder.mkdir(parents=True)
    (folder / "overlay.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))


def _facts(prs: dict[str, Any]) -> dict[str, Any]:
    """The facts as the runtime reads them: no reader of the declared logins is handed in."""
    source = ScriptedTickFactsSource(
        files={
            "/w/state.json": json.dumps({**HEALTHY_WATCHER, "prs": prs}),
            "/f.json": '{"default_per_hour": 1, "per_repo": {"r": 3}}',
        },
        programs={"launchctl": "unused"},
    )
    request_ = ModelThroughputTickFactsRequest(
        now="2026-11-14T05:00:00Z",
        landing_state_dir="/l",
        watcher_state_path="/w/state.json",
        floors_path="/f.json",
        state_dir="/s",
        open_basis="b",
    )
    result = HandlerThroughputTickFacts(source).handle(request_)
    return dict(result.facts.model_dump(exclude_unset=True))


@pytest.mark.parametrize(
    ("login", "key"),
    [
        ("our-bot", "our-bot"),
        ("app/our-bot", "our-bot"),
        ("our-bot[bot]", "our-bot"),
        (" App/Our-Bot[BOT] ", "our-bot"),
        ("our-bot-app/x", "our-bot-app/x"),
        ("[bot]our-bot", "[bot]our-bot"),
        ("", ""),
        (None, ""),
    ],
)
def test_floor_compares_a_login_without_the_marks_of_an_app(
    login: object, key: str
) -> None:
    assert login_key(login) == key


def test_floor_leaves_out_outside_bot_and_names_each_login_once() -> None:
    prs = {
        **_open_bots("vendor-bot[bot]", "vendor-bot[bot]", "app/a-bot"),
        **_open_bots("vendor-bot[bot]", "our-bot", repo="r/b"),
    }
    assert _floor_lines(prs, our_bot_logins=["app/Our-Bot"]) == [
        OUTSIDE_NOTE + "r/a 3 (app/a-bot, vendor-bot[bot]), r/b 1 (vendor-bot[bot])"
    ]


def test_floor_leaves_out_outside_bot_that_carries_no_login() -> None:
    assert _floor_lines(_open_bots(""), our_bot_logins=["our-bot"]) == [
        OUTSIDE_NOTE + "r/a 1 ()"
    ]


def test_floor_leaves_out_outside_bot_by_the_logins_the_write_node_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_logins(
        tmp_path,
        monkeypatch,
        "event_bus: {type: kafka}\ncomment_author_logins: [Our-Bot, second-bot, ' ']\n",
    )
    prs = _open_bots("app/our-bot", "vendor-bot[bot]", "app/second-bot", "")
    person = {"facts": {"author": "our-bot", "author_is_bot": False}}
    # A change the watcher has read nothing of, and a bot's whose login it did not read, are no one's.
    unread = {"u": {"facts": None}, "v": {}}
    unnamed = {"n": {"facts": {"author": None, "author_is_bot": True}}}
    facts = _facts({**prs, **unread, **unnamed, "p": person})
    assert facts["our_bot_logins"] == ["app/our-bot", "app/second-bot"]
    lines = _floor_lines(prs, our_bot_logins=facts["our_bot_logins"])
    assert any("with 2 PRs waiting" in line for line in lines)
    assert OUTSIDE_NOTE + "r/a 2 (, vendor-bot[bot])" in lines


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("comment_author_logins: 7\n", True),
        ("comment_author_logins: []\n", False),
        ("event_bus: {type: kafka}\n", False),
    ],
)
def test_floor_leaves_every_bot_out_when_no_login_can_be_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    text: str,
    said: bool,
) -> None:
    _write_logins(tmp_path, monkeypatch, text)
    assert "our_bot_logins" not in _facts(_open_bots("app/our-bot"))
    told = [
        (r.name, r.levelname, r.getMessage())
        for r in caplog.records
        if "write logins" in r.getMessage()
    ]
    warned = (
        read_write_logins.__module__,
        "WARNING",
        "write logins unreadable: NodeOverlayError",
    )
    assert told == ([warned] if said else [])


def test_floor_asks_for_the_declared_logins_only_when_a_bot_has_a_change() -> None:
    def never() -> frozenset[str]:
        raise AssertionError("no bot is waiting")

    source = ScriptedTickFactsSource(
        files={
            "/w/state.json": json.dumps(HEALTHY_WATCHER),
            "/f.json": '{"default_per_hour": 1, "per_repo": {"r": 3}}',
        },
        programs={"launchctl": "unused"},
    )
    result = HandlerThroughputTickFacts(source, write_logins=never).handle(
        ModelThroughputTickFactsRequest(
            now="2026-11-14T05:00:00Z",
            landing_state_dir="/l",
            watcher_state_path="/w/state.json",
            floors_path="/f.json",
            state_dir="/s",
            open_basis="b",
        )
    )
    assert "our_bot_logins" not in result.facts.model_dump(exclude_unset=True)


def test_floor_and_the_landing_watcher_read_the_declared_logins_the_same_way() -> None:
    assert vars(runtime_watcher_facts)["read_write_logins"] is read_write_logins


def test_floor_facts_node_says_how_it_is_run_and_whose_it_is() -> None:
    text = (
        NODE_DIR.parent / "node_throughput_tick_facts_effect/contract.yaml"
    ).read_text()
    contract = yaml.safe_load(text)
    assert contract["runtime_dispatch"]["on_demand"] == {
        "command": (
            f"uv run onex node {contract['name']} --input <request.json> --output receipt"
        ),
        "owner": "OmniNode Platform Team",
    }


def test_floor_contract_declares_the_declared_logins_as_an_optional_input() -> None:
    declared = _contract()["inputs"]["our_bot_logins"]
    assert (declared["type"], declared["required"]) == ("list", False)
    assert ModelThroughputTickRequest.model_validate(request()).our_bot_logins == []


def test_land_like_operator_logins_compare_case_insensitively() -> None:
    watcher = {
        **HEALTHY_WATCHER,
        "prs": {
            **HEALTHY_WATCHER["prs"],
            "o2": {"facts": {"repo": "r/a", "state": "OPEN", "author": "Alice "}},
        },
    }
    result = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(
            request(watcher_state=watcher, land_like_operator=["alice"])
        )
    )
    assert not any("report-only" in line for line in result.lines)
    report_only = HANDLER.handle(
        ModelThroughputTickRequest.model_validate(request(watcher_state=watcher))
    )
    assert (
        "floors do not count report-only authors' PRs (landing policy): r/a 1"
        in (report_only.lines)[-1]
    )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({}, "now"),
        (request(now="bad"), "now"),
        (request(launchctl="maybe"), "launchctl"),
        (request(watcher_max_minutes=-1), "greater"),
        (request(surprise=1), "surprise|Extra"),
    ],
)
def test_error_chain_refuses_before_the_handler_runs(
    payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        ModelThroughputTickRequest.model_validate(payload)


async def _run(tmp_path: Path, payload: dict[str, Any]) -> RuntimeLocal:
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    await runtime.run_async()
    return runtime


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus_matches_a_captured_case(
    tmp_path: Path,
) -> None:
    case = next(
        c
        for c in PARITY["cases"]
        if c["expected"]["status_line"].startswith("THROUGHPUT OK")
    )
    runtime = await _run(tmp_path, declaring_every_bot(case["request"]))
    result = runtime.handler_result
    assert isinstance(result, ModelThroughputTickResult)
    assert result.model_dump() == case["expected"]
    assert (
        ModelThroughputTickResult.model_validate_json(result.model_dump_json())
        == result
    )


@pytest.mark.asyncio
async def test_golden_chain_over_the_bus_reports_a_stall(tmp_path: Path) -> None:
    runtime = await _run(tmp_path, request(launchctl="not_loaded"))
    result = runtime.handler_result
    assert isinstance(result, ModelThroughputTickResult)
    assert result.exit_code == 1
    assert result.missing == ["controller"]


@pytest.mark.asyncio
async def test_error_chain_over_the_bus_fails_without_a_result(tmp_path: Path) -> None:
    runtime = await _run(tmp_path, {})
    assert runtime.handler_result is None
    (tmp_path / "state2").mkdir()
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(request(launchctl="maybe")))
    refused = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=bad,
        state_root=tmp_path / "state2",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )
    assert await refused.run_async() is EnumWorkflowResult.FAILED
    assert refused.handler_result is None


ACCOUNT_NOTE = (
    "NOTE floors do not count changes of accounts that are not declared ours: "
)


def _open_people(*authors: str, repo: str = "r/a") -> dict[str, Any]:
    return {
        f"{repo}p{i}": {
            "cls": "ready",
            "facts": {
                "repo": repo,
                "state": "OPEN",
                "author": author,
                "author_is_bot": False,
            },
        }
        for i, author in enumerate(authors)
    }


def _waiting_floor(lines: list[str], count: int) -> bool:
    return any(
        line.startswith("MISSING floor:r/a") and f"with {count} PRs waiting" in line
        for line in lines
    )


def test_floor_leaves_out_a_change_of_an_outside_account() -> None:
    """The watcher does not flag every outside account as a bot."""
    prs = _open_people("vendor-ci")
    lines = _floor_lines(
        prs, land_like_operator=["vendor-ci"], our_person_logins=["teammate"]
    )
    assert lines == [ACCOUNT_NOTE + "r/a 1 (vendor-ci)"]


class _Writers(GoalRuleOff):
    def declared_write_logins(self) -> frozenset[str]:
        return frozenset({"writer[bot]", " "})


def _landing_facts(
    author: str, *, bot: bool = False, upstream: str | None = None
) -> ModelLandingFacts:
    """The same watcher reading, through the landing facts handler."""
    head = "a" * 40
    entry = next(iter(_open_people(author, repo="omnimemory").values()))
    base = "stack" if upstream else "dev"
    entry["facts"].update(
        number=1, head_sha=head, created_at=NOW, base=base, author_is_bot=bot
    )
    entry["ci"] = {"sha": head, "verdict": "RED", "red": ["lint"]}
    prs = {"omnimemory#1": entry}
    if upstream:
        prs["omnimemory#2"] = {
            "facts": {
                **entry["facts"],
                "number": 2,
                "state": upstream,
                "head_ref": base,
                "head_sha": "b" * 40,
                "base": "dev",
                "draft": True,
            }
        }
    state = {
        **HEALTHY_WATCHER,
        "branches": {f"omnimemory@{base}": {"sha": "b" * 40}},
        "prs": prs,
    }
    result = HandlerPrLandingWatcherFacts(
        state_source=InMemoryWatcherStateSource(state),
        sink=InMemoryLandingFactsSink(),
        now=lambda: datetime.fromisoformat(NOW),
        goal_admission=_Writers(),
        lab_rule=load_head_lab_line_rule(),
    ).handle(ModelWatcherFactsRequest(correlation_id=UUID(int=1)))
    assert result.facts is not None, result.failure_detail
    return result.facts


def _with_controller(facts: ModelLandingFacts, **fields: Any) -> ModelLandingFacts:
    """The same head in the controller's snapshot, with its own eligibility reading."""
    controller = {**facts.prs[0].model_dump(), "collaborator": False, **fields}
    carry = ModelLandingControllerCarry(
        controller_tick=1,
        observed_at=facts.observed_at,
        facts=ModelLandingFacts.model_validate(
            {**facts.model_dump(), "prs": [controller]}
        ),
        source="fixture",
    )
    return carry_controller_state(facts, carry)


def _workers(facts: ModelLandingFacts) -> list[str]:
    decision = HandlerPrLandingDecision().handle(facts)
    sent = [
        a.subject
        for a in decision.actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    ]
    assert sorted(lease.pr for lease in decision.next_state.leases) == sorted(sent)
    return sent


@pytest.mark.parametrize(
    ("author", "bot", "ours"),
    [
        ("vendor-ci", False, False),
        ("vendor[bot]", True, False),
        ("writer", False, False),
        ("", False, False),
        ("OP", False, True),
        ("app/Writer", True, True),
        ("writer[bot]", False, True),
    ],
)
def test_outside_account_gets_no_worker_even_with_controller_state(
    author: str, bot: bool, ours: bool
) -> None:
    facts = _landing_facts(author, bot=bot)
    expected = ["OmniNode-ai/omnimemory#1"] if ours else []
    assert _workers(facts) == expected
    assert _workers(_with_controller(facts)) == expected
    assert _workers(_with_controller(facts, collaborator=True)) == []


@pytest.mark.parametrize("outside", [True, False])
def test_outside_account_is_excluded_from_reruns_owed_by_a_previous_tick(
    outside: bool,
) -> None:
    facts = _with_controller(_landing_facts("op"), collaborator=outside)
    pr = facts.prs[0]
    member = {"pr": pr.pr, "head_sha": pr.head_sha}
    fix = {**pr.model_dump(), "pr": "OmniNode-ai/omnimemory#2", "state": "merged"}
    companion = {
        "pr": "OmniNode-ai/companion#3",
        "head_sha": "c" * 40,
        "state": "merged",
        "ci": "green",
        "members": [member],
    }
    cause = {
        "key": "cause:OmniNode-ai/omnimemory:aaaaaaaaaaaa",
        "repo": "OmniNode-ai/omnimemory",
        "members": [member],
        "outcome": "cause_fix_submitted",
        "fix_ref": fix["pr"],
    }
    state = {
        "eligibility_reruns": [{"pr": pr.pr, "companion": companion["pr"]}],
        "causes": [cause],
    }
    reading = ModelLandingFacts.model_validate(
        {
            **facts.model_dump(),
            "prs": [pr, fix],
            "companions": [companion],
            "state": state,
        }
    )
    decision = HandlerPrLandingDecision().handle(reading)
    assert {a.kind for a in decision.actions if a.subject == pr.pr} == (
        set()
        if outside
        else {EnumLandingActionKind.ELIGIBILITY_RERUN, EnumLandingActionKind.RERUN}
    )


@pytest.mark.parametrize(
    ("ref", "state", "head", "held"),
    [
        ("OmniNode-ai/omnimemory#2", "OPEN", "c" * 40, True),
        ("omnimemory#2", "open", "c" * 40, True),
        ("omnimemory#2", "MERGED", "c" * 40, False),
        ("omnimemory#2", "CLOSED", "c" * 40, False),
        ("omnimemory#2", "OPEN", None, False),  # an unjudged issue
        ("omnimemory#1", "OPEN", "a" * 40, False),  # the PR itself
    ],
)
def test_open_upstream_holds_a_worker_without_a_previous_judgement(
    ref: str, state: str, head: str | None, held: bool
) -> None:
    facts = _with_controller(
        _landing_facts("op"),
        blocker_refs=[{"ref": ref, "state": state, "head_sha": head}],
    )
    expected = [] if held else ["OmniNode-ai/omnimemory#1"]
    assert _workers(facts) == expected


def test_open_upstream_in_the_watcher_holds_until_the_stack_base_merges() -> None:
    facts = _landing_facts("op", upstream="OPEN")
    assert _workers(facts) == []
    carried = _with_controller(facts, parents=[], open_parents=[], blocker_refs=[])
    assert _workers(carried) == []
    first = HandlerPrLandingDecision().handle(carried)
    merged = _landing_facts("op", upstream="MERGED")
    following = merged.model_copy(
        update={"state": first.next_state, "tick": facts.tick + 1}
    )
    assert _workers(following) == ["OmniNode-ai/omnimemory#1"]


@pytest.mark.parametrize("blocked_by", ["stack", "outside_account", "cross_repo"])
def test_open_upstream_excludes_a_change_from_shared_worker_selection(
    blocked_by: str,
) -> None:
    facts = _landing_facts("op")
    (pr,) = facts.prs
    entries = [
        {
            **pr.model_dump(),
            "pr": f"OmniNode-ai/omnimemory#{i}",
            "head_sha": str(i) * 40,
            "red_annotations": {"lint": "AssertionError: expected a valid result"},
        }
        for i in range(1, 4)
    ]
    snapshot = {**facts.model_dump(), "prs": entries}
    (cause,) = _workers(ModelLandingFacts.model_validate(snapshot))
    assert cause.startswith("cause:")
    if blocked_by == "cross_repo":
        owner = "OmniNode-ai/upstream#4"
        entries.append({**pr.model_dump(), "pr": owner, "suspensions": ["draft"]})
        snapshot["cross_repo_causes"] = [{"check": "lint", "owner": owner}]
        assert _workers(ModelLandingFacts.model_validate(snapshot)) == []
        return
    if blocked_by == "outside_account":
        entries[0]["collaborator"] = True
    else:
        entries[0]["parents"] = entries[0]["open_parents"] = [
            "OmniNode-ai/omnimemory#4"
        ]
    sent = _workers(ModelLandingFacts.model_validate(snapshot))
    assert sent
    assert set(sent) <= {"OmniNode-ai/omnimemory#2", "OmniNode-ai/omnimemory#3"}


def _shared_repair_workers(
    facts: ModelLandingFacts, change: dict[str, Any]
) -> list[str]:
    annotation = {"lint": "AssertionError: expected a valid result"}
    change = {**change, "red_annotations": annotation}
    entries = [change]
    for number in (5, 6):
        entries.append(
            {
                **change,
                "pr": f"OmniNode-ai/omnimemory#{number}",
                "head_sha": str(number) * 40,
                "red_annotations": annotation,
                "parents": [],
                "open_parents": [],
                "blocker_refs": [],
            }
        )
    return _workers(
        ModelLandingFacts.model_validate({**facts.model_dump(), "prs": entries})
    )


@pytest.mark.parametrize("judged", [True, False])
def test_standing_external_blocker_joins_no_shared_repair(judged: bool) -> None:
    facts = _landing_facts("op")
    change = facts.prs[0].model_dump()
    change["blocker_refs"] = [
        {"ref": "omnimemory#4", "state": "OPEN", "head_sha": None}
    ]
    if judged:
        change["external_judged"] = [
            {
                "ref": "omnimemory#4",
                "kind": "upstream_open",
                "head_sha": change["head_sha"],
                "judged_at": facts.observed_at,
            }
        ]
    sent = _shared_repair_workers(facts, change)
    if judged:
        assert not any(subject.startswith("cause:") for subject in sent)
        assert change["pr"] not in sent
    else:
        assert any(subject.startswith("cause:") for subject in sent)


@pytest.mark.parametrize("stacked", [False, True])
def test_parked_stacked_change_gets_no_repair_of_its_own(stacked: bool) -> None:
    facts = _landing_facts("op")
    change = facts.prs[0].model_dump()
    change["red_annotations"] = {"lint": "AssertionError: expected a valid result"}
    parents = ["OmniNode-ai/omnimemory#4"] if stacked else []
    change["parents"] = parents
    change["open_parents"] = parents
    state = {
        "records": [
            {
                "pr": change["pr"],
                "parked_head": change["head_sha"],
                "parked_fingerprint": hashlib.sha256(b"").hexdigest(),
            }
        ]
    }
    sent = _workers(
        ModelLandingFacts.model_validate(
            {**facts.model_dump(), "prs": [change], "state": state}
        )
    )
    if stacked:
        assert sent == []
    else:
        assert len(sent) == 1
        assert sent[0].startswith("cause:")


@pytest.mark.parametrize("upstream", ["OPEN", "MERGED"])
def test_stacked_change_the_watcher_reads_joins_no_shared_repair(
    upstream: str,
) -> None:
    facts = _landing_facts("op", upstream=upstream)
    change = facts.prs[0].model_dump()
    sent = _shared_repair_workers(facts, change)
    if upstream == "OPEN":
        assert not any(subject.startswith("cause:") for subject in sent)
        assert change["pr"] not in sent
    else:
        assert any(subject.startswith("cause:") for subject in sent)


def test_stacked_change_the_controller_does_not_show_stays_out_of_shared_repair() -> (
    None
):
    facts = _with_controller(
        _landing_facts("op", upstream="OPEN"),
        parents=[],
        open_parents=[],
        blocker_refs=[],
    )
    change = facts.prs[0].model_dump()
    sent = _shared_repair_workers(facts, change)
    assert not any(subject.startswith("cause:") for subject in sent)
    assert change["pr"] not in sent


def test_floor_counts_the_operator_and_each_declared_person() -> None:
    operator = HEALTHY_WATCHER["operator"]
    prs = _open_people(operator, "Team-Mate", "vendor-ci", "vendor-ci")
    lines = _floor_lines(
        prs,
        land_like_operator=["team-mate", "vendor-ci"],
        our_person_logins=["team-mate"],
    )
    assert _waiting_floor(lines, 2)
    assert ACCOUNT_NOTE + "r/a 2 (vendor-ci)" in lines


@pytest.mark.parametrize("declared", [None, [], ["", " "]])
def test_floor_counts_every_person_when_no_account_is_declared(
    declared: list[str] | None,
) -> None:
    extra = {} if declared is None else {"our_person_logins": declared}
    lines = _floor_lines(
        _open_people("vendor-ci"), land_like_operator=["vendor-ci"], **extra
    )
    assert _waiting_floor(lines, 1)
    assert not [line for line in lines if line.startswith(ACCOUNT_NOTE)]


def test_floor_says_why_every_person_is_counted() -> None:
    lines = _floor_lines(
        _open_people("vendor-ci"),
        land_like_operator=["vendor-ci"],
        our_person_logins_error="no login is declared",
    )
    assert _waiting_floor(lines, 1)
    assert "NOTE floors count every person's change: no login is declared" in lines


def test_floor_keeps_a_change_with_no_author_as_report_only() -> None:
    lines = _floor_lines(_open_people(""), our_person_logins=["teammate"])
    assert lines == [
        "NOTE floors do not count report-only authors' PRs (landing policy): r/a 1"
    ]


def test_floor_judges_a_bot_by_the_bot_list_only() -> None:
    lines = _floor_lines(
        _open_bots("our-bot[bot]"),
        our_bot_logins=["our-bot"],
        our_person_logins=["teammate"],
    )
    assert _waiting_floor(lines, 1)


def _people_facts(
    prs: dict[str, Any], team: list[str], writers: list[str] | None = None
) -> dict[str, Any]:
    source = ScriptedTickFactsSource(
        files={
            "/w/state.json": json.dumps({**HEALTHY_WATCHER, "prs": prs}),
            "/f.json": '{"default_per_hour": 1, "per_repo": {"r": 3}}',
        },
        programs={"launchctl": "unused"},
    )
    handler = HandlerThroughputTickFacts(
        source,
        write_logins=lambda: frozenset(writers or []),
        collaborator_logins=lambda: frozenset(team),
    )
    result = handler.handle(
        ModelThroughputTickFactsRequest(
            now="2026-11-14T05:00:00Z",
            landing_state_dir="/l",
            watcher_state_path="/w/state.json",
            floors_path="/f.json",
            state_dir="/s",
            open_basis="b",
        )
    )
    return dict(result.facts.model_dump(exclude_unset=True))


def test_floor_facts_name_the_declared_people_and_the_floor_uses_them() -> None:
    prs = _open_people("Team-Mate", "writer-person", "vendor-ci")
    facts = _people_facts(prs, ["Team-Mate", " "], ["Writer-Person"])
    assert facts["our_person_logins"] == ["team-mate", "writer-person"]
    assert "our_person_logins_error" not in facts
    lines = _floor_lines(
        prs,
        land_like_operator=facts["land_like_operator"],
        our_person_logins=facts["our_person_logins"],
    )
    assert _waiting_floor(lines, 2)


def test_floor_facts_say_when_no_person_is_declared() -> None:
    facts = _people_facts(_open_people("vendor-ci"), [], ["writer-person"])
    assert "our_person_logins" not in facts
    assert facts["our_person_logins_error"] == (
        "the declared collaborator logins are empty or unreadable"
    )


@pytest.mark.parametrize(
    "prs",
    [
        {},
        _open_people(HEALTHY_WATCHER["operator"]),
        _open_people(""),
        _open_bots("vendor-bot[bot]"),
        {"m": {"facts": {"author": "vendor-ci", "state": "MERGED"}}},
        {"u": {"facts": None}, "v": {}},
    ],
)
def test_floor_facts_read_no_roster_when_no_other_person_has_an_open_change(
    prs: dict[str, Any],
) -> None:
    facts = _people_facts(prs, [])
    assert "our_person_logins" not in facts
    assert "our_person_logins_error" not in facts


@pytest.mark.parametrize(
    ("text", "logins"),
    [
        ("collaborator_logins: [Team-Mate]\n", ["team-mate"]),
        ("collaborator_logins: 7\n", None),
        ("schema_version: 1\n", None),
    ],
)
def test_floor_reads_the_declared_collaborator_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, logins: list[str] | None
) -> None:
    folder = tmp_path / "hygiene_collaborator_roster"
    folder.mkdir(parents=True)
    (folder / "overlay.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    facts = _facts(_open_people("vendor-ci"))
    assert facts.get("our_person_logins") == logins


def test_floor_contracts_declare_the_person_logins() -> None:
    declared = _contract()["inputs"]
    assert declared["our_person_logins"]["required"] is False
    assert declared["our_person_logins_error"]["required"] is False
    request_ = ModelThroughputTickRequest.model_validate(request())
    assert request_.our_person_logins == []
    assert request_.our_person_logins_error is None


def test_floor_takes_a_login_declared_twice_and_a_very_long_list() -> None:
    declared = [f"person-{i}" for i in range(20000)] + ["team-mate", "Team-Mate"]
    lines = _floor_lines(
        _open_people("team-mate", "vendor-ci"),
        land_like_operator=["team-mate", "vendor-ci"],
        our_person_logins=declared,
    )
    assert _waiting_floor(lines, 1)


def test_floor_refuses_person_logins_that_are_not_a_list() -> None:
    with pytest.raises(ValidationError):
        ModelThroughputTickRequest.model_validate(request(our_person_logins="a"))


def test_floor_facts_read_the_write_logins_once_for_bots_and_people() -> None:
    reads: list[str] = []

    def writers() -> frozenset[str]:
        reads.append("read")
        return frozenset({"our-bot"})

    source = ScriptedTickFactsSource(
        files={
            "/w/state.json": json.dumps(
                {
                    **HEALTHY_WATCHER,
                    "prs": {**_open_bots("our-bot[bot]"), **_open_people("vendor-ci")},
                }
            ),
            "/f.json": '{"default_per_hour": 1, "per_repo": {"r": 3}}',
        },
        programs={"launchctl": "unused"},
    )
    result = HandlerThroughputTickFacts(
        source,
        write_logins=writers,
        collaborator_logins=lambda: frozenset({"team-mate"}),
    ).handle(
        ModelThroughputTickFactsRequest(
            now="2026-11-14T05:00:00Z",
            landing_state_dir="/l",
            watcher_state_path="/w/state.json",
            floors_path="/f.json",
            state_dir="/s",
            open_basis="b",
        )
    )
    assert reads == ["read"]
    assert result.facts.our_bot_logins == ["our-bot[bot]"]
    assert result.facts.our_person_logins == ["our-bot", "team-mate"]
