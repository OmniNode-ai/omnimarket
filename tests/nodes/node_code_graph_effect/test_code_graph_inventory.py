# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The inventory of node contracts and host units, and what last ran each (OMN-24916)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_code_graph_effect.handlers.handler_code_graph_inventory import (
    HandlerCodeGraphInventory,
)
from tests.nodes.node_code_graph_effect.code_graph_support import make_clone

pytestmark = pytest.mark.unit

NOW = "2026-03-10T12:00:00Z"
RECENT = "2026-03-09T08:00:00Z"
OLD = "2026-02-01T08:00:00Z"

FILES = {
    "src/app/nodes/node_dispatched/contract.yaml": (
        "name: node_dispatched\nevent_bus:\n  subscribe_topics:\n    - onex.cmd.app.do-it.v1\n"
    ),
    "src/app/nodes/node_logged/contract.yaml": "name: node_logged\nlayer: platform\n",
    "src/app/nodes/node_idle/contract.yaml": "name: node_idle\n",
    "src/app/nodes/node_timed/contract.yaml": (
        "name: node_timed\nschedule:\n  unit_name: onex-timed\n"
    ),
    "src/app/nodes/node_idle/handlers/contract.yaml": "name: nested\n",
    "deploy/onex-sweep.timer": "[Timer]\nOnCalendar=daily\n",
    "tests/fixtures/nodes/node_fixture/contract.yaml": "name: node_fixture\n",
    "tests/fixtures/onex-fake.timer": "[Timer]\n",
}


def _registry(tmp_path: Path) -> Path:
    root = tmp_path / "registry"
    root.mkdir()
    make_clone(root, "example_app", FILES)
    return root


def _run(
    root: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, str]:
    code = HandlerCodeGraphInventory().cli(
        [
            "--window-days",
            "7",
            "--max-file-bytes",
            "100000",
            "--repos-root",
            str(root),
            "--ref",
            "origin/main",
            "--now",
            NOW,
            *extra,
        ]
    )
    return code, capsys.readouterr().out


def _evidence(tmp_path: Path) -> list[str]:
    texts = {
        "dispatch-log": (
            f"{RECENT} dispatch onex.cmd.app.do-it.v1 offset=4\n"
            f"{RECENT} wiring node_idle subscribed\n"
            f"{RECENT} registered dispatcher for node_idle\n"
        ),
        "loaded-units": "onex-timed.timer loaded active waiting\nonex-sweep.service loaded\n",
        "job-records": f'{{"node": "node_logged", "finished_at": "{OLD}"}}\n',
        "ledger": (
            f"{RECENT} | STATUS | lane=x | actor=script:node_logged | ran\n"
            f"{RECENT} | STATUS | lane=y | node_idle is run by nothing\n"
        ),
    }
    arguments: list[str] = []
    for option, text in texts.items():
        path = tmp_path / option
        path.write_text(text, encoding="utf-8")
        arguments += [f"--{option}", str(path)]
    return arguments


def _row(output: str, name: str) -> str:
    """The one row of ``name``; a nested contract of the same node is left out."""
    (line,) = [
        line
        for line in output.splitlines()
        if line.startswith("ROW ")
        and f" name={name} " in line
        and "/handlers/" not in line
    ]
    return line


def test_lists_every_node_contract_and_declared_unit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _registry(tmp_path)
    counted = _run(root, capsys, "--count", "nodes")
    assert counted == (0, "5\n")
    code, out = _run(root, capsys)
    assert code == 0
    assert "layer=platform" in _row(out, "node_logged")
    assert "layer=- " in _row(out, "node_idle")
    assert "repo=example_app " in _row(out, "node_idle")
    assert "should_run=dispatch:onex.cmd.app.do-it.v1" in _row(out, "node_dispatched")
    assert "should_run=unit:onex-timed" in _row(out, "node_timed")
    assert "kind=unit " in _row(out, "onex-sweep.timer")
    assert "onex-fake.timer" not in out
    assert "node_fixture" not in out


def test_each_row_names_its_last_evidence_with_a_time_or_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _registry(tmp_path)
    code, out = _run(root, capsys, *_evidence(tmp_path))
    assert code == 0
    assert _row(out, "node_dispatched").endswith(f"last_evidence=dispatch@{RECENT}")
    assert _row(out, "node_logged").endswith(f"last_evidence=ledger@{RECENT}")
    assert _row(out, "node_timed").endswith(f"last_evidence=loaded-unit@{NOW}")
    assert _row(out, "onex-sweep.timer").endswith("last_evidence=none")
    # A wiring line and a ledger row that only mention the node are not a run of it.
    assert _row(out, "node_idle").endswith("last_evidence=none")
    counted = _run(root, capsys, *_evidence(tmp_path), "--count", "none")
    assert counted == (0, "3\n")


def test_an_unread_source_never_reads_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _registry(tmp_path)
    code, out = _run(root, capsys, "--row", "node_idle")
    assert code == 0
    assert all(
        line.endswith("last_evidence=unread:dispatch,loaded-unit,job-record,ledger")
        for line in out.splitlines()
    )
    code, _ = _run(root, capsys, "--count", "none")
    assert code == 1


def test_a_missing_row_or_an_empty_registry_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _run(_registry(tmp_path), capsys, "--row", "node_absent")
    assert code == 1
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _ = _run(empty, capsys)
    assert code == 3
