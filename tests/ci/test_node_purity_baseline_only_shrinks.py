# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node shape ratchet (OMN-27106): a new node in the wrong shape is refused, and the lists only shrink.

Each case builds a small tree of node packages, records its lists with the node's own ``write-lists``, keeps a copy
as the merge base's, and then changes the tree the way a pull request would.
"""

from __future__ import annotations

import shutil
import textwrap
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_shape_ratchet_effect.handlers.handler_shape_ratchet import (
    HandlerShapeRatchet,
)
from omnimarket.nodes.node_shape_ratchet_effect.models import (
    EnumShapeRule,
    ModelShapeRatchetRequest,
    ModelShapeRatchetVerdict,
)
from omnimarket.nodes.node_shape_ratchet_effect.overlay import load_policy
from omnimarket.nodes.node_shape_ratchet_effect.runtime_shape_ratchet import (
    build_container,
    main,
)

pytestmark = pytest.mark.unit

_PURE = "def handle(request: int) -> int:\n    return request + 1\n"
_OUTSIDE = (
    "import httpx\n\n\ndef handle(url: str) -> object:\n    return httpx.get(url)\n"
)
_CLOCK = (
    "from datetime import UTC, datetime\n\n\ndef handle(request: int) -> object:\n"
    "    return datetime.now(UTC)\n"
)


def _node(
    root: Path, name: str, kind: str, handler: str = _PURE, **contract: object
) -> Path:
    directory = root / "src/omnimarket/nodes" / name
    (directory / "handlers").mkdir(parents=True, exist_ok=True)
    document = {"name": name, "node_type": f"{kind.upper()}_GENERIC", **contract}
    (directory / "contract.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    (directory / "handlers/handler.py").write_text(handler, encoding="utf-8")
    return directory / "handlers/handler.py"


def _judge(
    root: Path, *, base: Path | None = None, write: bool = False
) -> ModelShapeRatchetVerdict:
    return (
        build_container()
        .get_service(HandlerShapeRatchet)
        .handle(
            ModelShapeRatchetRequest(
                root=str(root),
                base_list_dir=None if base is None else str(base),
                write_lists=write,
            )
        )
    )


def _record(root: Path) -> Path:
    """Write the lists of the tree and return a copy standing for the merge base's."""
    assert _judge(root, write=True).ok
    base = root / "merge-base-lists"
    shutil.copytree(root / load_policy().list_dir, base)
    return base


def _of(verdict: ModelShapeRatchetVerdict, rule: EnumShapeRule) -> tuple[int, int]:
    judged = next(item for item in verdict.lists if item.rule is rule)
    return judged.found, judged.listed


def test_adds_one_impure_handler_and_expects_a_refusal(tmp_path: Path) -> None:
    _node(tmp_path, "node_old_compute", "compute", _OUTSIDE)
    _node(tmp_path, "node_new_compute", "compute")
    base = _record(tmp_path)
    assert _judge(tmp_path, base=base).ok
    _node(tmp_path, "node_new_compute", "compute", _OUTSIDE)

    verdict = _judge(tmp_path, base=base)

    assert not verdict.ok
    new = [entry for item in verdict.lists for entry in item.new]
    assert any(
        "node_new_compute" in entry and "import of httpx" in entry for entry in new
    )
    assert not any("node_old_compute" in entry for entry in new)


def test_an_entry_the_merge_base_does_not_hold_is_refused(tmp_path: Path) -> None:
    _node(tmp_path, "node_new_compute", "compute")
    base = _record(tmp_path)
    _node(tmp_path, "node_new_compute", "compute", _OUTSIDE)
    # The author deletes the lists and writes them again so the new break is listed.
    shutil.rmtree(tmp_path / load_policy().list_dir)
    assert _judge(tmp_path, write=True).ok

    verdict = _judge(tmp_path, base=base)

    assert not verdict.ok
    assert any(item.raised for item in verdict.lists)


def test_write_lists_never_adds_an_entry_to_an_existing_list(tmp_path: Path) -> None:
    _node(tmp_path, "node_new_compute", "compute")
    base = _record(tmp_path)
    _node(tmp_path, "node_new_compute", "compute", _OUTSIDE)

    verdict = _judge(tmp_path, base=base, write=True)

    assert not verdict.ok
    assert _of(verdict, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK) == (1, 0)


def test_baseline_decreases(tmp_path: Path) -> None:
    _node(tmp_path, "node_old_compute", "compute", _OUTSIDE)
    base = _record(tmp_path)
    before = _of(_judge(tmp_path), EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK)[1]
    _node(tmp_path, "node_old_compute", "compute")

    mended = _judge(tmp_path, base=base)
    assert not mended.ok
    assert any(item.stale for item in mended.lists)

    assert _judge(tmp_path, base=base, write=True).ok
    after = _judge(tmp_path, base=base)
    assert after.ok
    assert before > 0
    assert _of(after, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK) == (0, 0)


@pytest.mark.parametrize(
    ("kind", "handler", "contract", "rule"),
    [
        ("compute", _OUTSIDE, {}, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK),
        ("compute", _CLOCK, {}, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK),
        ("reducer", _OUTSIDE, {}, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK),
        ("reducer", _CLOCK, {}, EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK),
        (
            "reducer",
            _PURE,
            {"event_bus": {"publish_topics": ["onex.cmd.omnimarket.do-it.v1"]}},
            EnumShapeRule.REDUCER_SENDS_COMMAND,
        ),
        (
            "reducer",
            _PURE,
            {"published_events": [{"topic": "onex.cmd.omnimarket.do-it.v1"}]},
            EnumShapeRule.REDUCER_SENDS_COMMAND,
        ),
        (
            "orchestrator",
            _PURE,
            {"state_io": {"table": "rows"}},
            EnumShapeRule.ORCHESTRATOR_STATE_IO,
        ),
        ("orchestrator", _OUTSIDE, {}, EnumShapeRule.ORCHESTRATOR_OUTSIDE_WORK),
        (
            "widget",
            _PURE,
            {},
            EnumShapeRule.NODE_KIND_UNREADABLE,
        ),
    ],
)
def test_a_planted_break_fails_and_removing_it_passes(
    tmp_path: Path,
    kind: str,
    handler: str,
    contract: dict[str, object],
    rule: EnumShapeRule,
) -> None:
    _node(tmp_path, "node_clean_compute", "compute")
    base = _record(tmp_path)
    planted = _node(tmp_path, "node_planted", kind, handler, **contract)

    verdict = _judge(tmp_path, base=base)

    assert not verdict.ok
    assert [item.rule for item in verdict.lists if item.new] == [rule]
    shutil.rmtree(planted.parents[1])
    assert _judge(tmp_path, base=base).ok


def test_what_each_kind_may_do_is_not_reported(tmp_path: Path) -> None:
    _node(tmp_path, "node_a_effect", "effect", _OUTSIDE)
    _node(tmp_path, "node_b_orchestrator", "orchestrator", _CLOCK)
    _node(
        tmp_path,
        "node_c_orchestrator",
        "orchestrator",
        event_bus={"publish_topics": ["onex.cmd.omnimarket.do-it.v1"]},
    )
    _node(
        tmp_path,
        "node_d_reducer",
        "reducer",
        **_BOTH_TOPICS,
        chain_scenarios=_scenarios("GOLDEN", "ERROR"),
    )
    assert _judge(tmp_path, write=True).ok
    assert all(item.found == 0 for item in _judge(tmp_path).lists)


@pytest.mark.parametrize(
    "handler",
    [
        "from pydantic import TypeAdapter\n\nROWS = TypeAdapter(list[int])\n",
        "import subprocess\n\nFAILURES = (subprocess.SubprocessError,)\n",
        "from subprocess import CompletedProcess\n\nResult = CompletedProcess[str]\n",
        "from urllib.error import URLError\n\nFAILURES = (URLError,)\n",
        "from collections.abc import Mapping\n\n\n"
        "def handle(environ: Mapping[str, str]) -> str:\n"
        "    return environ.get('HOME', '') + environ['USER']\n",
    ],
)
def test_a_name_that_does_no_outside_work_is_not_reported(
    tmp_path: Path, handler: str
) -> None:
    _node(tmp_path, "node_a_compute", "compute", handler)
    assert _judge(tmp_path, write=True).ok
    assert all(item.found == 0 for item in _judge(tmp_path).lists)


@pytest.mark.parametrize(
    "handler",
    [
        "import subprocess\n\nrun = subprocess.run\n",
        "from subprocess import run\n",
        "import os\nfrom collections.abc import Mapping\n\n\n"
        "def handle(environ: Mapping[str, str] | None = None) -> str:\n"
        "    environ = os.environ if environ is None else environ\n"
        "    return environ.get('HOME', '')\n",
        "from os import environ\n\nHOME = environ.get('HOME')\n",
    ],
)
def test_the_same_names_are_reported_when_they_reach_outside(
    tmp_path: Path, handler: str
) -> None:
    _node(tmp_path, "node_a_compute", "compute", handler)
    assert _judge(tmp_path, write=True).ok
    assert any(item.found for item in _judge(tmp_path).lists)


def test_a_handler_bound_from_outside_its_node_is_judged(tmp_path: Path) -> None:
    shared = tmp_path / "src/omnimarket/handlers/handler_shared.py"
    shared.parent.mkdir(parents=True)
    shared.write_text(_OUTSIDE, encoding="utf-8")
    _node(
        tmp_path,
        "node_a_compute",
        "compute",
        handler_routing={
            "handlers": [{"handler": {"module": "omnimarket.handlers.handler_shared"}}]
        },
    )

    assert _judge(tmp_path, write=True).ok

    found = _of(_judge(tmp_path), EnumShapeRule.COMPUTE_REDUCER_OUTSIDE_WORK)
    assert found[0] > 0


def test_a_missing_list_fails(tmp_path: Path) -> None:
    _node(tmp_path, "node_a_compute", "compute")

    verdict = _judge(tmp_path)

    assert not verdict.ok
    assert len(verdict.errors) == len(EnumShapeRule)


def test_the_command_line_exits_one_on_a_new_break(tmp_path: Path) -> None:
    _node(tmp_path, "node_a_compute", "compute")
    base = _record(tmp_path)
    argv = ["check", "--root", str(tmp_path), "--base-list-dir", str(base)]
    assert main(argv) == 0

    _node(tmp_path, "node_a_compute", "compute", textwrap.dedent(_CLOCK))

    assert main(argv) == 1


_SUBSCRIBED = "onex.cmd.omnimarket.do-it.v1"
_PUBLISHED = "onex.evt.omnimarket.done.v1"
_BOTH_TOPICS: dict[str, object] = {
    "event_bus": {
        "subscribe_topics": [_SUBSCRIBED],
        "publish_topics": [_PUBLISHED],
    }
}


def _scenarios(*kinds: str, refused: tuple[str, ...] = ()) -> dict[str, object]:
    """A ``chain_scenarios`` block that parses, holding one case of each named kind."""
    case: dict[str, object] = {
        "input": {"topic": _SUBSCRIBED, "correlation_field": "correlation_id"},
        "oracle": {"basis": "STATED_BY_PERSON", "statement": "stated by a person"},
    }
    error: dict[str, object] = {
        "fault": {"kind": "BAD_PAYLOAD"},
        "failure": "refused",
        "ledger_failure_row": {"row_type": "FRICTION", "subject": "planted"},
        "reading": "NOT_WORKING",
    }
    return {
        "schema_version": 1,
        "success_topic": _PUBLISHED,
        "failures": [
            {"name": "refused", "topic": "onex.evt.omnimarket.refused.v1"},
        ],
        "cases": [
            {"case_name": f"case_{kind.lower()}", "kind": kind, **case}
            | (error if kind == "ERROR" else {})
            for kind in kinds
        ],
        "refusals": [
            {
                "applies_to": kind,
                "subject": "refused",
                "kind": "FAILURE_NOT_TYPED",
                "reason": "planted reason long enough to be a real refusal",
                "unblocked_by": "OMN-28341",
            }
            for kind in refused
        ],
    }


@pytest.mark.parametrize(
    ("kind", "contract"),
    [
        ("compute", _BOTH_TOPICS),
        ("effect", _BOTH_TOPICS),
        ("reducer", _BOTH_TOPICS),
        ("orchestrator", _BOTH_TOPICS),
        ("compute", {**_BOTH_TOPICS, "chain_scenarios": _scenarios("GOLDEN")}),
        ("compute", {**_BOTH_TOPICS, "chain_scenarios": _scenarios("ERROR")}),
        (
            "compute",
            {
                **_BOTH_TOPICS,
                "chain_scenarios": _scenarios(refused=("GOLDEN", "ERROR")),
            },
        ),
        ("compute", {**_BOTH_TOPICS, "chain_scenarios": {"cases": "none"}}),
        (
            "compute",
            {
                "event_bus": {"subscribe_topics": [_SUBSCRIBED]},
                "published_events": [{"topic": _PUBLISHED}],
            },
        ),
        (
            "compute",
            {
                "subscribe_topics": [{"topic": _SUBSCRIBED}],
                "publish_topics": [{"topic": _PUBLISHED}],
            },
        ),
        (
            "compute",
            {
                "event_bus": {"subscribe_topics": [_SUBSCRIBED]},
                "terminal_event": _PUBLISHED,
            },
        ),
        (
            "compute",
            {
                "event_bus": {"subscribe_topics": [_SUBSCRIBED]},
                "terminal_events": [_PUBLISHED],
            },
        ),
        (
            "compute",
            {
                "event_bus": {"subscribe_topics": [_SUBSCRIBED]},
                "runtime_dispatch": {"terminal_events": [_PUBLISHED]},
            },
        ),
    ],
    ids=[
        "none",
        "effect",
        "reducer",
        "orchestrator",
        "golden-only",
        "error-only",
        "refusals-only",
        "unreadable",
        "published-events",
        "top-level",
        "terminal-event",
        "terminal-events",
        "dispatch-terminal-events",
    ],
)
def test_scenario_debt_new_node_without_both_cases_is_refused(
    tmp_path: Path, kind: str, contract: dict[str, object]
) -> None:
    _node(tmp_path, "node_old_compute", "compute", **_BOTH_TOPICS)
    base = _record(tmp_path)
    assert _judge(tmp_path, base=base).ok
    _node(tmp_path, "node_planted", kind, **contract)

    verdict = _judge(tmp_path, base=base)

    assert not verdict.ok
    new = [entry for item in verdict.lists for entry in item.new]
    assert len(new) == 1
    assert "node_planted" in new[0]
    assert "scenario_debt" in new[0]


@pytest.mark.parametrize(
    "contract",
    [
        {**_BOTH_TOPICS, "chain_scenarios": _scenarios("GOLDEN", "ERROR")},
        {"event_bus": {"subscribe_topics": [_SUBSCRIBED]}},
        {"event_bus": {"publish_topics": [_PUBLISHED]}},
    ],
    ids=["both-cases", "subscribe-only", "publish-only"],
)
def test_scenario_debt_new_node_that_owes_nothing_is_accepted(
    tmp_path: Path, contract: dict[str, object]
) -> None:
    _node(tmp_path, "node_old_compute", "compute")
    base = _record(tmp_path)
    _node(tmp_path, "node_planted", "compute", **contract)

    assert _judge(tmp_path, base=base).ok


def test_scenario_debt_new_node_cannot_be_listed_by_its_author(
    tmp_path: Path,
) -> None:
    _node(tmp_path, "node_old_compute", "compute")
    base = _record(tmp_path)
    _node(tmp_path, "node_planted", "compute", **_BOTH_TOPICS)
    # The author deletes the lists and writes them again so the new node is listed.
    shutil.rmtree(tmp_path / load_policy().list_dir)
    assert _judge(tmp_path, write=True).ok
    argv = ["check", "--root", str(tmp_path), "--base-list-dir", str(base)]

    assert main(argv) == 1
    assert any(item.raised for item in _judge(tmp_path, base=base).lists)


def test_the_declared_terminal_event_is_granted_and_consumed() -> None:
    package = Path(__file__).parents[2] / "src/omnimarket/nodes"
    contract = yaml.safe_load(
        (package / "node_shape_ratchet_effect/contract.yaml").read_text("utf-8")
    )
    terminal = contract["terminal_event"]
    written = {
        grant["name"]
        for principal in contract["broker_acl_grants"]
        for grant in principal["grants"]
        if grant["operation"] == "WRITE"
    }

    assert terminal == "onex.evt.omnimarket.shape-ratchet-completed.v1"
    assert terminal in written
    assert terminal in contract["externally_consumed_topics"]
