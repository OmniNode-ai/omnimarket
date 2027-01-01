# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The experiment record and its assignment node, with test records only (OMN-28968)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.experiment.model_experiment_assignment import (
    EnumAssignmentReason,
    ModelExperimentAssignmentRequest,
    ModelExperimentAssignmentResult,
    ModelExperimentExposure,
)
from omnimarket.models.experiment.model_experiment_settings import (
    ModelExperimentSettingsRecord,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_experiment_assignment_effect.handlers import (
    handler_experiment_assignment as handler_module,
)
from omnimarket.nodes.node_experiment_assignment_effect.handlers.handler_experiment_assignment import (
    HandlerExperimentAssignment,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_projection_overlay_store.support import Loopback

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 23, 4, 0, tzinfo=UTC)
START = NOW - timedelta(days=1)
END = NOW + timedelta(days=1)
SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"


def record(
    *,
    revision: int = 1,
    state: str = "on",
    shares: tuple[int, int] = (50, 50),
    history: list[dict[str, Any]] | None = None,
    **changes: Any,
) -> dict[str, Any]:
    entry = {
        "question": "does variant b do better",
        "changes": "the operation run",
        "variants": [
            {"name": "a", "share": shares[0], "operation": "op.a"},
            {"name": "b", "share": shares[1], "operation": "op.b"},
        ],
        "subject_kind": "ticket",
        "state": state,
        "owner": "test-owner",
        "start": START.isoformat(),
        "end": END.isoformat(),
        "measure": "merges per lane hour",
        "stop_rule": "after 20 each",
        "revision": revision,
        "share_history": history
        or [
            {
                "revision": 1,
                "in_force_from": START.isoformat(),
                "shares": {"a": shares[0], "b": shares[1]},
            }
        ],
    }
    entry.update(changes)
    return entry


class Node(HandlerExperimentAssignment):
    """The handler with its store and clock supplied by the test."""

    def __init__(self, store: Any, clock: Any) -> None:
        self.store, self.clock = store, clock

    def _store(self) -> Any:
        return self.store

    def _now(self) -> datetime:
        return self.clock()


class Lab:
    """The set command, the store behind it and a warm assignment handler reading that store."""

    def __init__(self) -> None:
        self.loop = Loopback()
        self.setter = self.loop.handler(clock=lambda: NOW)
        self.now = NOW
        self.node = Node(self.loop.store, lambda: self.now)

    async def set(self, name: str, value: Any, **extra: Any) -> Any:
        given = {} if extra.get("remove") else {"value": value}
        return await self.setter.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {
                    "overlay_id": "experiment_records",
                    "key": f"record.{name}",
                    **given,
                    "actor": "test-lane",
                    **extra,
                }
            )
        )

    def assign(
        self, subject_id: str, name: str = "trial", **changes: Any
    ) -> tuple[ModelExperimentAssignmentResult, ModelLabAlarmDeliveryRequest | None]:
        events = self.node.handle(request(subject_id, name, **changes))
        results = [e for e in events if isinstance(e, ModelExperimentAssignmentResult)]
        alarms = [e for e in events if isinstance(e, ModelLabAlarmDeliveryRequest)]
        assert len(results) == 1, "every assignment leaves exactly one trace"
        assert len(alarms) <= 1
        return results[0], alarms[0] if alarms else None


def request(
    subject_id: str, name: str = "trial", **changes: Any
) -> ModelExperimentAssignmentRequest:
    fields: dict[str, Any] = {
        "correlation_id": "c-1",
        "experiment": name,
        "subject_kind": "ticket",
        "subject_id": subject_id,
        "baseline_reference": "op.base",
        "approved_references": ("op.a", "op.b"),
        "max_copy_age_s": 60,
    }
    fields.update(changes)
    return ModelExperimentAssignmentRequest.model_validate(fields)


def expected(name: str, subject_id: str, share_a: int = 50) -> str:
    """The rule, written out independently: sha256 of the three names, modulo 100, in listed order."""
    text = json.dumps([name, "ticket", subject_id], separators=(",", ":"))
    return (
        "a"
        if int(hashlib.sha256(text.encode()).hexdigest(), 16) % 100 < share_a
        else "b"
    )


def assert_baseline(
    result: ModelExperimentAssignmentResult, reason: EnumAssignmentReason
) -> None:
    assert result.exposure.reason is reason
    assert result.exposure.variant is None
    assert result.exposure.reference == "op.base"


def assert_ok(alarm: ModelLabAlarmDeliveryRequest | None) -> None:
    assert alarm is not None
    assert alarm.outcome is EnumDeliveryCondition.OK
    assert not alarm.alarms


def assert_alarm(alarm: ModelLabAlarmDeliveryRequest | None) -> None:
    assert alarm is not None
    assert alarm.outcome is EnumDeliveryCondition.ALARM
    assert alarm.alarms


# --- the record ---


@pytest.mark.parametrize(
    "change",
    [
        {"end": None},
        {"end": START.isoformat()},
        {"end": "2026-11-30T00:00:00"},
        {"variants": [{"name": "a", "share": 99, "operation": "op.a"}]},
        {"variants": [{"name": "a", "share": 101, "operation": "op.a"}]},
        {"variants": [{"name": "a", "share": 100, "operation": "skip the review"}]},
        {"variants": [{"name": "a", "share": 100}]},
        {"skip_checks": True},
        {"permissions": ["admin"]},
        {"variants": [{"name": "a", "share": 100, "operation": "op.a", "skip": "x"}]},
    ],
)
def test_record_refuses(change: dict[str, Any]) -> None:
    ModelExperimentSettingsRecord.model_validate(record(shares=(100, 0)))
    entry = record(shares=(100, 0), **change)
    if "variants" in change:
        entry["share_history"][0]["shares"] = {
            v["name"]: v["share"] for v in change["variants"]
        }
    with pytest.raises(ValidationError):
        ModelExperimentSettingsRecord.model_validate(entry)


def test_record_requires_an_end_date() -> None:
    entry = record()
    del entry["end"]
    with pytest.raises(ValidationError):
        ModelExperimentSettingsRecord.model_validate(entry)


# --- written through the settings store ---


async def test_a_new_name_is_set_changed_paused_and_switched_off() -> None:
    lab = Lab()
    await lab.set("trial", record())
    await lab.set("other", record())
    await lab.set("trial", record(revision=2, state="paused"))
    await lab.set("trial", record(revision=3, state="off"))
    held = (await lab.loop.store.read_current("experiment_records"))["document"][
        "record"
    ]
    assert held["trial"]["revision"] == 3
    assert held["other"]["revision"] == 1
    assert len(lab.loop.store.audit_write_ids) == 4


async def test_a_write_with_no_end_or_wrong_shares_is_refused() -> None:
    lab = Lab()
    no_end = record()
    del no_end["end"]
    for bad in (no_end, record(shares=(50, 49))):
        with pytest.raises(OverlaySettingSetRefusedError):
            await lab.set("trial", bad)
    assert lab.loop.store.audit_write_ids == ()


async def test_two_writes_from_one_revision_of_an_entry_one_is_refused() -> None:
    lab = Lab()
    await lab.set("trial", record())
    await lab.set("trial", record(revision=2, state="paused"))
    with pytest.raises(OverlaySettingSetRefusedError):
        await lab.set("trial", record(revision=2, state="off"))
    held = (await lab.loop.store.read_current("experiment_records"))["document"][
        "record"
    ]
    assert held["trial"]["state"] == "paused"


@pytest.mark.parametrize("revision", [1, 3])
async def test_the_entry_revision_rises_by_one(revision: int) -> None:
    lab = Lab()
    await lab.set("trial", record())
    with pytest.raises(OverlaySettingSetRefusedError):
        await lab.set("trial", record(revision=revision, state="off"))


async def test_past_shares_cannot_be_rewritten_or_dropped() -> None:
    lab = Lab()
    first = record()
    await lab.set("trial", first)
    changed = [
        *first["share_history"],
        {
            "revision": 2,
            "in_force_from": NOW.isoformat(),
            "shares": {"a": 10, "b": 90},
        },
    ]
    with pytest.raises(OverlaySettingSetRefusedError):
        await lab.set("trial", record(revision=2, shares=(10, 90), history=changed[1:]))
    await lab.set("trial", record(revision=2, shares=(10, 90), history=changed))


async def test_an_entry_is_switched_off_not_removed() -> None:
    lab = Lab()
    await lab.set("trial", record())
    await lab.set("other", record())
    with pytest.raises(OverlaySettingSetRefusedError):
        await lab.set("trial", None, remove=True)


# --- assignment ---


async def test_known_ids_get_the_rules_variant_also_on_retry() -> None:
    lab = Lab()
    await lab.set("trial", record())
    ids = [f"T-{n}" for n in range(200)]
    seen = set()
    for subject_id in ids:
        first, alarm = lab.assign(subject_id)
        again, _ = lab.assign(subject_id)
        assert first.exposure.variant == expected("trial", subject_id)
        assert first.exposure.reference == f"op.{first.exposure.variant}"
        assert first.exposure.reason is EnumAssignmentReason.ASSIGNED
        assert first.exposure.revision == 1
        assert again.exposure.exposure_id == first.exposure.exposure_id
        assert again.exposure.variant == first.exposure.variant
        assert alarm is not None
        assert alarm.outcome is EnumDeliveryCondition.OK
        seen.add(first.exposure.variant)
    assert seen == {"a", "b"}


@pytest.mark.parametrize(("shares", "only"), [((100, 0), "a"), ((0, 100), "b")])
async def test_shares_of_nothing_and_of_everything(
    shares: tuple[int, int], only: str
) -> None:
    lab = Lab()
    await lab.set("trial", record(shares=shares))
    assert {lab.assign(f"T-{n}")[0].exposure.variant for n in range(200)} == {only}


async def test_work_outside_the_scope_gets_the_baseline_without_alarm() -> None:
    lab = Lab()
    await lab.set("trial", record(scopes=["docs"]))
    for changes in ({"scope": "code"}, {"subject_kind": "session"}):
        result, alarm = lab.assign("T-1", **changes)
        assert_baseline(result, EnumAssignmentReason.OUT_OF_SCOPE)
        assert_ok(alarm)
    inside, _ = lab.assign("T-1", scope="docs")
    assert inside.exposure.reason is EnumAssignmentReason.ASSIGNED


@pytest.mark.parametrize(
    ("state", "reason"),
    [("off", EnumAssignmentReason.OFF), ("paused", EnumAssignmentReason.PAUSED)],
)
async def test_switched_off_reaches_the_next_job_on_a_warm_reader(
    state: str, reason: EnumAssignmentReason
) -> None:
    lab = Lab()
    await lab.set("trial", record())
    before, _ = lab.assign("T-1")
    assert before.exposure.variant is not None
    await lab.set("trial", record(revision=2, state=state))
    after, alarm = lab.assign("T-2")
    assert_baseline(after, reason)
    assert_ok(alarm)


@pytest.mark.parametrize(
    "change", [{"state": "off"}, {"state": "paused"}, {"shares": (0, 100)}]
)
async def test_a_running_job_ends_as_it_began(change: dict[str, Any]) -> None:
    lab = Lab()
    await lab.set("trial", record(shares=(100, 0)))
    begun, _ = lab.assign("T-1")
    history = [
        *record(shares=(100, 0))["share_history"],
        {"revision": 2, "in_force_from": NOW.isoformat(), "shares": {"a": 0, "b": 100}},
    ]
    if "shares" in change:
        change = {**change, "history": history}
    await lab.set("trial", record(**{"revision": 2, "shares": (100, 0), **change}))
    lab.now = END + timedelta(days=3)
    ended, alarm = lab.assign("T-1", started=begun.exposure)
    assert ended.exposure.variant == "a"
    assert ended.exposure.reference == "op.a"
    assert ended.exposure.revision == 1
    assert ended.exposure.reason is EnumAssignmentReason.STARTED
    assert ended.exposure.exposure_id == begun.exposure.exposure_id
    assert alarm is None


async def test_a_job_that_began_on_the_baseline_stays_on_it() -> None:
    lab = Lab()
    await lab.set("trial", record(state="off"))
    begun, _ = lab.assign("T-1")
    await lab.set("trial", record(revision=2))
    later, _ = lab.assign("T-1", started=begun.exposure)
    assert later.exposure.variant is None
    assert later.exposure.reference == "op.base"


@pytest.mark.parametrize("changes", [{"experiment": "other"}, {"subject_id": "T-9"}])
async def test_a_start_record_of_another_job_is_not_kept(
    changes: dict[str, str],
) -> None:
    lab = Lab()
    await lab.set("trial", record(state="off"))
    start = ModelExperimentExposure(
        exposure_id="x",
        experiment=changes.get("experiment", "trial"),
        subject_kind="ticket",
        subject_id=changes.get("subject_id", "T-1"),
        variant="a",
        reference="op.a",
        revision=1,
        reason=EnumAssignmentReason.ASSIGNED,
        assigned_at=NOW,
    )
    result, _ = lab.assign("T-1", started=start)
    assert_baseline(result, EnumAssignmentReason.OFF)


async def test_a_start_record_cannot_bring_an_unapproved_operation() -> None:
    lab = Lab()
    await lab.set("trial", record())
    begun, _ = lab.assign("T-1")
    for variant in (begun.exposure.variant, None):
        forged = begun.exposure.model_copy(
            update={"variant": variant, "reference": "op.skip-review"}
        )
        result, alarm = lab.assign("T-1", started=forged)
        assert_baseline(result, EnumAssignmentReason.REFERENCE_NOT_APPROVED)
        assert_alarm(alarm)


async def test_a_record_cannot_bring_an_operation_the_consumer_did_not_approve() -> (
    None
):
    lab = Lab()
    await lab.set("trial", record())
    for n in range(40):
        result, alarm = lab.assign(f"T-{n}", approved_references=("op.z",))
        assert_baseline(result, EnumAssignmentReason.REFERENCE_NOT_APPROVED)
        assert_alarm(alarm)


def test_the_baseline_holds_no_split() -> None:
    lab = Lab()
    assert {lab.assign(f"T-{n}")[0].exposure.reference for n in range(300)} == {
        "op.base"
    }


async def test_no_subject_id_is_the_baseline_with_an_alarm() -> None:
    lab = Lab()
    await lab.set("trial", record())
    result, alarm = lab.assign("")
    assert_baseline(result, EnumAssignmentReason.NO_SUBJECT_ID)
    assert_alarm(alarm)


def test_missing_record_is_the_baseline_with_an_alarm() -> None:
    result, alarm = Lab().assign("T-1")
    assert_baseline(result, EnumAssignmentReason.RECORD_MISSING)
    assert_alarm(alarm)


def _store_holding(document: Any) -> Any:
    class Held:
        async def read_current(self, overlay_id: str) -> Any:
            return {"document": document}

    return Held()


def _down_store() -> Any:
    class Down:
        async def read_current(self, overlay_id: str) -> Any:
            raise ConnectionError("down")

    return Down()


@pytest.mark.parametrize(
    ("store", "reason"),
    [
        (_down_store(), EnumAssignmentReason.STORE_UNANSWERED),
        (_store_holding("not a mapping"), EnumAssignmentReason.RECORD_INVALID),
        (_store_holding({"record": []}), EnumAssignmentReason.RECORD_INVALID),
        (
            _store_holding({"record": {"trial": {"state": "off"}}}),
            EnumAssignmentReason.RECORD_INVALID,
        ),
        (
            _store_holding({"record": {"trial": "on"}}),
            EnumAssignmentReason.RECORD_INVALID,
        ),
        (_store_holding({"record": {}}), EnumAssignmentReason.RECORD_MISSING),
    ],
)
def test_unreadable_record_is_the_baseline_with_an_alarm(
    store: Any, reason: EnumAssignmentReason
) -> None:
    node = Node(store, lambda: NOW)
    result, alarm = node.handle(request("T-1"))
    assert_baseline(result, reason)
    assert_alarm(alarm)


def test_no_declared_store_is_the_baseline_with_an_alarm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The suite pins an in-memory store for every test; here the process declares none.
    monkeypatch.setattr(
        handler_module, "declared_store_from_inputs", lambda *_args, **_kwargs: None
    )
    node = HandlerExperimentAssignment()
    result, alarm = node.handle(request("T-1"))
    assert_baseline(result, EnumAssignmentReason.STORE_UNANSWERED)
    assert_alarm(alarm)


def test_one_bad_entry_leaves_another_alone() -> None:
    store = _store_holding({"record": {"trial": record(), "bad": {"x": 1}}})
    node = Node(store, lambda: NOW)
    [good, _] = node.handle(request("T-1"))
    assert good.exposure.variant == expected("trial", "T-1")


@pytest.mark.parametrize(
    ("offset_s", "reason"),
    [
        (-1, EnumAssignmentReason.ASSIGNED),
        (0, EnumAssignmentReason.ENDED),
        (1, EnumAssignmentReason.ENDED),
    ],
)
async def test_the_end_date_applies_by_the_clock(
    offset_s: int, reason: EnumAssignmentReason
) -> None:
    lab = Lab()
    await lab.set("trial", record())
    lab.now = END + timedelta(seconds=offset_s)
    result, alarm = lab.assign("T-1")
    assert result.exposure.reason is reason
    if reason is EnumAssignmentReason.ENDED:
        assert_baseline(result, reason)
        assert_alarm(alarm)


async def test_before_the_start_is_the_baseline() -> None:
    lab = Lab()
    await lab.set("trial", record())
    lab.now = START - timedelta(seconds=1)
    result, alarm = lab.assign("T-1")
    assert_baseline(result, EnumAssignmentReason.NOT_STARTED)
    assert_ok(alarm)


@pytest.mark.parametrize(
    ("age_s", "stale"), [(59, False), (60, False), (61, True), (-61, True)]
)
def test_a_stale_copy_is_the_baseline_with_an_alarm(age_s: int, stale: bool) -> None:
    times = iter([NOW - timedelta(seconds=age_s), NOW])
    node = Node(_store_holding({"record": {"trial": record()}}), lambda: next(times))
    events = node.handle(request("T-1"))
    if stale:
        assert_baseline(events[0], EnumAssignmentReason.COPY_STALE)
        assert_alarm(events[1])
    else:
        assert events[0].exposure.reason is EnumAssignmentReason.ASSIGNED


def _delivery() -> tuple[HandlerLabAlarmDeliver, InMemoryAlarmChannel]:
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load(
            (SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text()
        )
    )
    channel, state = InMemoryAlarmChannel(), InMemoryDeliveryState()
    deliver = HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=channel,
        ledger=InMemoryAlarmLedger(),
        state=state,
        clock=lambda: NOW,
    )
    return deliver, channel


def test_the_alarm_is_delivered_and_a_healthy_read_ends_its_episode() -> None:
    deliver, channel = _delivery()
    held: dict[str, Any] = {"record": {}}
    node = Node(_store_holding(held), lambda: NOW)
    missing = node.handle(request("T-1"))[1]
    deliver.handle(missing)
    deliver.handle(node.handle(request("T-2"))[1])
    assert len(channel.posts) == 1
    held["record"]["trial"] = record()
    deliver.handle(node.handle(request("T-3"))[1])
    del held["record"]["trial"]
    deliver.handle(node.handle(request("T-4"))[1])
    assert len(channel.posts) == 2


@pytest.mark.parametrize("state", ["off", "paused"])
def test_a_switched_off_record_ends_the_missing_record_episode(state: str) -> None:
    deliver, channel = _delivery()
    held: dict[str, Any] = {"record": {}}
    node = Node(_store_holding(held), lambda: NOW)
    deliver.handle(node.handle(request("T-1"))[1])
    held["record"]["trial"] = record(state=state)
    [_, ok] = node.handle(request("T-2"))
    assert_ok(ok)
    deliver.handle(ok)
    del held["record"]["trial"]
    deliver.handle(node.handle(request("T-3"))[1])
    assert len(channel.posts) == 2


async def test_an_ended_experiment_then_set_off_sends_one_ok() -> None:
    lab = Lab()
    await lab.set("trial", record())
    lab.now = END + timedelta(seconds=1)
    _, ended = lab.assign("T-1")
    assert_alarm(ended)
    await lab.set("trial", record(revision=2, state="off"))
    result, alarm = lab.assign("T-2")
    assert_baseline(result, EnumAssignmentReason.OFF)
    assert_ok(alarm)


async def test_two_different_assignments_never_share_an_exposure_id() -> None:
    lab = Lab()
    await lab.set("trial", record(shares=(100, 0)))
    first, _ = lab.assign("T-9")
    repeat, _ = lab.assign("T-9")
    assert repeat.exposure.exposure_id == first.exposure.exposure_id
    history = [
        *record(shares=(100, 0))["share_history"],
        {"revision": 2, "in_force_from": NOW.isoformat(), "shares": {"a": 0, "b": 100}},
    ]
    await lab.set("trial", record(revision=2, shares=(0, 100), history=history))
    second, _ = lab.assign("T-9")
    await lab.set(
        "trial", record(revision=3, state="off", shares=(0, 100), history=history)
    )
    baseline, _ = lab.assign("T-9")
    assert (first.exposure.variant, second.exposure.variant) == ("a", "b")
    ids = {r.exposure.exposure_id for r in (first, second, baseline)}
    assert len(ids) == 3


def test_the_contract_publishes_the_trace_and_the_alarm() -> None:
    contract = yaml.safe_load(
        (SRC / "node_experiment_assignment_effect/contract.yaml").read_text()
    )
    published = {e["event_type"]: e["topic"] for e in contract["published_events"]}
    assert published["ModelLabAlarmDeliveryRequest"] == (
        "onex.cmd.omnimarket.lab-alarm-delivery-requested.v1"
    )
    assert published["ModelExperimentAssignmentResult"] == contract["terminal_event"]
    assert set(published.values()) <= set(contract["event_bus"]["publish_topics"])


def test_every_assignment_is_published_on_the_assigned_topic() -> None:
    contract = yaml.safe_load(
        (SRC / "node_experiment_assignment_effect/contract.yaml").read_text()
    )
    topics = {e["event_type"]: e["topic"] for e in contract["published_events"]}
    assigned_topic = "onex.evt.omnimarket.experiment-assigned.v1"

    events = Node(_down_store(), lambda: NOW).handle(request("T-1"))
    assigned = [e for e in events if topics[type(e).__name__] == assigned_topic]

    assert len(assigned) == 1
    assert isinstance(assigned[0], ModelExperimentAssignmentResult)
    assert assigned[0].exposure.subject_id == "T-1"
    assert assigned[0].correlation_id == "c-1"
    assert contract["terminal_event"] == assigned_topic


def test_the_contracts_golden_and_error_cases_run() -> None:
    contract = yaml.safe_load(
        (SRC / "node_experiment_assignment_effect/contract.yaml").read_text()
    )
    topics = {e["topic"]: e["event_type"] for e in contract["published_events"]}
    node = Node(_down_store(), lambda: NOW)
    cases = contract["chain_scenarios"]["cases"]
    assert {case["kind"] for case in cases} == {"GOLDEN", "ERROR"}
    for case in cases:
        events = node.handle(
            ModelExperimentAssignmentRequest.model_validate(
                {"correlation_id": "c-1", **case["input"]["payload"]}
            )
        )
        by_type = {type(event).__name__: event for event in events}
        for wanted in case["expected_events"]:
            got = by_type[topics[wanted["topic"]]].model_dump(mode="json")
            assert {key: got[key] for key in wanted["fields"]} == wanted["fields"]
