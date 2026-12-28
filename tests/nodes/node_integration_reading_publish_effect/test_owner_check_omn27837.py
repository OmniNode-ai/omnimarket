# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The integration batch door refuses an owner that is neither a role nor a lane with an open CLAIM (OMN-27837).

The check reads only the new batch. Open claims are injected, so no test reads a ledger.
"""

from __future__ import annotations

import io
import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.floor_projection import InMemorySnapshotSource
from omnimarket.models.floor_projection import ModelFloorProjectionPublishOverlay
from omnimarket.models.integration_reading import (
    ModelIntegrationProjection,
    ModelIntegrationReadingBatch,
)
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    InMemoryEnvelopePublisher,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from omnimarket.nodes.node_integration_reading_publish_effect.handlers.owner_check import (
    CLOSED_ROLES,
    owner_refusals,
)
from tests.nodes.node_integration_projection_compute.test_integration_projection import (
    BATCH,
)

pytestmark = pytest.mark.unit

NODE = "node_integration_reading_publish_effect"
EXAMPLE = (
    resources.files(f"omnimarket.nodes.{NODE}")
    .joinpath("overlay.example.yaml")
    .read_text()
)
# An ended lane, built as a plain string.
ENDED_LANE = "-".join(["dev", "stall4", "6803"])
NOT_RUNNING = [r for r in BATCH["readings"] if r["state"] == "not_running"]


def _batch(owner: str, *, state: str = "not_running") -> ModelIntegrationReadingBatch:
    base = {r["state"]: r for r in BATCH["readings"]}
    source = base.get(state) or NOT_RUNNING[0]
    reading = {**source, "state": state, "owner": owner}
    return ModelIntegrationReadingBatch.model_validate({**BATCH, "readings": [reading]})


def test_owner_not_live_refused() -> None:
    for owner in (ENDED_LANE, "applies", "must"):
        lines = owner_refusals(_batch(owner), frozenset())
        key = f"{NOT_RUNNING[0]['repository']}#{NOT_RUNNING[0]['number']}"
        assert lines == (
            f"OWNER-NOT-LIVE: {key} names {owner}; "
            "fix: name a role or a lane with an open CLAIM",
        )


def test_owner_role_and_live_lane_pass() -> None:
    assert {
        "operator",
        "cloud",
        "orchestrator-31d9-swarm",
        "landing-controller",
        "none",
    } == CLOSED_ROLES
    for role in sorted(CLOSED_ROLES):
        assert owner_refusals(_batch(role), frozenset()) == ()
    assert owner_refusals(_batch("live-lane-0001"), frozenset({"live-lane-0001"})) == ()
    # A settled reading is never judged: the rule reads unintegrated states only.
    assert owner_refusals(_batch("applies", state="running"), frozenset()) == ()
    # The control: the same lane with no open CLAIM is refused.
    assert owner_refusals(_batch("live-lane-0001"), frozenset())


def _run_main(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stdin: str,
    lanes: frozenset[str],
    *,
    incremental: bool,
    memory: InMemoryEnvelopePublisher,
) -> tuple[int, list[dict[str, Any]]]:
    monkeypatch.setattr(runtime, "build_publisher", lambda *_args: memory)
    monkeypatch.setattr(runtime, "load_open_claim_lanes", lambda *_a: lanes)
    path = tmp_path / "overlay.yaml"
    path.write_text(EXAMPLE, encoding="utf-8")
    monkeypatch.setenv("ONEX_FLOOR_INTEGRATION_OVERLAY", str(path))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "no-roots"))
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    argv = ["--home", str(tmp_path / "home")]
    if incremental:
        argv.append("--incremental")
    code = runtime.main(argv)
    journal = tmp_path / "home" / _journal_relpath()
    events = (
        [json.loads(line) for line in journal.read_text().splitlines()]
        if journal.exists()
        else []
    )
    return code, events


def _journal_relpath() -> str:
    return str(runtime._contract()["runtime"]["journal_relpath"])


def test_retained_dead_owner_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The retained snapshot rows name an ended lane; only the new batch is checked.
    retained = ModelIntegrationReadingBatch.model_validate(
        {
            **BATCH,
            "readings": [
                {**NOT_RUNNING[0], "owner": ENDED_LANE, "number": 90001},
            ],
        }
    )
    previous = ModelIntegrationProjection.model_validate(
        runtime.HandlerIntegrationProjection().handle(retained).model_dump(mode="json")
    )

    async def fake_retain(
        batch: ModelIntegrationReadingBatch, *_a: Any, **_k: Any
    ) -> ModelIntegrationReadingBatch:
        return ModelIntegrationReadingBatch(
            as_of=max(previous.as_of, batch.as_of),
            origin=batch.origin,
            readings=(*previous.rows.values(), *batch.readings),
        )

    monkeypatch.setattr(runtime, "retain_previous_readings", fake_retain)
    monkeypatch.setattr(
        runtime, "build_source", lambda *_a, **_k: InMemorySnapshotSource({})
    )
    monkeypatch.setattr(
        runtime,
        "load_structured_overlay",
        _overlay_loader(runtime.load_structured_overlay),
    )
    good = _batch("operator").model_dump_json()
    memory = InMemoryEnvelopePublisher()
    code, events = _run_main(
        monkeypatch, tmp_path, good, frozenset(), incremental=True, memory=memory
    )
    assert code == 0
    assert [e["phase"] for e in events] == ["start", "success"]
    rows = memory.published[0].payload["rows"]
    assert f"{NOT_RUNNING[0]['repository']}#90001" in rows
    assert rows[f"{NOT_RUNNING[0]['repository']}#90001"]["owner"] == ENDED_LANE

    # A bad new reading exits 65, publishes nothing and writes the error chain.
    bad_memory = InMemoryEnvelopePublisher()
    bad = _batch(ENDED_LANE).model_dump_json()
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    code, events = _run_main(
        monkeypatch, bad_dir, bad, frozenset(), incremental=True, memory=bad_memory
    )
    assert code == 65
    assert bad_memory.published == []
    assert [e["phase"] for e in events] == ["start", "failure"]
    assert events[-1]["failure_code"] == "integration_batch_invalid"
    assert "OWNER-NOT-LIVE" in events[-1]["failure_detail"]


def _overlay_loader(real: Any) -> Any:
    def load(overlay_id: str, model: Any, env: Any, **kwargs: Any) -> Any:
        if model is ModelFloorProjectionPublishOverlay:
            return real(overlay_id, model, env, **kwargs)
        # The incremental read overlay: same in-memory bus as the publish overlay.
        return model.model_validate(
            {
                "bus": "inmemory",
                "read_window_s": 0.1,
                "projections": {"integration": {"topic": "t", "max_age_s": 7800}},
            }
        )

    return load


def test_owner_not_live_blank_owner_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A blank owner is neither a role nor a lane: "none" is how a reading says nobody.
    key = f"{NOT_RUNNING[0]['repository']}#{NOT_RUNNING[0]['number']}"
    for owner in ("", "   "):
        assert owner_refusals(_batch(owner), frozenset()) == (
            f"OWNER-NOT-LIVE: {key} names no owner; "
            "fix: name a role or a lane with an open CLAIM",
        )
    # A settled reading carries no owner and is never judged.
    assert owner_refusals(_batch("", state="running"), frozenset()) == ()

    memory = InMemoryEnvelopePublisher()
    code, events = _run_main(
        monkeypatch,
        tmp_path,
        _batch("").model_dump_json(),
        frozenset(),
        incremental=False,
        memory=memory,
    )
    assert code == 65
    assert memory.published == []
    assert events[-1]["failure_code"] == "integration_batch_invalid"
    assert "OWNER-NOT-LIVE" in events[-1]["failure_detail"]
