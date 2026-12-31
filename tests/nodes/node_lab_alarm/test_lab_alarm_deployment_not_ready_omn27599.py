# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deployment-not-ready condition of node_lab_alarm (OMN-28596, AC3; gate OMN-27599 AC-3).

A lab gateway stayed short of ready for hours after a sign-in server restart and no check read its Deployment. The
condition reads every Deployment of the namespaces the overlay lists and alarms, one subject per
namespace/deployment, when the ready copies stay below the wanted copies longer than a bound the settings store
holds. Namespace and deployment names below are made up.
"""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import overlay as overlay_module
from omnimarket.nodes.node_lab_alarm import (
    runtime_lab_alarm_conditions as conditions_module,
)
from omnimarket.nodes.node_lab_alarm.adapters import routed_delivery_adapters as routed
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.adapters.job_adapters import (
    InMemoryJobReader,
    SshKubectlJobReader,
)
from omnimarket.nodes.node_lab_alarm.handlers import (
    handler_deployment_not_ready as deployment,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    HandlerAlarmSeverityRoute,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_deployment_not_ready import (
    CONDITION,
    HandlerDeploymentNotReady,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_deployment_not_ready import (
    EnumDeploymentNotReadyOutcome,
    ModelDeploymentNotReadyCommand,
    ModelDeploymentNotReadyResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelDeploymentNotReadySettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    JobsUnreadableError,
    NotReadyBoundUnreadableError,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    read_store_not_ready_bound,
    run_condition_verb,
    run_deployment_not_ready,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    NODE_NAME as DELIVERY_RECORD,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_START = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)
_BOUND = 600


def _deployments(**copies: tuple[int, int]) -> str:
    """name -> (wanted, ready). Kubernetes omits readyReplicas when none is ready."""
    return json.dumps(
        {
            "items": [
                {
                    "metadata": {"name": name.replace("_", "-")},
                    "spec": {"replicas": wanted},
                    "status": {"readyReplicas": ready} if ready else {},
                }
                for name, (wanted, ready) in copies.items()
            ]
        }
    )


class _Rig:
    def __init__(self, documents: dict[str, str], bound: int | None = _BOUND) -> None:
        self.reader = InMemoryJobReader(deployments=documents)
        self.since = InMemoryGrowthStreaks()
        self.bound = bound
        self.now = _START
        self.channel = InMemoryAlarmChannel()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (
                        _SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml"
                    ).read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: self.now,
        )
        self.handler = HandlerDeploymentNotReady(
            settings=ModelDeploymentNotReadySettings(
                namespaces=("example-dev", "example-customer"),
                kubectl_command=("kubectl",),
                timeout_seconds=30,
                state_path=".onex_state/unused.json",
            ),
            reader=self.reader,
            bound=self._bound,
            since=self.since,
            clock=lambda: self.now,
            delivery=delivery,
        )

    def _bound(self) -> int:
        if self.bound is None:
            raise NotReadyBoundUnreadableError("the bound is unset")
        return self.bound

    def run(
        self, after: int = 0, *, write: bool = True
    ) -> ModelDeploymentNotReadyResult:
        self.now = _START + timedelta(seconds=after)
        return self.handler.handle(
            ModelDeploymentNotReadyCommand(correlation_id="dep-1", write=write)
        )


def _both(
    dev: tuple[int, int] = (1, 1), customer: tuple[int, int] = (1, 1)
) -> dict[str, str]:
    return {
        "example-dev": _deployments(api=dev),
        "example-customer": _deployments(gateway=customer),
    }


def test_the_customer_deployment_short_past_the_bound_alarms_by_name() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    first = rig.run()
    assert first.outcome is EnumDeploymentNotReadyOutcome.OK
    assert "example-customer/gateway 0 of 1 ready for 0s" in first.evidence
    assert rig.run(_BOUND).outcome is EnumDeploymentNotReadyOutcome.OK
    assert rig.channel.posts == []
    late = rig.run(_BOUND + 1)
    assert late.outcome is EnumDeploymentNotReadyOutcome.ALARM
    assert [line.partition(": ")[0] for line in late.alarms] == [
        "example-customer/gateway"
    ]
    assert "0 of 1 ready" in late.alarms[0]
    assert len(rig.channel.posts) == 1
    rig.run(_BOUND + 100)
    assert len(rig.channel.posts) == 1


def test_fewer_than_wanted_counts_although_some_copies_are_ready() -> None:
    rig = _Rig(_both(dev=(3, 2)))
    rig.run()
    assert rig.run(_BOUND + 1).alarms[0].startswith("example-dev/api: 2 of 3 ready")


def test_recovery_ends_the_episode_and_restarts_the_clock() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run()
    rig.run(_BOUND + 1)
    rig.reader.deployments.update(_both())
    assert rig.run(_BOUND + 2).outcome is EnumDeploymentNotReadyOutcome.OK
    rig.reader.deployments.update(_both(customer=(1, 0)))
    assert rig.run(_BOUND + 3).outcome is EnumDeploymentNotReadyOutcome.OK
    assert rig.run(2 * _BOUND + 4).outcome is EnumDeploymentNotReadyOutcome.ALARM
    assert len(rig.channel.posts) == 2


@pytest.mark.parametrize("wanted_ready", [(0, 0), (2, 2), (1, 2)])
def test_a_deployment_with_what_it_wants_never_alarms(
    wanted_ready: tuple[int, int],
) -> None:
    rig = _Rig(_both(customer=wanted_ready))
    rig.run()
    assert rig.run(10 * _BOUND).outcome is EnumDeploymentNotReadyOutcome.OK
    assert rig.since.load() == {}


def test_a_deleted_deployment_ends_its_episode() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run()
    rig.run(_BOUND + 1)
    rig.reader.deployments["example-customer"] = _deployments(other=(1, 1))
    assert rig.run(_BOUND + 2).outcome is EnumDeploymentNotReadyOutcome.OK
    assert rig.since.load() == {}


def test_an_unset_bound_is_named_in_the_reading_and_is_never_ok() -> None:
    rig = _Rig(_both(customer=(1, 0)), bound=None)
    result = rig.run()
    assert result.outcome is EnumDeploymentNotReadyOutcome.INDETERMINATE
    assert "the bound is unset" in result.evidence
    assert "example-customer/gateway 0 of 1 ready" in result.evidence
    assert result.alarms == ()
    # The clock ran while the bound was unset, so setting it judges the whole outage.
    rig.bound = _BOUND
    assert rig.run(_BOUND + 1).outcome is EnumDeploymentNotReadyOutcome.ALARM
    healthy = _Rig(_both(), bound=None).run()
    assert healthy.outcome is EnumDeploymentNotReadyOutcome.INDETERMINATE


def test_an_unread_namespace_is_not_measured_and_keeps_its_clock() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run()
    rig.reader.unreadable["example-customer"] = "forbidden"
    result = rig.run(_BOUND + 1)
    assert result.outcome is EnumDeploymentNotReadyOutcome.INDETERMINATE
    assert "example-customer (forbidden)" in result.evidence
    del rig.reader.unreadable["example-customer"]
    assert rig.run(_BOUND + 2).outcome is EnumDeploymentNotReadyOutcome.ALARM


def test_an_alarm_is_raised_although_another_namespace_was_not_read() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run()
    rig.reader.unreadable["example-dev"] = "forbidden"
    result = rig.run(_BOUND + 1)
    assert result.outcome is EnumDeploymentNotReadyOutcome.ALARM
    assert "not measured" in result.evidence


@pytest.mark.parametrize(
    "document", ["not json", '{"kind": "Status"}', '{"items": []}', '{"items": [{}]}']
)
def test_an_answer_that_names_no_deployment_is_never_ok(document: str) -> None:
    rig = _Rig({"example-dev": document, "example-customer": document})
    assert rig.run().outcome is EnumDeploymentNotReadyOutcome.INDETERMINATE


def test_a_probe_keeps_no_clock_and_delivers_nothing() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run(write=False)
    assert rig.since.load() == {}
    rig.run()
    assert (
        rig.run(_BOUND + 1, write=False).outcome is EnumDeploymentNotReadyOutcome.ALARM
    )
    assert rig.channel.posts == []


def test_a_clock_that_cannot_be_kept_is_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = _Rig(_both(customer=(1, 0)))

    def _refuse(streaks: object) -> None:
        raise OSError("read only")

    monkeypatch.setattr(rig.since, "save", _refuse)
    result = rig.run()
    assert result.outcome is EnumDeploymentNotReadyOutcome.INDETERMINATE
    assert "state-unwritable" in result.reasons


def test_the_bound_comes_from_the_settings_store_and_an_unset_one_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored: dict[str, object] = {}

    def _table() -> tuple[object, None]:
        class _Store:
            def get_document(self, overlay_id: str) -> object:
                return stored.get(overlay_id)

        return _Store(), None

    monkeypatch.setattr(
        "omnimarket.handlers.settings.settings_cli.open_live_settings_table", _table
    )
    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader._document_from_store",
        lambda store, overlay_id: store.get_document(overlay_id),
    )
    with pytest.raises(
        NotReadyBoundUnreadableError, match="max_not_ready_seconds is unset"
    ):
        read_store_not_ready_bound()
    stored[overlay_module.DEPLOYMENT_NOT_READY_RECORD] = {"max_not_ready_seconds": 90}
    assert read_store_not_ready_bound() == 90
    stored[overlay_module.DEPLOYMENT_NOT_READY_RECORD] = {"max_not_ready_seconds": 0}
    with pytest.raises(NotReadyBoundUnreadableError, match="was not read"):
        read_store_not_ready_bound()


def test_the_real_reader_lists_deployments_through_the_prefix(tmp_path: Path) -> None:
    fake = tmp_path / "kubectl"
    fake.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    reader = SshKubectlJobReader((str(fake),))
    assert reader.read_deployments("example-customer", 30).strip() == (
        "get deployments -n example-customer -o json"
    )
    with pytest.raises(JobsUnreadableError):
        SshKubectlJobReader((str(tmp_path / "absent"),)).read_deployments("x", 30)


def _example_overlay() -> ModelLabAlarmOverlay:
    return ModelLabAlarmOverlay.model_validate(
        yaml.safe_load(
            (_SRC / "node_lab_alarm/overlay.example.yaml").read_text(encoding="utf-8")
        )
    )


def test_the_verb_prints_the_reading_and_exits_by_outcome() -> None:
    rig = _Rig(_both(customer=(1, 0)))
    rig.run()
    rig.now = _START + timedelta(seconds=_BOUND + 1)
    lines: list[str] = []
    code = run_deployment_not_ready(
        "deployment-not-ready",
        overlay=_example_overlay(),
        handler=rig.handler,
        out=lines.append,
    )
    assert code == 2
    assert any(line.startswith("ALARM example-customer/gateway: ") for line in lines)


def test_the_dispatcher_runs_the_verb_and_an_overlay_without_the_block_refuses() -> (
    None
):
    overlay = _example_overlay()
    # The example runs on the in-memory bus: nothing is read, so the run is not measured.
    assert (
        run_condition_verb("deployment-not-ready-probe", "none", overlay=overlay) == 3
    )
    bare = overlay.model_copy(update={"deployment_not_ready": None})
    assert run_deployment_not_ready("deployment-not-ready", overlay=bare) == 1


def _runtime_overlay(tmp_path: Path) -> ModelLabAlarmOverlay:
    for namespace, document in _both(customer=(1, 0)).items():
        (tmp_path / f"{namespace}.json").write_text(document, encoding="utf-8")
    kubectl = tmp_path / "kubectl"
    # Argv is ``get deployments -n <namespace> -o json``.
    kubectl.write_text('#!/bin/sh\ncat "$(dirname "$0")/$4.json"\n', encoding="utf-8")
    kubectl.chmod(kubectl.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "since.json"
    example = _example_overlay()
    assert example.deployment_not_ready is not None
    raw = example.model_dump(mode="json")
    raw["bus"]["backend"] = "runtime"
    raw["alarm_delivery"] = {"enabled": True}
    raw["deployment_not_ready"] = {
        "namespaces": ["example-dev", "example-customer"],
        "kubectl_command": [str(kubectl)],
        "timeout_seconds": 30,
        "state_path": str(state),
    }
    return ModelLabAlarmOverlay.model_validate(raw)


class _SettingsTable:
    def __init__(self, delivery: object) -> None:
        self.delivery = delivery
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.reads.append(overlay_id)
        if overlay_id == overlay_module.DEPLOYMENT_NOT_READY_RECORD:
            return {"document": {"max_not_ready_seconds": _BOUND}}
        assert overlay_id == DELIVERY_RECORD
        if isinstance(self.delivery, Exception):
            raise self.delivery
        return None if self.delivery is None else {"document": self.delivery}


@pytest.fixture
def delivery_table(monkeypatch: pytest.MonkeyPatch) -> _SettingsTable:
    delivery_raw = yaml.safe_load(
        (_SRC / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    # A file-only read would load a valid document without this condition's owner.
    bootstrap = ModelDeliveryOverlay.model_validate(delivery_raw)
    monkeypatch.setattr(conditions_module, "load_delivery_overlay", lambda: bootstrap)
    # The merge base loads the file only in the runtime module.
    monkeypatch.setattr(deployment, "load_overlay", lambda: bootstrap, raising=False)
    delivery_raw["owner_routes"][CONDITION] = delivery_raw["owner_routes"].pop(
        "example_condition"
    )
    delivery_raw["repeat_interval_minutes"] = 60
    table = _SettingsTable(delivery_raw)
    monkeypatch.setattr(
        "omnimarket.handlers.settings.settings_cli.open_live_settings_table",
        lambda: (table, None),
    )
    return table


@pytest.mark.parametrize(
    "refuse",
    [None, "channel refused"],
    ids=["success", "refused"],
)
def test_deployment_alarm_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delivery_table: _SettingsTable,
    refuse: str | None,
) -> None:
    """Each tick rebuilds the real router. Only the clock, kubectl, store and delivery I/O stand in."""
    overlay = _runtime_overlay(tmp_path)
    ledger = InMemoryAlarmLedger()
    channel = InMemoryAlarmChannel()
    channel.refuse = refuse
    parts = routed._Parts(
        channel, ledger, InMemoryDeliveryState(), InMemoryDeliveryState()
    )
    monkeypatch.setitem(routed._PARTS_BUILDERS, "inmemory", lambda *_: parts)
    now = [_START]

    class _Clock(datetime):
        @classmethod
        def now(cls, _tz: object = None) -> datetime:
            return now[0]

    monkeypatch.setattr(conditions_module, "datetime", _Clock)
    monkeypatch.setattr(routed, "datetime", _Clock)

    assert run_condition_verb("deployment-not-ready", "none", overlay=overlay) == 0, (
        "the first sight of a short deployment is inside the bound"
    )
    assert (tmp_path / "since.json").is_file(), "the first run kept no clock on disk"
    now[0] = _START + timedelta(seconds=_BOUND + 1)
    lines: list[str] = []
    code = run_deployment_not_ready(
        "deployment-not-ready", overlay=overlay, out=lines.append
    )
    assert code == 2
    assert any(line.startswith("ALARM example-customer/gateway: ") for line in lines)
    [delivery] = [line for line in lines if line.startswith("DELIVERY ")]
    assert f"{CONDITION}:example-customer/gateway" in delivery
    assert DELIVERY_RECORD in delivery_table.reads
    if refuse is not None:
        assert channel.posts == []
        assert "channel=failed" in delivery
        assert f"failure=channel: {refuse}" in delivery
        return

    assert "channel=delivered" in delivery
    # The owner push uses a separate category on the same channel.
    [alarm] = [text for category, text in channel.posts if category == "lab-alarm"]
    assert CONDITION in alarm
    assert "example-customer/gateway" in alarm

    def messages() -> list[str]:
        return [row for _, row in ledger.rows if " | MSG | " in row]

    [initial] = messages()
    assert "to=example-owner-lane" in initial
    assert "example-customer/gateway" in initial
    raised = now[0]
    for seconds in (0, 3599, 3600, 3601):
        now[0] = raised + timedelta(seconds=seconds)
        code = run_deployment_not_ready("deployment-not-ready", overlay=overlay)
        assert code == 2
        assert len(messages()) == (1 if seconds < 3600 else 2)
    assert "still open after 1h" in messages()[1]
    assert sum(" | FRICTION | " in row for _, row in ledger.rows) == 1
    # A delayed tick uses the current record, and sends one reminder even if several periods elapsed.
    assert isinstance(delivery_table.delivery, dict)
    delivery_table.delivery["repeat_interval_minutes"] = 5
    now[0] = raised + timedelta(minutes=76)
    code = run_deployment_not_ready("deployment-not-ready", overlay=overlay)
    assert code == 2
    assert len(messages()) == 3


@pytest.mark.parametrize(
    "document",
    [
        None,
        {},
        {"bad": "value"},
        {"bad": "x" * 65536},
        OSError("unpublished details"),
    ],
    ids=["missing", "empty", "invalid", "large-invalid", "read-error"],
)
def test_unreadable_delivery_settings_cannot_fall_back_to_a_file(
    tmp_path: Path, delivery_table: _SettingsTable, document: object
) -> None:
    delivery_table.delivery = document
    overlay = _runtime_overlay(tmp_path)
    # Record the first sight even if the route cannot be read. Delivery failure exits as an alarm.
    lines: list[str] = []
    code = run_deployment_not_ready(
        "deployment-not-ready", overlay=overlay, out=lines.append
    )
    assert code == 2
    first_seen = json.loads((tmp_path / "since.json").read_text())
    assert first_seen["example-customer/gateway"] > 0
    assert DELIVERY_RECORD in delivery_table.reads
    output = "".join(lines)
    assert "DELIVERY delivery-unavailable:" in output
    assert load_topics()["deployment_not_ready_run_failed"] in output
    assert "unpublished details" not in output
    assert "x" * 100 not in output


def test_live_store_cannot_open_keeps_the_clock_and_reports_a_safe_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> None:
        raise RuntimeError("unpublished details")

    monkeypatch.setattr(
        "omnimarket.handlers.settings.settings_cli.open_live_settings_table",
        unavailable,
    )
    lines: list[str] = []
    code = run_deployment_not_ready(
        "deployment-not-ready", overlay=_runtime_overlay(tmp_path), out=lines.append
    )
    assert code == 2
    assert (tmp_path / "since.json").is_file()
    assert "DELIVERY delivery-unavailable:NodeOverlayStoreUnansweredError" in "".join(
        lines
    )
    assert "unpublished details" not in "".join(lines)


def test_inmemory_delivery_uses_the_fixture_without_the_live_table(
    tmp_path: Path, delivery_table: _SettingsTable
) -> None:
    runtime = _runtime_overlay(tmp_path)
    fixture = runtime.model_copy(update={"bus": _example_overlay().bus})
    port = deployment.deployment_delivery(fixture)
    assert isinstance(port, HandlerAlarmSeverityRoute)
    assert delivery_table.reads == []


def test_runtime_store_delivery_preserves_the_alarm_source_check(
    tmp_path: Path, delivery_table: _SettingsTable
) -> None:
    overlay = _runtime_overlay(tmp_path)
    lag = overlay.lag.model_copy(update={"record_condition": "undeclared-example"})
    lines: list[str] = []
    code = run_deployment_not_ready(
        "deployment-not-ready",
        overlay=overlay.model_copy(update={"lag": lag}),
        out=lines.append,
    )
    assert code == 2
    assert DELIVERY_RECORD in delivery_table.reads
    assert "DELIVERY delivery-unavailable:UndeclaredAlarmSourceError" in "".join(lines)


def test_a_probe_and_disabled_delivery_do_not_read_delivery_settings(
    tmp_path: Path, delivery_table: _SettingsTable
) -> None:
    overlay = _runtime_overlay(tmp_path)
    code = run_deployment_not_ready("deployment-not-ready-probe", overlay=overlay)
    assert code == 0
    assert not (tmp_path / "since.json").exists()
    assert overlay.alarm_delivery is not None
    for wiring in (None, overlay.alarm_delivery.model_copy(update={"enabled": False})):
        disabled = overlay.model_copy(update={"alarm_delivery": wiring})
        code = run_deployment_not_ready("deployment-not-ready", overlay=disabled)
        assert code == 0
    assert delivery_table.reads == [overlay_module.DEPLOYMENT_NOT_READY_RECORD] * 3


def test_a_relative_state_path_lands_in_the_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scheduled or runtime working directory holds no state: the declared state folder does."""
    folder = tmp_path / "state"
    monkeypatch.setenv("ONEX_STATE_DIR", str(folder))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(
        conditions_module._DEPLOYMENT_NOT_READY_PORTS,
        "inmemory",
        lambda _settings: (
            InMemoryJobReader(deployments=_both(customer=(1, 0))),
            lambda: _BOUND,
        ),
    )
    overlay = _example_overlay()
    assert overlay.deployment_not_ready is not None
    assert overlay.deployment_not_ready.state_path.startswith(".onex_state/")

    assert run_deployment_not_ready("deployment-not-ready", overlay=overlay) == 0

    assert (folder / "lab-alarm/deployment-not-ready-since.json").is_file()
    assert not (tmp_path / ".onex_state").exists()


def test_the_contract_routes_and_schedules_the_condition() -> None:
    contract = yaml.safe_load(
        (_SRC / "node_lab_alarm/contract.yaml").read_text(encoding="utf-8")
    )
    topics = load_topics()
    for role in (
        "deployment_not_ready_run_started",
        "deployment_not_ready_run_completed",
        "deployment_not_ready_run_failed",
    ):
        assert topics[role] in contract["externally_consumed_topics"]
    assert "deployment_not_ready_requested" in contract["topics"]
    rows = [r for r in contract["alarm_sources"] if r["condition"] == CONDITION]
    assert [(r["severity"], r["posts_via"]) for r in rows] == [("page", "router")]
    assert "deployment-not-ready" in SCHEDULABLE_VERBS
    result = _Rig(_both()).run()
    assert [t for t, _ in events_for(result, topics)] == [
        topics["deployment_not_ready_run_started"],
        topics["deployment_not_ready_run_completed"],
    ]
