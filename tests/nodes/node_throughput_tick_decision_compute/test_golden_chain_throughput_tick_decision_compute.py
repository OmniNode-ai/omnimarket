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

import importlib
import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

import omnimarket.nodes.node_throughput_tick_decision_compute as node_package
from omnimarket.handlers.declared_write_logins import login_key
from omnimarket.handlers.node_overlay_reader import read_write_logins
from omnimarket.nodes.node_pr_landing_watcher_facts_effect import (
    runtime_watcher_facts,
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

HEALTHY_WATCHER = {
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
    assert runtime_watcher_facts.read_write_logins is read_write_logins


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
