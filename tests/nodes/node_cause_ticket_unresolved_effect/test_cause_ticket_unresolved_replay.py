# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay of the two recorded cause-ticket-unresolved rows through the detector and the actor (OMN-22143).

The queue in a temporary directory is built as recorded: the 2026-10-30 row was appended and later resolved, and
the 2026-11-02 row, the same key, is open. With the lane_dispatch overlay naming the open standing ticket
OMN-22143 for merge-sweep-diagnose, both rows resolve in code and no row of the class stays open. The control,
an overlay with no standing ticket, leaves the case open and emits no new row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
    CLASS,
    HandlerCauseTicketUnresolved,
    classify_block,
    read_standing_tickets,
)
from omnimarket.nodes.node_cause_ticket_unresolved_effect.models import (
    ModelCauseTicketUnresolvedRequest,
)
from omnimarket.nodes.node_cause_ticket_unresolved_effect.node import (
    NodeCauseTicketUnresolvedEffect,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue,
    create_handler_exception_resolve,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionResolveRequest,
    ModelExceptionRow,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).parent / "fixtures" / "cause_ticket_unresolved_recorded_rows.json"
)
RECORDED: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]
NOW = "2026-11-02T16:00:00Z"
STANDING = {"merge-sweep-diagnose": "OMN-22143"}
STATES = {"OMN-22143": "Backlog"}


def _emit(state_dir: Path, row: dict[str, Any]) -> str:
    result = create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=state_dir / "exception-queue",
            row=ModelExceptionRow(
                cls=row["cls"],
                key=row["key"],
                source=row["source"],
                evidence=row["evidence"],
                tried=row["tried"],
                proposed_fix=row["proposed_fix"],
                decision=bool(row.get("decision")),
            ),
            now=row["at"],
        )
    )
    return result.id


def recorded_queue(state_dir: Path) -> None:
    """The queue as recorded: the first row appended and resolved, the second appended and open."""
    (state_dir / "exception-queue").mkdir(parents=True)
    first, second = RECORDED
    assert _emit(state_dir, first) == first["id"]
    create_handler_exception_resolve().handle(
        ModelExceptionResolveRequest(
            state_dir / "exception-queue",
            first["id"],
            "orchestrator",
            "resolved by hand",
            "2026-10-30T14:00:00Z",
        )
    )
    assert _emit(state_dir, second) == second["id"]


def open_rows(state_dir: Path) -> list[dict[str, Any]]:
    return (
        create_handler_exception_queue()
        .handle(
            ModelExceptionQueueRequest(state_dir / "exception-queue", "orchestrator")
        )
        .rows
    )


def settle(
    state_dir: Path,
    rows: list[dict[str, Any]],
    *,
    standing: dict[str, str] | None = None,
    states: dict[str, str] | None = None,
) -> Any:
    return HandlerCauseTicketUnresolved().handle(
        ModelCauseTicketUnresolvedRequest(
            state_dir=state_dir,
            rows=tuple(rows),
            standing_tickets=STANDING if standing is None else standing,
            ticket_states=STATES if states is None else states,
            now=NOW,
        )
    )


def test_detector_reads_both_recorded_rows_as_floor_only_diagnose() -> None:
    for row in RECORDED:
        case = classify_block(row)
        assert case is not None
        assert case.id == row["id"]
        assert case.lane_kind == "diagnose"
        assert case.overlay_key == "merge-sweep-diagnose"
        assert case.reasons == ("under floor: omnimarket",)
        assert case.reds == ()
        assert case.repo is None
        assert case.floor_only is True


def test_detector_ignores_other_blocks() -> None:
    other = dict(RECORDED[0], tried="retried the durable health read; it still fails")
    assert classify_block(other) is None
    assert (
        classify_block(dict(RECORDED[0], key="bus-binding lane=x state=degraded"))
        is None
    )
    red = dict(
        RECORDED[0],
        key='merge-sweep-fix:{"reasons": [], "reds": ["OmniNode-ai/omnimarket#1"], "repo": "omnimarket"}',
    )
    case = classify_block(red)
    assert case is not None
    assert case.floor_only is False
    assert case.overlay_key == "merge-sweep-fix"


def test_replay_resolves_both_recorded_rows_under_the_standing_ticket(
    tmp_path: Path,
) -> None:
    recorded_queue(tmp_path)
    assert [r["id"] for r in open_rows(tmp_path)] == [RECORDED[1]["id"]]

    result = settle(tmp_path, RECORDED)

    assert [r.resolved for r in result.resolutions] == [True, True]
    assert {r.ticket for r in result.resolutions} == {"OMN-22143"}
    assert all(r.emitted == "" for r in result.resolutions)
    assert [r for r in open_rows(tmp_path) if r["cls"] == CLASS] == []


def test_control_with_no_standing_ticket_stays_open(tmp_path: Path) -> None:
    recorded_queue(tmp_path)

    result = settle(tmp_path, RECORDED, standing={}, states={})

    assert [r.resolved for r in result.resolutions] == [False, False]
    assert all(r.emitted == f"repeat:{RECORDED[1]['id']}" for r in result.resolutions)
    assert "no standing_tickets['merge-sweep-diagnose']" in result.resolutions[0].how
    assert [r["id"] for r in open_rows(tmp_path)] == [RECORDED[1]["id"]]


@pytest.mark.parametrize(
    ("standing", "states", "why"),
    [
        ({"merge-sweep-diagnose": "OMN-17427"}, {"OMN-17427": "Backlog"}, "umbrella"),
        ({"merge-sweep-diagnose": "OMN-22143"}, {"OMN-22143": "Done"}, "Done"),
        ({"merge-sweep-diagnose": "OMN-22143"}, {}, "unread"),
        ({"merge-sweep-diagnose": "later"}, {}, "not a ticket id"),
    ],
)
def test_unusable_standing_ticket_is_emitted_not_resolved(
    tmp_path: Path, standing: dict[str, str], states: dict[str, str], why: str
) -> None:
    result = settle(tmp_path, [RECORDED[1]], standing=standing, states=states)

    (resolution,) = result.resolutions
    assert resolution.resolved is False
    assert why in resolution.how
    assert resolution.emitted.startswith("appended:")
    (row,) = open_rows(tmp_path)
    assert row["cls"] == CLASS
    assert row["key"] == RECORDED[1]["key"]
    assert row["tried"] == resolution.how


def test_decision_row_is_never_resolved(tmp_path: Path) -> None:
    result = settle(tmp_path, [dict(RECORDED[1], decision=True)])

    (resolution,) = result.resolutions
    assert resolution.resolved is False
    assert resolution.how == "decision row: left to the operator"
    assert resolution.emitted == ""
    assert not (tmp_path / "exception-queue").exists()


def test_overlay_standing_tickets_read_from_the_overlay_file(tmp_path: Path) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "name: lane_dispatch\nstanding_tickets:\n  merge-sweep-diagnose: OMN-22143\n",
        encoding="utf-8",
    )
    assert read_standing_tickets(overlay) == STANDING
    assert read_standing_tickets(tmp_path / "absent.yaml") == {}
    (tmp_path / "bare.yaml").write_text("name: lane_dispatch\n", encoding="utf-8")
    assert read_standing_tickets(tmp_path / "bare.yaml") == {}


def test_node_entrypoint_runs_the_handler(tmp_path: Path) -> None:
    recorded_queue(tmp_path)
    result = NodeCauseTicketUnresolvedEffect().handle(
        ModelCauseTicketUnresolvedRequest(
            state_dir=tmp_path,
            rows=(RECORDED[1],),
            standing_tickets=STANDING,
            ticket_states=STATES,
            now=NOW,
        )
    )
    assert [r.resolved for r in result.resolutions] == [True]
    assert open_rows(tmp_path) == []


def _lane_dispatch_overlay_doc(**extra: Any) -> dict[str, Any]:
    from tests.nodes.test_lane_dispatch_contract import effect_overlay

    return {**effect_overlay().model_dump(mode="json"), **extra}


def test_real_overlay_loader_accepts_the_standing_tickets_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting must be declared on the overlay model, or the loader refuses the document."""
    import yaml

    from omnimarket.nodes.node_lane_dispatch_effect.overlay import (
        load_dispatch_overlay,
    )

    overlay_dir = tmp_path / "roots" / "lane_dispatch"
    overlay_dir.mkdir(parents=True)
    (overlay_dir / "overlay.yaml").write_text(
        yaml.safe_dump(
            _lane_dispatch_overlay_doc(standing_tickets=STANDING),
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    assert load_dispatch_overlay().standing_tickets == STANDING


def test_standing_tickets_defaults_to_empty_through_the_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml

    from omnimarket.nodes.node_lane_dispatch_effect.overlay import (
        load_dispatch_overlay,
    )

    overlay_dir = tmp_path / "roots" / "lane_dispatch"
    overlay_dir.mkdir(parents=True)
    (overlay_dir / "overlay.yaml").write_text(
        yaml.safe_dump(_lane_dispatch_overlay_doc()), encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    assert load_dispatch_overlay().standing_tickets == {}


def test_actor_request_reads_the_standing_tickets_from_the_overlay_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request built with no map resolves the recorded row through the overlay standing key."""
    import yaml

    overlay_dir = tmp_path / "roots" / "lane_dispatch"
    overlay_dir.mkdir(parents=True)
    (overlay_dir / "overlay.yaml").write_text(
        yaml.safe_dump(_lane_dispatch_overlay_doc(standing_tickets=STANDING)),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    state_dir = tmp_path / "state"
    recorded_queue(state_dir)
    request = ModelCauseTicketUnresolvedRequest(
        state_dir=state_dir,
        rows=(RECORDED[1],),
        ticket_states=STATES,
        now=NOW,
    )
    result = NodeCauseTicketUnresolvedEffect().handle(request)
    assert [r.resolved for r in result.resolutions] == [True]
    assert [r.ticket for r in result.resolutions] == ["OMN-22143"]
    assert open_rows(state_dir) == []


def _pinned_overlay(tmp_path: Path) -> Path:
    import yaml

    path = tmp_path / "pinned" / "lane_dispatch.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        yaml.safe_dump(_lane_dispatch_overlay_doc(standing_tickets=STANDING)),
        encoding="utf-8",
    )
    return path


def test_cause_ticket_unresolved_mechanized_selector_pins_the_dispatch_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LANE_DISPATCH_OVERLAY_PATH selects the overlay file the dispatcher reads, with no root declared."""
    from omnimarket.nodes.node_lane_dispatch_effect.overlay import (
        load_dispatch_overlay,
    )

    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    monkeypatch.setenv("LANE_DISPATCH_OVERLAY_PATH", str(_pinned_overlay(tmp_path)))
    assert load_dispatch_overlay().standing_tickets == STANDING


def test_cause_ticket_unresolved_mechanized_actor_reads_the_pinned_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The actor reads the same pinned file, so the recorded row resolves under OMN-22143."""
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    monkeypatch.setenv("LANE_DISPATCH_OVERLAY_PATH", str(_pinned_overlay(tmp_path)))
    state_dir = tmp_path / "state"
    recorded_queue(state_dir)
    result = NodeCauseTicketUnresolvedEffect().handle(
        ModelCauseTicketUnresolvedRequest(
            state_dir=state_dir, rows=(RECORDED[1],), ticket_states=STATES, now=NOW
        )
    )
    assert [r.ticket for r in result.resolutions] == ["OMN-22143"]
    assert open_rows(state_dir) == []


def test_cause_ticket_unresolved_mechanized_control_unset_selector_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    monkeypatch.delenv("LANE_DISPATCH_OVERLAY_PATH", raising=False)
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
        overlay_standing_tickets,
    )

    assert overlay_standing_tickets() == {}


class _FakeStore:
    """A settings store answering the lane_dispatch overlay record, or none."""

    def __init__(self, document: dict[str, Any] | None, *, fail: bool = False) -> None:
        self._document = document
        self._fail = fail
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if self._fail:
            raise ConnectionError("down")
        if self._document is None:
            return None
        return {"overlay_id": overlay_id, "document": self._document}


def test_cause_ticket_unresolved_mechanized_store_is_read_before_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's standing_tickets wins over a pinned file that names another ticket."""
    from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
        overlay_standing_tickets,
    )

    path = tmp_path / "file.yaml"
    path.write_text(
        "standing_tickets:\n  merge-sweep-diagnose: OMN-11111\n", encoding="utf-8"
    )
    monkeypatch.setenv("LANE_DISPATCH_OVERLAY_PATH", str(path))
    store = _FakeStore({"standing_tickets": STANDING})
    assert overlay_standing_tickets(store=store) == STANDING
    assert store.asked == ["lane_dispatch"]


def test_cause_ticket_unresolved_mechanized_store_without_record_leaves_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
        overlay_standing_tickets,
    )

    path = tmp_path / "file.yaml"
    path.write_text(
        "standing_tickets:\n  merge-sweep-diagnose: OMN-22143\n", encoding="utf-8"
    )
    monkeypatch.setenv("LANE_DISPATCH_OVERLAY_PATH", str(path))
    assert overlay_standing_tickets(store=_FakeStore(None)) == STANDING


def test_cause_ticket_unresolved_mechanized_store_that_does_not_answer_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.node_overlay_reader import NodeOverlayError
    from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
        overlay_standing_tickets,
    )

    path = tmp_path / "file.yaml"
    path.write_text(
        "standing_tickets:\n  merge-sweep-diagnose: OMN-22143\n", encoding="utf-8"
    )
    monkeypatch.setenv("LANE_DISPATCH_OVERLAY_PATH", str(path))
    with pytest.raises(NodeOverlayError, match="did not answer"):
        overlay_standing_tickets(store=_FakeStore(None, fail=True))


def test_cause_ticket_unresolved_mechanized_floor_only_diagnose_resolves_from_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded floor-only diagnose row resolves under the standing ticket the store names, and nothing is emitted."""
    from omnimarket.nodes.node_cause_ticket_unresolved_effect import handler

    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    monkeypatch.delenv("LANE_DISPATCH_OVERLAY_PATH", raising=False)
    store = _FakeStore({"standing_tickets": STANDING})
    monkeypatch.setattr(handler, "resolve_declared_overlay_store", lambda _e: store)
    state_dir = tmp_path / "state"
    recorded_queue(state_dir)
    result = NodeCauseTicketUnresolvedEffect().handle(
        ModelCauseTicketUnresolvedRequest(
            state_dir=state_dir, rows=(RECORDED[1],), ticket_states=STATES, now=NOW
        )
    )
    assert [r.ticket for r in result.resolutions] == ["OMN-22143"]
    assert [r.emitted for r in result.resolutions] == [""]
    assert open_rows(state_dir) == []


def test_cause_ticket_unresolved_mechanized_dispatcher_reads_the_store_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_lane_dispatch_effect import overlay as dispatch_overlay

    doc = _lane_dispatch_overlay_doc(standing_tickets=STANDING)
    store = _FakeStore(doc)
    monkeypatch.setattr(
        dispatch_overlay, "resolve_declared_overlay_store", lambda _e: store
    )
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    monkeypatch.delenv("LANE_DISPATCH_OVERLAY_PATH", raising=False)
    assert dispatch_overlay.load_dispatch_overlay().standing_tickets == STANDING
