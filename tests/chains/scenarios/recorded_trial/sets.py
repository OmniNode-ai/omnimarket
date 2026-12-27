# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two recorded case sets that are laid out from committed fixtures (OMN-28227).

The landing reducer's rows come from the typed test builders and its expectations from
``counterexamples.yaml`` and the transition table. The GitHub effect's commands and
exchanges come from the recorded fixtures, each of which states its own outcome. No
expected value here was read from a handler's answer.

The landing reducer's contract declares no event bus, so its two topics are made up.
Only that node has made-up topics.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.enums.enum_chain_scenario_binding_target import (
    EnumChainScenarioBindingTarget,
)
from omnibase_core.enums.enum_chain_scenario_break import (
    EnumChainScenarioBreak,
)
from omnibase_core.enums.enum_chain_scenario_fault_kind import (
    EnumChainScenarioFaultKind,
)
from omnibase_core.enums.enum_chain_scenario_kind import (
    EnumChainScenarioKind,
)
from omnibase_core.enums.enum_chain_scenario_oracle_basis import (
    EnumChainScenarioOracleBasis,
)
from omnibase_core.enums.enum_chain_scenario_reading import (
    EnumChainScenarioReading,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_binding import (
    ModelChainScenarioBinding,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_case import (
    ModelChainScenarioCase,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_expected_event import (
    ModelChainScenarioExpectedEvent,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_failure_event import (
    ModelChainScenarioFailureEvent,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_fault import (
    ModelChainScenarioFault,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_input import (
    ModelChainScenarioInput,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_ledger_row import (
    ModelChainScenarioLedgerRow,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_oracle import (
    ModelChainScenarioOracle,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_subcontract import (
    ModelChainScenarioSubcontract,
)

from tests.unit.nodes.node_pr_landing_reducer._builders import (
    observation,
    reducer_cases,
    start_row,
)

_GITHUB_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures/pr_landing/github"
_NODES = Path(__file__).resolve().parents[4] / "src/omnimarket/nodes"
_BREAKS = (
    EnumChainScenarioBreak.DROP_TERMINAL_PUBLISH,
    EnumChainScenarioBreak.WRONG_CORRELATION_ID,
)

REDUCER = "node_pr_landing_reducer"
GITHUB = "node_pr_landing_github_effect"

REDUCER_IN = "onex.trial.pr-landing-reduce.v1"  # made up: no event bus declared
REDUCER_OUT = "onex.trial.pr-landing-reduced.v1"  # made up

_PENDING = {"state": "CHECKS_PENDING", "head": "h1", "seq": 2}
_HEAD_CHECKS = {"kind": "head_checks", "head": "h1"}
# name: the id of a documented counterexample, or
# (start row, observation, trigger, state, intent kinds, source)
_REDUCER_TABLE: dict[str, str | tuple[Any, ...]] = {
    "p1_reordered_older_push_is_dropped": "F1-reordered-older-push",
    "p2_older_ready_after_newer_draft_is_dropped": "F2-older-ready-after-newer-draft",
    "p3_draft_while_armed_disarms": "F3-draft-while-armed",
    "p4_green_on_held_row_parks": "F3-green-verdict-on-held-row",
    "p5_push_during_companion_pending": "F4-push-during-companion-pending",
    "p6_companion_merged_by_other_pr": "F5-companion-merged-by-the-other-pr",
    "p7_late_answer_from_superseded_command_is_dropped": (
        "F5-stale-declined-for-another-command"
    ),
    "p8_disarm_cancels_unsent_arm": "F6-disarm-cancels-unsent-arm",
    "p9_stale_check_result_is_reread_not_rerun": "F7-reread-beats-rerun",
    "p10_parked_draft_is_not_stalled": "R2a-parked-draft-is-not-stalled",
    "p11_new_head_on_confirmed_arm_disarms": "R4-new-head-on-a-confirmed-arm",
    "p12_merged_reaches_terminal": "F9-terminal-resent-after-crash",
    "p13_repeated_merged_is_dropped": (
        {"state": "MERGED", "head": "h1", "seq": 3, "episode": 0},
        {"kind": "merged"},
        None,
        "MERGED",
        [],
        "F9 second step: a re-sent terminal is dropped",
    ),
    "p14_stop_halfway_bound_expired_needs_agent": (
        {**_PENDING, "episode": 0, "state_entry_generation": 1},
        {"kind": "bound_expired", "episode": 0, "state_entry_generation": 1},
        "completion_bound_expired",
        "NEEDS_AGENT",
        ["agent_needed"],
        "fsm row 42",
    ),
    "p15_green_verdict_arms": (
        _PENDING,
        {**_HEAD_CHECKS, "verdict": "green"},
        "verdict_green",
        "READY",
        ["github.arm"],
        "fsm row 25",
    ),
    "p16_gate_withheld_returns_to_checks": (
        {"state": "READY", "head": "h1", "seq": 2, "armed": "auto_merge"},
        {"kind": "gate_withheld", "head": "h1"},
        "gate_withheld",
        "CHECKS_PENDING",
        ["github.read_head_checks"],
        "fsm row OMN-20866",
    ),
    "p17_real_red_needs_agent": (
        _PENDING,
        {**_HEAD_CHECKS, "verdict": "product_failed"},
        "verdict_real_red",
        "NEEDS_AGENT",
        ["agent_needed"],
        "fsm row 32",
    ),
    "p18_pending_verdict_reads_again": (
        _PENDING,
        {**_HEAD_CHECKS, "verdict": "pending"},
        "verdict_pending",
        "CHECKS_PENDING",
        ["github.read_head_checks"],
        "fsm row 33",
    ),
}

# name: (fixture, mode, gate, forbidden send: "mutation", "any" or none)
_GITHUB_TABLE: dict[str, tuple[str, str, str, str | None]] = {
    "h1_read_pr_state": ("read_pr_state_200", "enforce", "pass", None),
    "h2_conditional_read_unchanged": ("read_pr_state_304", "enforce", "pass", None),
    "h3_clean_pr_merges_at_head": (
        "arm_auto_merge_clean_merges",
        "enforce",
        "pass",
        None,
    ),
    "h4_moved_head_refused_without_mutation": (
        "arm_auto_merge_refused_head_moved",
        "enforce",
        "pass",
        "mutation",
    ),
    "h5_draft_refused_without_mutation": (
        "arm_auto_merge_refused_draft",
        "enforce",
        "pass",
        "mutation",
    ),
    "h6_hold_label_refused_without_mutation": (
        "arm_auto_merge_refused_hold_label",
        "enforce",
        "pass",
        "mutation",
    ),
    "h7_secondary_rate_limit": (
        "rerun_runs_403_secondary_rate_limit",
        "enforce",
        "pass",
        None,
    ),
    "h8_update_branch_head_moved": (
        "update_branch_422_head_moved",
        "enforce",
        "pass",
        None,
    ),
    "h9_repeated_arm_already_armed_no_mutation": (
        "arm_auto_merge_already_armed",
        "enforce",
        "pass",
        "mutation",
    ),
    "h10_enqueue": ("enqueue_200", "enforce", "pass", None),
    "h11_ledger_hold_withholds_the_arm": (
        "arm_auto_merge_clean_merges",
        "enforce",
        "hold",
        "mutation",
    ),
    "h12_dry_run_sends_nothing": ("rerun_runs_201", "dry_run", "pass", "any"),
}


# The GitHub effect authorizes each arm or enqueue against the lane's own setting,
# and the contract's default acts on nothing. These cases state a lane that acts, so
# the replay binds what the node's unit tests bind. Without it the ledger-hold case
# would pass because every arm is withheld.
LANE_SETTINGS: dict[str, dict[str, str]] = {
    GITHUB: {
        "ONEX_PR_LANDING_GITHUB_MODE": "enforce",
        "ONEX_PR_LANDING_ARM_ACTION_MODE": "enforce",
    }
}


def _golden(
    name: str,
    topic: str,
    payload: Any,
    out: str,
    fields: Any,
    source: str,
    correlation_field: str | None = None,
) -> ModelChainScenarioCase:
    return ModelChainScenarioCase(
        case_name=name,
        kind=EnumChainScenarioKind.GOLDEN,
        input=ModelChainScenarioInput(
            topic=topic, payload=payload, correlation_field=correlation_field
        ),
        expected_events=(ModelChainScenarioExpectedEvent(topic=out, fields=fields),),
        oracle=ModelChainScenarioOracle(
            basis=EnumChainScenarioOracleBasis.CONTRACT_RULE, statement=source
        ),
        breaks=_BREAKS,
    )


def _github_topics() -> tuple[str, str, str]:
    """The effect's request, completed and failed topics, from its own contract."""
    path = _NODES / GITHUB / "contract.yaml"
    bus = yaml.safe_load(path.read_text(encoding="utf-8"))["event_bus"]
    (requested,) = bus["subscribe_topics"]
    (completed,) = [t for t in bus["publish_topics"] if "completed" in t]
    (failed,) = [t for t in bus["publish_topics"] if "failed" in t]
    return requested, completed, failed


def _reducer_cases() -> list[ModelChainScenarioCase]:
    documented = {c["id"]: c for c in reducer_cases()}
    cases = []
    for name, spec in _REDUCER_TABLE.items():
        if isinstance(spec, str):
            doc = documented[spec]
            step = doc["steps"][0]
            start, seen, expect = doc["start"], step["obs"], step["expect"]
            dropped = "drop" in expect
            trigger = None if dropped else expect.get("trigger")
            state = start["state"] if dropped else expect["to"]
            intents = [] if dropped else expect.get("intents")
            source = f"counterexamples.yaml {spec} step 1"
        else:
            start, seen, trigger, state, intents, source = spec
        payload = {
            "state": start_row(start).model_dump(mode="json"),
            "observation": observation(seen, 0).model_dump(mode="json"),
        }
        fields: dict[str, Any] = {"trigger": trigger, "state.state": state}
        if intents is not None:
            fields["intents[].kind"] = intents
        cases.append(_golden(name, REDUCER_IN, payload, REDUCER_OUT, fields, source))
    return cases


def _renamed(value: Any, names: dict[str, str], number: tuple[int, int]) -> Any:
    """``value`` with each old name in its strings and the old PR number replaced."""
    if isinstance(value, dict):
        return {k: _renamed(v, names, number) for k, v in value.items()}
    if isinstance(value, list):
        return [_renamed(v, names, number) for v in value]
    if isinstance(value, str):
        for old, new in names.items():
            value = value.replace(old, new)
        return value
    return number[1] if type(value) is int and value == number[0] else value


@cache
def _github() -> tuple[list[ModelChainScenarioCase], list[dict[str, Any]]]:
    """The cases, and what each case's GitHub stand-in is to answer."""
    requested, completed, refused = _github_topics()
    cases: list[ModelChainScenarioCase] = []
    wire: list[dict[str, Any]] = []
    for index, (name, spec) in enumerate(_GITHUB_TABLE.items()):
        fixture, mode, gate, forbid = spec
        path = _GITHUB_FIXTURES / f"{fixture}.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        command = doc["command"]
        pr, old_pr = 9101 + index, command["pr_number"]
        head, node = command.get("head_sha"), command.get("pr_node_id")

        # One number, head and node id per case, so a send names its case.
        names = {f"/pulls/{old_pr}": f"/pulls/{pr}"}
        names[f"/issues/{old_pr}"] = f"/issues/{pr}"
        if head:
            names[head] = f"{index + 1:040x}"
        if node:
            names[node] = f"PR_case{index}"
        command = _renamed(command, names, (old_pr, pr))
        exchanges = _renamed(doc["exchanges"], names, (old_pr, pr))
        first = exchanges[0]["request"]
        wire.append(
            {
                "pr": pr,
                "gate": gate,
                "forbid": forbid,
                "first": [first["method"], first["path"], first.get("body")],
                "exchanges": exchanges,
            }
        )
        expected = doc["expected"]
        failed = expected["outcome"] == "failed" or gate == "hold"
        fields: dict[str, Any] = {"operation": doc["operation"], "pr_number": pr}
        if failed:
            fields["reason"] = (
                "gate_withheld" if gate == "hold" else expected["failure_reason"]
            )
        elif mode == "dry_run":
            fields.update({"mode": "dry_run", "http_statuses": []})
        else:
            fields["not_modified"] = expected["not_modified"]
        payload = {
            **command,
            "operation": doc["operation"],
            "mode": mode,
            "correlation_id": "00000000-0000-4000-9400-000000000000",
        }
        case = _golden(
            name,
            requested,
            payload,
            refused if failed else completed,
            fields,
            f"contract operation {doc['operation']}; fixture {fixture} "
            f"({doc['provenance']})",
            correlation_field="correlation_id",
        )
        if failed:
            limited = "rate_limit" in str(expected["failure_reason"])
            kind = EnumChainScenarioFaultKind.BAD_PAYLOAD
            if limited:
                kind = EnumChainScenarioFaultKind.DEPENDENCY_DOWN
            case = ModelChainScenarioCase(
                case_name=case.case_name,
                kind=EnumChainScenarioKind.ERROR,
                input=case.input,
                expected_events=case.expected_events,
                oracle=case.oracle,
                breaks=case.breaks,
                failure="github_refused",
                fault=ModelChainScenarioFault(
                    kind=kind, boundary="transport", max_dependency_calls=1
                ),
                ledger_failure_row=ModelChainScenarioLedgerRow(
                    row_type="FRICTION", subject="pr_landing_github"
                ),
                reading=EnumChainScenarioReading.NOT_WORKING,
            )
        cases.append(case)
    return cases, wire


def github_wire() -> list[dict[str, Any]]:
    return _github()[1]


def _block(scenario: ModelChainScenarioSubcontract) -> dict[str, Any]:
    return scenario.model_dump(mode="json", exclude_unset=True)


def built_set(node_name: str) -> dict[str, Any] | None:
    """The keys to lay over the node's contract, or None for a set kept as YAML."""
    laid: dict[str, Any] = {}
    if node_name == REDUCER:
        handler = {
            "module": f"omnimarket.nodes.{REDUCER}.handlers.handler_pr_landing_reducer",
            "name": "HandlerPrLandingReducer",
        }
        laid["event_bus"] = {
            "subscribe_topics": [REDUCER_IN],
            "publish_topics": [REDUCER_OUT],
        }
        laid["handler_routing"] = {
            "handlers": [{"topic": REDUCER_IN, "handler": handler}]
        }
        scenario = ModelChainScenarioSubcontract(
            schema_version=1,
            success_topic=REDUCER_OUT,
            cases=tuple(_reducer_cases()),
        )
    elif node_name == GITHUB:
        _requested, completed, refused = _github_topics()
        scenario = ModelChainScenarioSubcontract(
            schema_version=1,
            success_topic=completed,
            failures=(
                ModelChainScenarioFailureEvent(name="github_refused", topic=refused),
            ),
            bindings=tuple(
                ModelChainScenarioBinding(
                    name=name,
                    target=EnumChainScenarioBindingTarget.CONSTRUCTOR_KWARG,
                    attribute=attribute,
                    in_memory_factory=(
                        f"tests.chains.scenarios.recorded_trial_doubles:{factory}"
                    ),
                )
                for name, attribute, factory in (
                    ("transport", "transport", "gh_transport"),
                    ("gate", "gate_facts_factory", "gh_gate_factory"),
                    ("pending", "command_pending", "gh_pending"),
                )
            ),
            cases=tuple(_github()[0]),
        )
    else:
        return None
    laid["chain_scenarios"] = _block(scenario)
    return laid
