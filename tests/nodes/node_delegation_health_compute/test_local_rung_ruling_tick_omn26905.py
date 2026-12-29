# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905: each local route is judged against the model it declares, and a host tick writes a ledger row.

One planted fault per row kind of the routing overlay: a rung with no placement, a spread peer and the lead. A route
that declares no model is named, and a rung whose model list was not read is never read as correct.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.nodes.node_delegation_health_compute import (
    runtime_local_rung_ruling_tick as tick,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthFindingKind,
    EnumDelegationHealthVerdict,
    ModelRung,
)
from omnimarket.nodes.node_delegation_health_compute.runtime_local_rung_ruling_tick import (
    ACTOR,
    EXIT_OK,
    EXIT_UNREADABLE,
    EXIT_WRONG_MODEL,
    judge,
    ledger_row,
    local_rungs,
    run_tick,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 10, 30, 0, tzinfo=UTC)
OTHER = "model-other"
KIND = EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL
#: backend_id, port, declared model, placement mode: the three row kinds.
ROWS = (
    ("local-plain", 8001, "model-a", None),
    ("local-spread", 8002, "model-a-variant", "spread"),
    ("local-lead", 8003, "model-b", "lead"),
)
ALL_GOOD = {port: declared for _, port, declared, _ in ROWS}


def _overlay(*, tier: str = "local") -> ModelDelegationRoutingOverlay:
    backends: list[dict[str, Any]] = []
    for backend_id, port, declared, mode in ROWS:
        row: dict[str, Any] = {
            "backend_id": backend_id,
            "provider": "local",
            "tier": tier,
            "endpoint_url": f"http://127.0.0.1:{port}/v1/chat/completions",
            "model_name": declared,
        }
        if mode:
            row["placement"] = {
                "tier": tier,
                "mode": mode,
                "fallback_for": ["local-plain"],
                "max_context_tokens": 32768,
                "weight": 1.0,
            }
        backends.append(row)
    return ModelDelegationRoutingOverlay.model_validate(
        {
            "schema_version": "delegation_routing_overlay.v1",
            "local_endpoints": {"backends": backends},
        }
    )


def _serving(served: dict[int, str | None]) -> Callable[[str], object | None]:
    def read(url: str) -> object | None:
        assert url.endswith("/v1/models")
        model = served[int(url.split(":")[2].split("/")[0])]
        return None if model is None else {"data": [{"id": model}]}

    return read


def _tick(
    served: dict[int, str | None], state_dir: Path
) -> tuple[int, list[str], dict[str, Any]]:
    rows: list[str] = []
    code = run_tick(
        overlay=_overlay(),
        read_models=_serving(served),
        now=NOW,
        state_dir=state_dir,
        append=rows.append,
    )
    return code, rows, json.loads((state_dir / "last-run.json").read_text())


def test_every_row_serving_its_own_declared_model_is_admitted(tmp_path: Path) -> None:
    code, rows, evidence = _tick(dict(ALL_GOOD), tmp_path)
    assert code == EXIT_OK
    assert rows == []
    assert evidence["verdict"] == "OK"


@pytest.mark.parametrize(("backend_id", "port", "declared", "mode"), ROWS)
def test_a_row_of_each_kind_serving_another_model_is_refused(
    backend_id: str, port: int, declared: str, mode: str | None, tmp_path: Path
) -> None:
    code, rows, evidence = _tick({**ALL_GOOD, port: OTHER}, tmp_path)
    assert code == EXIT_WRONG_MODEL
    assert evidence["verdict"] == "DEGRADED"
    assert len(rows) == 1
    cells = [c.strip() for c in rows[0].split(" | ")]
    assert cells[:2] == ["2026-12-15T10:30:00Z", "STATUS"]
    assert f"actor={ACTOR}" in cells
    assert f"alarm={KIND.value}" in cells
    assert backend_id in cells[-1]
    assert declared in cells[-1]
    assert OTHER in cells[-1]
    assert [b for b, *_ in ROWS if f"rung {b} " in cells[-1]] == [backend_id]


def test_a_row_that_declares_no_model_is_named_not_passed() -> None:
    rung = ModelRung(
        tier="local",
        backend_id="local-blank",
        provider="local",
        served_models=(OTHER,),
    )
    verdict = judge((rung,), NOW)
    assert verdict.verdict is EnumDelegationHealthVerdict.DEGRADED
    assert [f.kind for f in verdict.findings] == [KIND]
    assert "local-blank declares no model" in verdict.findings[0].reason
    assert ledger_row(verdict, NOW, lane="x") is not None


def test_a_row_whose_model_list_was_not_read_is_unreadable_never_ok(
    tmp_path: Path,
) -> None:
    code, rows, evidence = _tick({**ALL_GOOD, 8002: None}, tmp_path)
    assert code == EXIT_UNREADABLE
    assert rows == []
    assert evidence["verdict"] == "UNREADABLE"
    assert "local-spread" in evidence["reason"]


def test_a_wrong_model_outranks_an_unread_row(tmp_path: Path) -> None:
    code, rows, _ = _tick({**ALL_GOOD, 8002: None, 8003: OTHER}, tmp_path)
    assert code == EXIT_WRONG_MODEL
    assert len(rows) == 1


def test_a_server_listing_several_models_serves_the_declared_one() -> None:
    body = {"data": [{"id": OTHER}, {"id": "model-a"}]}
    rungs = local_rungs(_overlay(), lambda _: body)
    assert rungs[0].served_models == (OTHER, "model-a")
    assert not any("local-plain" in f.reason for f in judge(rungs, NOW).findings)


def test_an_overlay_with_no_local_rung_is_unreadable_never_ok(tmp_path: Path) -> None:
    rows: list[str] = []
    code = run_tick(
        overlay=ModelDelegationRoutingOverlay.model_validate(
            {"schema_version": "delegation_routing_overlay.v1"}
        ),
        read_models=_serving(ALL_GOOD),
        now=NOW,
        state_dir=tmp_path,
        append=rows.append,
    )
    assert code == EXIT_UNREADABLE
    assert rows == []


def test_the_units_entry_reads_each_endpoints_model_list_and_appends_the_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The unit's entry reads each endpoint's model list and appends the row."""
    rows: list[str] = []
    seen: list[float] = []
    serving = _serving({**ALL_GOOD, 8003: OTHER})

    def read(url: str, timeout_s: float) -> object | None:
        seen.append(timeout_s)
        return serving(url)

    monkeypatch.setattr(tick, "load_delegation_routing_overlay", _overlay)
    monkeypatch.setattr(tick, "read_responder_json", read)
    monkeypatch.setattr(tick, "bus_appender", lambda: rows.append)
    code = tick.main(["--state-dir", str(tmp_path)])
    assert code == EXIT_WRONG_MODEL
    assert len(rows) == 1
    assert "local-lead" in rows[0]
    assert OTHER in rows[0]
    timeout = tick.load_rules().served_model_read_timeout_seconds
    assert set(seen) == {timeout}
