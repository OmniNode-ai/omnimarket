# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC2 readback: ``onex dashboard`` serves the metering summary the current rule gives.

The metering summary is a stored fold, refreshed at the end of each delegate run, and a refresh re-folds every
recorded day only when the pricing manifest version changed; otherwise it folds the run's own day and the all row.
The free and local rule (operator rulings 2026-12-17) changes no manifest version, so a store folded before it kept
"Not measured" on the Overview, Usage and Delegation Evidence headline until the next run, and every earlier day kept
its unknown spend after it. The lab NUC store (209 local runs, read 2026-12-17) served 0 of 209 measured after the
upgrade while each run showed its saving.

Failure modes, each with a test below:
  S1  the dashboard starts on a store folded under the earlier rule and serves its stale all row;
  S2  an earlier day keeps its stale row after the start;
  S3  a start on a store it cannot write changes the store (the C12 rule kept).
"""

from __future__ import annotations

import asyncio
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from omnimarket.projection.sqlite_metering_summary import (
    refresh_metering_summary,
    resolve_metering_baseline_model,
)
from tests.unit.projection.test_sqlite_delegation_savings_view_omn20008 import (
    _TENANT,
    _call,
    _delegation,
    _store,
)

pytestmark = pytest.mark.unit

_METERING = "onex.snapshot.projection.metering-summary.v1"
_UNLISTED = "vendor/unlisted-model"


def _store_folded_before_the_rule(tmp_path: Path) -> Path:
    runs = (
        _delegation(
            "day-one",
            model_name=_UNLISTED,
            delegated_to=_UNLISTED,
            cost_usd=None,
            cost_tier_name="local",
            created_at="2026-12-15T10:00:00+00:00",
        ),
        _delegation(
            "day-two",
            model_name=_UNLISTED,
            delegated_to=_UNLISTED,
            cost_usd=0.0,
            cost_tier_name="local",
            created_at="2026-12-16T10:00:00+00:00",
        ),
    )
    path = _store(
        tmp_path, runs, tuple(_call(str(r["correlation_id"]), "measured") for r in runs)
    )
    refresh_metering_summary(
        path,
        _TENANT,
        resolve_metering_baseline_model().model,
        datetime(2026, 12, 16, 11, tzinfo=UTC),
    )
    with sqlite3.connect(path) as conn:
        # What the earlier rule folded: both runs unknown spend, nothing measured or saved.
        conn.execute(
            "UPDATE metering_summary SET runs_measured = 0, runs_unknown_spend = runs_total,"
            " spend_usd = NULL, savings_usd = NULL"
        )
    return path


def _served(
    monkeypatch: pytest.MonkeyPatch, db_path: Path, pages: Path
) -> list[dict[str, Any]]:
    from omnimarket.nodes.node_local_dashboard_serve_effect.handlers import (
        handler_local_dashboard_serve as dashboard,
    )
    from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
        ModelLocalDashboardServeRequest,
    )

    monkeypatch.setattr(dashboard, "default_evidence_db_path", lambda: db_path)
    request = ModelLocalDashboardServeRequest(
        host="127.0.0.1", port=8124, tenant_id=_TENANT
    )
    replies: list[Any] = []

    async def capture(app: Any, host: str, port: int) -> None:
        replies.append(
            TestClient(app, base_url=f"http://{host}:{port}").get(
                f"/projection/{_METERING}",
                headers={
                    "Authorization": f"Bearer {request.access_token.get_secret_value()}"
                },
            )
        )

    asyncio.run(
        dashboard.HandlerLocalDashboardServe(serve=capture, pages=pages).handle(request)
    )
    [reply] = replies
    assert reply.status_code == 200, reply.json()
    return list(reply.json()["rows"])


def test_s1_the_all_row_is_folded_with_the_current_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _store_folded_before_the_rule(tmp_path)
    rows = _served(monkeypatch, path, tmp_path)
    [all_row] = [r for r in rows if r["window_kind"] == "all"]
    assert int(all_row["runs_measured"]) == 2
    assert int(all_row["runs_unknown_spend"]) == 0
    assert all_row["savings_usd"] is not None
    assert float(all_row["savings_usd"]) > 0


def test_s2_an_earlier_day_is_folded_with_the_current_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _store_folded_before_the_rule(tmp_path)
    rows = _served(monkeypatch, path, tmp_path)
    [day_one] = [
        r
        for r in rows
        if r["window_kind"] == "day" and str(r["window_start"]).startswith("2026-12-15")
    ]
    assert int(day_one["runs_unknown_spend"]) == 0
    assert int(day_one["runs_measured"]) == 1


def test_s3_a_store_the_dashboard_cannot_write_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _store_folded_before_the_rule(tmp_path)
    path.chmod(stat.S_IRUSR)
    before = path.read_bytes()
    try:
        rows = _served(monkeypatch, path, tmp_path)
    finally:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert path.read_bytes() == before
    [all_row] = [r for r in rows if r["window_kind"] == "all"]
    assert int(all_row["runs_measured"]) == 0
