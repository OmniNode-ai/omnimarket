# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The house-route-drift condition of node_lab_alarm (OMN-23906).

A house routing row overrides the delegation ladder for its task type. On 2026-12-19 a model server moved ports, the
store ladder was updated and four house rows were not; delegation failed for four days and nothing alarmed. The
planted row of these tests is that row: it names the model and the old address, where the ladder declares another model
and another model is served. ALARM: a row names an address the ladder does not hold, or a model the ladder does not
declare there, or a model the address does not serve. OK: every row agrees (or there is no row). INDETERMINATE: the
rows, the ladder or a served-model list cannot be read; an unreadable source never reads as healthy.
"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.house_route_adapters import (
    CommandHouseRouteRowReader,
    HttpServedModelReader,
    InMemoryHouseRouteRowReader,
    InMemoryRouteLadderReader,
    InMemoryServedModelReader,
    StoreRouteLadderReader,
    house_route_query,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_failed_jobs import load_topics
from omnimarket.nodes.node_lab_alarm.handlers.handler_house_route_drift import (
    CONDITION,
    HandlerHouseRouteDrift,
    events_for,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_house_route_drift import (
    EnumHouseRouteDriftOutcome,
    ModelHouseRoute,
    ModelHouseRouteDriftCommand,
    ModelLadderRung,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelHouseRouteDriftSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    HouseRouteRowsUnreadableError,
    RouteLadderUnreadableError,
    ServedModelsUnreadableError,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    CONDITION_VERBS,
    run_house_route_drift,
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
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_NODE = _SRC / "node_lab_alarm"
_DELIVER = _SRC / "node_lab_alarm_deliver_effect"
_CLOCK = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)

_MOVED_TO = "http://model-a.example:8000/v1/chat/completions"
_OLD = "http://model-a.example:8112/v1/chat/completions"
_HOSTED = "https://hosted.example/api/v1/chat/completions"
_LADDER = (
    ModelLadderRung(
        backend_id="local-coder",
        endpoint_url=_MOVED_TO,
        model_name="moved-model",
        probe=True,
    ),
    ModelLadderRung(
        backend_id="local-second", endpoint_url=_OLD, model_name="new-model", probe=True
    ),
    ModelLadderRung(
        backend_id="hosted-rung",
        endpoint_url=_HOSTED,
        model_name="hosted-model",
        probe=False,
    ),
)
_SERVED = {
    "http://model-a.example:8000/v1": ("moved-model",),
    "http://model-a.example:8112/v1": ("new-model",),
}


def _row(
    task_type: str = "code_generation",
    endpoint_url: str = _MOVED_TO,
    model_name: str = "moved-model",
    backend_id: str = "local-coder",
) -> ModelHouseRoute:
    return ModelHouseRoute(
        task_type=task_type,
        backend_id=backend_id,
        endpoint_url=endpoint_url,
        model_name=model_name,
    )


#: The row of 2026-12-19: the moved model at the address it left.
_STALE = _row(endpoint_url=_OLD)


class _Rig:
    def __init__(
        self,
        *rows: ModelHouseRoute,
        ladder: tuple[ModelLadderRung, ...] = _LADDER,
        served: dict[str, tuple[str, ...]] | None = None,
        rows_fault: str = "",
        ladder_fault: str = "",
    ) -> None:
        self.rows = InMemoryHouseRouteRowReader(rows, unreadable=rows_fault)
        self.ladder = InMemoryRouteLadderReader(ladder, unreadable=ladder_fault)
        self.served = InMemoryServedModelReader(_SERVED if served is None else served)
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: _CLOCK,
        )
        self.handler = HandlerHouseRouteDrift(
            rows=self.rows,
            ladder=self.ladder,
            served=self.served,
            delivery=delivery,
            probe_timeout_seconds=5,
        )


def _command(*, write: bool = True) -> ModelHouseRouteDriftCommand:
    return ModelHouseRouteDriftCommand(
        correlation_id="house-route-drift-1", write=write
    )


def test_a_row_at_the_address_its_model_left_is_an_alarm_naming_both_readings() -> None:
    result = _Rig(_STALE).handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith("local-coder@model-a.example:8112: ")
    assert "code_generation" in alarm
    assert "moved-model" in alarm
    assert "the ladder declares new-model there" in alarm
    assert "the address serves new-model" in alarm


def test_a_row_at_an_address_the_ladder_does_not_hold_is_an_alarm() -> None:
    row = _row(endpoint_url="http://model-b.example:9000/v1/chat/completions")
    result = _Rig(
        row, served={"http://model-b.example:9000/v1": ("moved-model",)}
    ).handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.ALARM
    [alarm] = result.alarms
    assert "the ladder holds no rung at this address" in alarm


def test_a_server_that_changed_its_model_under_an_agreeing_ladder_is_an_alarm() -> None:
    served = {"http://model-a.example:8000/v1": ("swapped-model",)}
    result = _Rig(_row(), served=served).handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.ALARM
    assert "the address serves swapped-model" in result.alarms[0]


def test_rows_that_agree_with_the_ladder_and_the_server_are_ok() -> None:
    result = _Rig(_row(), _row(task_type="test")).handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.OK
    assert result.alarms == ()
    assert "2 house row(s)" in result.evidence


def test_no_house_row_is_ok_and_says_so() -> None:
    result = _Rig().handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.OK
    assert "0 house row(s)" in result.evidence


def test_task_types_sharing_one_wrong_route_are_one_alarm() -> None:
    result = _Rig(_STALE, _row(task_type="test", endpoint_url=_OLD)).handler.handle(
        _command()
    )
    [alarm] = result.alarms
    assert "code_generation,test" in alarm


def test_a_hosted_address_is_checked_against_the_ladder_and_never_probed() -> None:
    rig = _Rig(
        _row(endpoint_url=_HOSTED, model_name="hosted-model", backend_id="hosted-rung")
    )
    result = rig.handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.OK
    assert rig.served.calls == []


@pytest.mark.parametrize(
    ("rows_fault", "ladder_fault"), [("database refused", ""), ("", "store unanswered")]
)
def test_an_unreadable_source_is_indeterminate(
    rows_fault: str, ladder_fault: str
) -> None:
    rig = _Rig(_STALE, rows_fault=rows_fault, ladder_fault=ladder_fault)
    result = rig.handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.INDETERMINATE
    assert result.alarms == ()
    assert (rows_fault or ladder_fault) in result.evidence
    assert rig.channel.posts == []


def test_a_ladder_with_no_local_rung_is_indeterminate() -> None:
    result = _Rig(_row(), ladder=(_LADDER[2],)).handler.handle(_command())
    assert result.outcome is EnumHouseRouteDriftOutcome.INDETERMINATE
    assert "no local rung" in result.evidence


def test_a_silent_server_is_indeterminate_and_never_hides_another_alarm() -> None:
    silent = {"http://model-a.example:8112/v1": ("new-model",)}
    assert (
        _Rig(_row(), served=silent).handler.handle(_command()).outcome
        is EnumHouseRouteDriftOutcome.INDETERMINATE
    )
    both = _Rig(
        _row(), _row(task_type="test", endpoint_url=_OLD), served=silent
    ).handler.handle(_command())
    assert both.outcome is EnumHouseRouteDriftOutcome.ALARM
    assert len(both.alarms) == 1


def test_the_alarm_is_delivered_once_and_ok_ends_the_episode() -> None:
    rig = _Rig(_STALE)
    subject = "local-coder@model-a.example:8112"
    first = rig.handler.handle(_command())
    assert first.delivery == (
        f"{CONDITION}:{subject} channel=delivered ledger=delivered",
    )
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 1
    rig.rows.rows = (_row(),)
    assert rig.handler.handle(_command()).outcome is EnumHouseRouteDriftOutcome.OK
    rig.rows.rows = (_STALE,)
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 2


def test_a_probe_delivers_nothing() -> None:
    rig = _Rig(_STALE)
    result = rig.handler.handle(_command(write=False))
    assert result.outcome is EnumHouseRouteDriftOutcome.ALARM
    assert rig.channel.posts == []


def test_the_chain_ends_in_the_completed_or_failed_terminal() -> None:
    topics = load_topics()
    ok = events_for(_Rig(_row()).handler.handle(_command()), topics)
    bad = events_for(_Rig(_STALE).handler.handle(_command()), topics)
    assert ok[-1][0] == topics["house_route_drift_run_completed"]
    assert bad[-1][0] == topics["house_route_drift_run_failed"]


def _overlay(**override: object) -> ModelLabAlarmOverlay:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    return ModelLabAlarmOverlay.model_validate(raw | override)


def test_the_verb_is_registered_and_schedulable() -> None:
    assert {"house-route-drift", "house-route-drift-probe"} <= set(CONDITION_VERBS)
    assert "house-route-drift" in SCHEDULABLE_VERBS


def test_the_verb_refuses_an_overlay_without_the_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        run_house_route_drift(
            "house-route-drift", overlay=_overlay(house_route_drift=None)
        )
        == 1
    )
    assert "LAB-ALARM-REFUSED house_route_drift" in capsys.readouterr().err


def test_the_verb_prints_the_reading_and_exits_by_outcome() -> None:
    overlay = _overlay()
    # The verb builds its own handler on the overlay's in-memory backend: no rows and no rung reads INDETERMINATE.
    built: list[str] = []
    assert (
        run_house_route_drift(
            "house-route-drift-probe", overlay=overlay, out=built.append
        )
        == 3
    )
    assert "the ladder read holds no local rung" in "".join(built)
    lines: list[str] = []
    code = run_house_route_drift(
        "house-route-drift-probe",
        overlay=overlay,
        handler=_Rig(_STALE).handler,
        out=lines.append,
    )
    text = "".join(lines)
    assert code == 2
    assert "HOUSE-ROUTE-DRIFT outcome=ALARM alarms=1" in text
    assert "ALARM local-coder@model-a.example:8112: " in text


def test_the_settings_refuse_an_empty_command() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        ModelHouseRouteDriftSettings(
            rows_command=(), timeout_seconds=30, probe_timeout_seconds=5
        )


def test_the_query_names_the_house_tenant_and_skips_the_rows_the_house_never_reads() -> (
    None
):
    query = house_route_query()
    assert str(HOUSE_TENANT_UUID) in query
    assert "task_type <> '*'" in query
    assert "delegation_routing_tenant_overlay" in query


def _script(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "rows"
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_the_command_reader_sends_the_query_on_stdin_and_reads_the_json_line(
    tmp_path: Path,
) -> None:
    seen = tmp_path / "sql"
    document = json.dumps([_STALE.model_dump()])
    script = _script(tmp_path, f"cat > {seen}\necho SET\necho '{document}'")
    rows = CommandHouseRouteRowReader((str(script),), timeout_seconds=10).read()
    assert rows == (_STALE,)
    assert seen.read_text(encoding="utf-8") == house_route_query()


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("echo 'no such table' >&2\nexit 3", "exited 3: no such table"),
        ("exit 0", "printed no row list"),
        ('echo \'[{"task_type": "test"}]\'', "not a routing row"),
    ],
)
def test_the_command_reader_names_what_it_could_not_read(
    tmp_path: Path, body: str, reason: str
) -> None:
    with pytest.raises(HouseRouteRowsUnreadableError, match=reason):
        CommandHouseRouteRowReader(
            (str(_script(tmp_path, body)),), timeout_seconds=10
        ).read()


class _Models(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"object": "list", "data": [{"id": "served-model"}]}).encode()
        self.send_response(200 if self.path == "/v1/models" else 404)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class _NoModelList(_Models):
    def do_GET(self) -> None:
        self.send_response(404)
        self.end_headers()


@contextmanager
def _model_server(handler: type[_Models] = _Models) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_the_served_model_reader_reads_the_ids_of_a_live_server() -> None:
    with _model_server() as base:
        assert HttpServedModelReader().read(f"{base}/v1", 5) == ("served-model",)
    with (
        _model_server(_NoModelList) as base,
        pytest.raises(ServedModelsUnreadableError),
    ):
        HttpServedModelReader().read(f"{base}/v1", 5)


def test_the_ladder_is_the_delegation_routing_overlay_and_the_packaged_hosted_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "delegation_routing"
    folder.mkdir()
    (folder / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "delegation_routing_overlay.v1",
                "local_endpoints": {
                    "backends": [
                        {
                            "backend_id": "local-coder",
                            "kind": "endpoint",
                            "provider": "local",
                            "tier": "local",
                            "endpoint_url": _MOVED_TO,
                            "model_name": "moved-model",
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    ladder = StoreRouteLadderReader().read()
    [local] = [rung for rung in ladder if rung.probe]
    assert (local.backend_id, local.endpoint_url, local.model_name) == (
        "local-coder",
        _MOVED_TO,
        "moved-model",
    )
    assert any(rung.endpoint_url.startswith("https://") for rung in ladder)


def test_a_broken_ladder_document_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "delegation_routing"
    folder.mkdir()
    (folder / "overlay.yaml").write_text("local_endpoints: 7\n", encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    with pytest.raises(RouteLadderUnreadableError):
        StoreRouteLadderReader().read()
