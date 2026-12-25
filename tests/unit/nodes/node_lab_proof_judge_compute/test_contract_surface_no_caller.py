# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118 AC5: a node whose command topic nothing names is refused unless its contract says who will."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_proof_judge_compute.runtime_lab_proof_judge import main

TOPIC = "onex.cmd.x.planted-requested.v1"
NODE = "node_planted_effect"
NODES = "src/omnimarket/nodes"


def _contract(**extra: Any) -> dict[str, Any]:
    return {
        "name": NODE,
        "runtime_profiles": ["effects"],
        "event_bus": {"subscribe_topics": [TOPIC], "publish_topics": []},
        **extra,
    }


def _write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _run(root: Path, monkeypatch: pytest.MonkeyPatch, contract: dict[str, Any]) -> int:
    monkeypatch.chdir(root)
    _write(root, f"{NODES}/{NODE}/contract.yaml", yaml.safe_dump(contract))
    return main(["contract-surface", f"{NODES}/{NODE}/contract.yaml"])


def test_a_command_topic_nothing_names_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run(tmp_path, monkeypatch, _contract()) == 1
    err = capsys.readouterr().err
    assert f"REFUSED {NODE}" in err
    assert TOPIC in err


@pytest.mark.parametrize(
    ("relative", "text"),
    [
        (
            f"{NODES}/node_sender/contract.yaml",
            yaml.safe_dump({"event_bus": {"publish_topics": [TOPIC]}}),
        ),
        ("src/omnimarket/cli/send.py", f'TOPIC = "{TOPIC}"\n'),
        ("scripts/units/planted.service", f"ExecStart=publish {TOPIC}\n"),
        (
            "planted_workflow.yaml",
            yaml.safe_dump({"steps": [{"command_topic": TOPIC}]}),
        ),
    ],
    ids=["publisher-contract", "publisher-code", "unit", "workflow-step"],
)
def test_a_caller_outside_the_node_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, text: str
) -> None:
    _write(tmp_path, relative, text)
    assert _run(tmp_path, monkeypatch, _contract()) == 0


@pytest.mark.parametrize(
    ("relative", "text"),
    [
        (f"{NODES}/{NODE}/__main__.py", f'TOPIC = "{TOPIC}"\n'),
        (f"{NODES}/node_sender/tests/test_send.py", f'TOPIC = "{TOPIC}"\n'),
        ("tests/test_send.py", f'TOPIC = "{TOPIC}"\n'),
        ("docs/send.md", TOPIC),
        ("src/omnimarket/cli/send.py", f'TOPIC = "{TOPIC}-extra"\n'),
        (
            f"{NODES}/node_other/contract.yaml",
            yaml.safe_dump(
                {
                    "event_bus": {"subscribe_topics": [TOPIC]},
                    "broker_acl_grants": [{"grants": [{"name": TOPIC}]}],
                }
            ),
        ),
    ],
    ids=["own-code", "node-test", "test", "doc", "longer-name", "grant-and-consumer"],
)
def test_a_mention_that_sends_nothing_is_not_a_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, text: str
) -> None:
    _write(tmp_path, relative, text)
    assert _run(tmp_path, monkeypatch, _contract()) == 1


def test_caller_owed_with_a_ticket_criterion_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owed = {"ticket": "OMN-1", "criterion": "AC2"}
    assert _run(tmp_path, monkeypatch, _contract(caller_owed=owed)) == 0


@pytest.mark.parametrize(
    "owed",
    [None, {}, {"ticket": "OMN-1"}, {"ticket": "later", "criterion": "AC2"}],
)
def test_caller_owed_without_a_ticket_criterion_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owed: object
) -> None:
    assert _run(tmp_path, monkeypatch, _contract(caller_owed=owed)) == 1


def test_an_event_subscriber_is_not_judged_for_a_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = _contract()
    contract["event_bus"]["subscribe_topics"] = ["onex.evt.x.happened.v1"]
    assert _run(tmp_path, monkeypatch, contract) == 0


def test_only_touched_nodes_are_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, f"{NODES}/{NODE}/contract.yaml", yaml.safe_dump(_contract()))
    assert main(["contract-surface", "docs/readme.md"]) == 0
