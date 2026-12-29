# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28328 AC5: a met reading carries a control that failed, and the reader's start is its own run's CLAIM."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.models.criterion_reading import (
    ModelCriterionReading,
    ModelCriterionReadingPublishResult,
    ModelCriterionReadingRequest,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.handlers.handler_criterion_reading_publish import (
    HandlerCriterionReadingPublish,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.runtime_criterion_reading_publish import (
    record,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    read_criterion_readings,
)

pytestmark = pytest.mark.unit

LANE = "q-second-worker"
RUN = "run-1"
CONTROL = {
    "control_command": "onex run-node node_x --input broken",
    "control_line": "node_x answered refused",
}
NEW_FIELDS = ("control_command", "control_line", "refusal")


def claim(run: str | None, at: str = "10:00:00") -> str:
    cell = "" if run is None else f" | run={run}"
    return f"2026-12-26T{at}Z | CLAIM | lane={LANE} | ticket=OMN-1{cell} | x"


class Bus:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, bytes]] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.sent.append((topic, key, value))

    def reading(self) -> dict[str, Any]:
        return dict(json.loads(self.sent[-1][2])["reading"])


class Ledger:
    def __init__(self, *rows: str) -> None:
        self._rows = rows

    def rows(self, **_: Any) -> tuple[str, ...]:
        return self._rows

    def open_claims(self, **_: Any) -> tuple[str, ...]:
        return ()


class Store:
    """The settings store: a document, no record, or a store that does not answer."""

    def __init__(
        self, document: dict[str, Any] | None = None, broken: bool = False
    ) -> None:
        self._document = document
        self._broken = broken

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self._broken:
            raise ConnectionError("no answer")
        return None if self._document is None else {"document": self._document}


ON = {"send_control_fields": True}


def request(**over: Any) -> ModelCriterionReadingRequest:
    body: dict[str, Any] = {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": "a" * 64,
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "running_path": "node_x",
        "running_line": "node_x answered ok",
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T12:00:00Z",
        "reader_lane": LANE,
        "reader_run": RUN,
    }
    return ModelCriterionReadingRequest.model_validate({**body, **over})


async def send(
    bus: Bus,
    req: ModelCriterionReadingRequest,
    *rows: str,
    **kwargs: Any,
) -> ModelCriterionReadingPublishResult:
    ledger = Ledger(*(rows or (claim(RUN),)))
    return await record(req, ledger, bus, HandlerCriterionReadingPublish(), **kwargs)


async def test_the_start_is_the_claim_of_the_run_the_reading_names() -> None:
    bus = Bus()
    result = await send(
        bus,
        request(),
        claim("run-0", "01:00:00"),
        claim(RUN, "11:00:00"),
        f"2026-12-26T09:00:00Z | MSG | from={LANE} | to=x | y",
    )
    assert result.published
    assert bus.reading()["reader_started_at"].startswith("2026-12-26T11:00:00")


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ((claim("run-0"),), "claim_of_another_run"),
        ((claim(None),), "claim_without_run"),
        ((claim(f"{RUN}0"),), "claim_of_another_run"),
        ((), "claim_of_another_run"),
    ],
    ids=["other-run", "no-run", "longer-run-name", "other-lane-has-the-run"],
)
async def test_a_claim_that_is_not_of_the_named_run_is_refused_by_name(
    rows: tuple[str, ...], reason: str
) -> None:
    other_lane = f"2026-12-26T10:00:00Z | CLAIM | lane=someone | run={RUN} | x"
    bus = Bus()
    result = await send(bus, request(), *(rows or (claim("run-0"), other_lane)))
    assert not result.published
    assert result.reason.startswith(reason)
    assert bus.sent == []


@pytest.mark.parametrize("kind", ["STATUS", "TERMINAL", "CORRECTION"])
async def test_a_row_of_another_kind_never_dates_the_start(kind: str) -> None:
    other = f"2026-12-26T01:00:00Z | {kind} | lane={LANE} | run={RUN} | x"
    bus = Bus()
    await send(bus, request(), other, claim(RUN, "11:00:00"))
    assert bus.reading()["reader_started_at"].startswith("2026-12-26T11:00:00")


async def test_rows_that_are_no_claim_are_refused_by_name() -> None:
    other = f"2026-12-26T01:00:00Z | STATUS | lane={LANE} | run={RUN} | x"
    bus = Bus()
    result = await send(bus, request(), other)
    assert not result.published
    assert result.reason.startswith("reader_not_in_work_record")
    assert bus.sent == []


@pytest.mark.parametrize("order", [1, -1], ids=["oldest-first", "newest-first"])
async def test_the_first_of_two_claims_of_one_run_dates_the_start(order: int) -> None:
    rows = (claim(RUN, "09:00:00"), claim(RUN, "11:00:00"))[::order]
    bus = Bus()
    await send(bus, request(), *rows)
    assert bus.reading()["reader_started_at"].startswith("2026-12-26T09:00:00")


async def test_a_met_reading_with_a_failed_control_stays_met() -> None:
    req = request(**CONTROL)
    bus = Bus()
    result = await send(bus, req, store=Store(ON))
    reading = bus.reading()
    assert result.control_fields == "sent"
    assert reading["verdict"] == "met"
    assert reading["control_line"] == CONTROL["control_line"]
    assert reading["refusal"] is None


@pytest.mark.parametrize(
    "control",
    [
        {},
        {"control_command": "", "control_line": "  "},
        {"control_command": "None", "control_line": "None"},
    ],
    ids=["absent", "blank", "the-word-none"],
)
async def test_a_met_reading_without_a_control_is_kept_as_a_refusal(
    control: dict[str, str],
) -> None:
    req = request(**control)
    bus = Bus()
    result = await send(bus, req, store=Store(ON))
    reading = bus.reading()
    assert result.published
    assert reading["verdict"] == "could_not_read"
    assert reading["refusal"] == "control_missing"
    assert reading["control_command"] is None


async def test_a_control_that_shows_the_expected_value_did_not_fail() -> None:
    req = request(**{**CONTROL, "control_line": "node_x answered ok"})
    bus = Bus()
    await send(bus, req, store=Store(ON))
    assert bus.reading()["verdict"] == "could_not_read"
    assert bus.reading()["refusal"] == "control_did_not_fail"


@pytest.mark.parametrize("verdict", ["not_met", "could_not_read"])
async def test_a_negative_reading_is_stored_without_a_control(verdict: str) -> None:
    bus = Bus()
    result = await send(bus, request(verdict=verdict), store=Store(ON))
    assert result.published
    assert bus.reading()["verdict"] == verdict
    assert bus.reading()["refusal"] is None


@pytest.mark.parametrize("half", ["control_command", "control_line"])
def test_half_a_control_beside_a_negative_verdict_is_refused(half: str) -> None:
    body = {**request(verdict="not_met").model_dump(mode="json"), half: CONTROL[half]}
    body.pop("correlation_id")
    with pytest.raises(ValueError, match="both halves"):
        ModelCriterionReading.model_validate(
            {**body, "reader_started_at": "2026-12-26T10:00:00Z"}
        )


@pytest.mark.parametrize(
    "half",
    [
        {"control_command": CONTROL["control_command"]},
        {"control_line": CONTROL["control_line"]},
        {**CONTROL, "control_command": "  "},
        {**CONTROL, "control_line": ""},
        {**CONTROL, "control_line": "none"},
    ],
    ids=["no-line", "no-command", "blank-command", "blank-line", "the-word-none"],
)
async def test_a_met_reading_with_half_a_control_is_kept_and_blocks(
    half: dict[str, str],
) -> None:
    bus = Bus()
    await send(bus, request(**CONTROL), store=Store(ON))
    result = await send(
        bus, request(read_at="2026-12-26T13:00:00Z", **half), store=Store(ON)
    )
    assert result.published, result.reason
    kept = bus.reading()
    assert kept["verdict"] == "could_not_read"
    assert kept["refusal"] == "control_half_missing"
    assert kept["control_command"] is None
    assert kept["control_line"] is None
    readings = read_criterion_readings(
        "OMN-1",
        [json.dumps({"row": json.loads(sent[2])["reading"]}) for sent in bus.sent],
    )
    assert max(readings, key=lambda r: r.read_at).verdict.value == "could_not_read"


@pytest.mark.parametrize(
    ("store", "named"),
    [
        (Store(), "setting_absent"),
        (Store({"send_control_fields": False}), "setting_false"),
        (Store(broken=True), "setting_unreadable"),
        (Store({"send_control_fields": "true"}), "setting_unreadable"),
    ],
    ids=["absent", "false", "no-answer", "not-a-boolean"],
)
async def test_the_new_fields_go_out_only_while_the_setting_says_so(
    store: Store, named: str
) -> None:
    bus = Bus()
    result = await send(bus, request(**CONTROL), store=store)
    assert result.published
    assert result.control_fields.startswith(f"not_sent: {named}")
    assert not set(NEW_FIELDS) & set(bus.reading())


def test_a_request_without_a_control_keeps_the_key_it_had() -> None:
    # The key the code before the control fields gave this request, as a fixed value.
    before = "4e74e504-7a33-5c1b-aafb-8033040c848f"
    assert str(request().correlation_id) == before
    assert str(request(control_command=None, control_line=None).correlation_id) == (
        before
    )
    assert str(request(**CONTROL).correlation_id) != before
