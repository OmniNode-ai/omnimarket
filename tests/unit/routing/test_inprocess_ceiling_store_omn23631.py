# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The in-process delegate path reads the input ceilings from the settings store record (OMN-23631).

The deployed lane reads the code budget record from the settings store, the in-process ``onex delegate`` path read the
overlay file, and the two drifted: a class the record held and the file lacked was refused. A lane process whose declared
roots name the store loader's overlay now reads the record, and a store that does not answer is a typed refusal that names
the store. The store read is faked; no broker is opened.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import NodeOverlayStoreUnansweredError
from omnimarket.handlers.overlay_store.store_bus_snapshot import (
    BusSnapshotOverlayStore,
)
from omnimarket.handlers.routing.measured_correct_ceiling import (
    InputLimitNotDeclaredError,
    grounded_input_budget,
    local_input_window,
    measured_correct_ceiling,
    required_input_ceiling,
)
from omnimarket.models.delegation import wire

pytestmark = pytest.mark.unit

_BUDGET = "node_delegation_code_budget_compute"
_LOADER = "node_overlay_store_load_effect"
_SETTABLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
_FIXTURE = next(
    (Path(__file__).resolve().parents[2] / "nodes" / _BUDGET / "fixtures").rglob(
        "overlay.yaml"
    )
)


def _document(**local_coder: int) -> dict[str, object]:
    data = yaml.safe_load(_FIXTURE.read_text(encoding="utf-8"))
    data["input_ceilings"]["local-coder"] = dict(local_coder)
    return dict(data)


def _write(root: Path, node: str, document: Mapping[str, object]) -> None:
    target = root / node / "overlay.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(dict(document)), encoding="utf-8")


def _lane(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    loader: bool = True,
    in_process: bool = True,
) -> None:
    """A process whose declared roots hold a file that names code_generation only."""
    _write(root, _BUDGET, _document(code_generation=8169))
    if loader:
        _write(root, _LOADER, {"bus": "inmemory", "loaded_by": "test"})
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setattr(wire, "_lane_overlay_files", in_process)


def _store_holds(
    monkeypatch: pytest.MonkeyPatch, answer: Mapping[str, object] | Exception
) -> None:
    async def read_current(
        self: BusSnapshotOverlayStore, overlay_id: str
    ) -> Mapping[str, object] | None:
        if isinstance(answer, Exception):
            raise answer
        return {"overlay_id": overlay_id, "document": answer}

    monkeypatch.setattr(BusSnapshotOverlayStore, "read_current", read_current)


def test_in_process_reads_the_class_the_record_holds_and_the_file_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lane(monkeypatch, tmp_path)
    _store_holds(monkeypatch, _document(code_generation=269312, summarization=269312))

    assert required_input_ceiling("local-coder", "summarization", files=False) == 269312
    assert (
        measured_correct_ceiling("local-coder", "code_generation", files=False)
        == 269312
    )
    assert local_input_window("local-coder", files=True) == 269312


def test_unreadable_store_is_a_typed_refusal_naming_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lane(monkeypatch, tmp_path)
    _store_holds(monkeypatch, ConnectionError("broker down"))

    with pytest.raises(NodeOverlayStoreUnansweredError) as raised:
        required_input_ceiling("local-coder", "code_generation", files=False)

    assert "onex.snapshot.projection.overlay-store.v1" in str(raised.value)
    assert _BUDGET in str(raised.value)


class _NoPackagedBudget:
    max_grounded_input_tokens = None


def test_summarization_delegation_reads_the_local_coder_limit_from_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lane(monkeypatch, tmp_path)
    _store_holds(monkeypatch, _document(summarization=4000))

    assert (
        grounded_input_budget("local-coder", "summarization", _NoPackagedBudget())
        == 4000
    )


def test_unset_summarization_limit_is_a_refusal_naming_the_settings_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lane(monkeypatch, tmp_path)
    _store_holds(monkeypatch, _document(code_generation=4000))
    setting = next(
        row
        for row in yaml.safe_load(_SETTABLE.read_text(encoding="utf-8"))[
            "settable_settings"
        ]
        if row["overlay_id"] == _BUDGET
    )

    with pytest.raises(InputLimitNotDeclaredError) as raised:
        grounded_input_budget("local-coder", "summarization", _NoPackagedBudget())

    refusal = str(raised.value)
    assert "delegation.code_budget.input_ceilings.local-coder.summarization" in refusal
    assert f"onex settings set {_BUDGET} {setting['key']}" in refusal
    assert "packaged value" not in refusal


@pytest.mark.parametrize(
    ("loader", "in_process"),
    [(False, True), (True, False)],
    ids=["no-loader-overlay", "not-the-in-process-path"],
)
def test_the_store_is_not_opened_off_the_lane_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loader: bool,
    in_process: bool,
) -> None:
    _lane(monkeypatch, tmp_path, loader=loader, in_process=in_process)
    _store_holds(monkeypatch, AssertionError("the store was opened"))

    assert (
        measured_correct_ceiling("local-coder", "code_generation", files=False) == 8169
    )
