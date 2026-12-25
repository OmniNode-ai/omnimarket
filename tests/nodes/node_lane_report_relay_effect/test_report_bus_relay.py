# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane report travels as a typed request event and comes back as a typed result event a projection serves.

No file on one machine feeds or triggers the relay: the request carries the report, any host that serves the
request topic in the consumer group handles it, and a reader on another host asks the projection for the
document id the brief cites.
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

PKG = "omnimarket.nodes.node_lane_report_relay_effect"
handler = importlib.import_module(f"{PKG}.handlers.handler_lane_report_relay")
projection_mod = importlib.import_module(f"{PKG}.handlers.projection_lane_reports")
models = importlib.import_module(f"{PKG}.models.model_lane_report_relay")
pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 22, 50, tzinfo=UTC)
BODY = "# report\nVerdict: done\né\n"


def request(**over):
    args = {
        "lane": "q-busreportrelay-2240c",
        "host_name": "host-a",
        "report_text": BODY,
        "now": NOW,
    }
    args.update(over)
    return models.ModelLaneReportRelayRequest(**args)


def test_a_request_event_yields_a_result_event_carrying_the_document():
    result = handler.HandlerLaneReportRelay().handle(request())
    assert result.error is None
    assert result.document_id.startswith("lane-report:q-busreportrelay-2240c:")
    assert result.report_name == "q-busreportrelay-2240c-2026-12-09T2250Z.md"
    assert result.report_text == BODY


def test_the_document_id_is_content_addressed_so_a_redelivery_is_the_same_document():
    first = handler.HandlerLaneReportRelay().handle(request(host_name="host-a"))
    again = handler.HandlerLaneReportRelay().handle(request(host_name="host-b"))
    other = handler.HandlerLaneReportRelay().handle(request(report_text=BODY + "x"))
    assert first.document_id == again.document_id
    assert other.document_id != first.document_id


def test_the_request_has_no_ssh_trigger_field():
    with pytest.raises(ValidationError):
        models.ModelLaneReportRelayRequest(
            lane="l", host_name="h", report_text="t", target="192.0.2.1"
        )


def test_an_empty_report_is_an_error_not_a_document():
    result = handler.HandlerLaneReportRelay().handle(request(report_text="  \n"))
    assert result.error
    assert result.document_id is None


def test_an_oversized_report_is_refused(monkeypatch):
    monkeypatch.setitem(handler.POLICY, "report_max_bytes", 4)
    result = handler.HandlerLaneReportRelay().handle(request(report_text="12345"))
    assert result.error
    assert result.document_id is None


@pytest.mark.parametrize("lane", ["", "a b", "../x", "a;b"])
def test_a_lane_that_is_not_a_plain_token_is_refused(lane):
    result = handler.HandlerLaneReportRelay().handle(request(lane=lane))
    assert result.error
    assert result.document_id is None


def test_the_handler_touches_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert not hasattr(handler, "write_once")
    handler.HandlerLaneReportRelay().handle(request())
    assert list(tmp_path.iterdir()) == []


def test_a_report_published_on_host_a_is_attached_on_host_b_with_no_shared_file(
    tmp_path,
):
    """Two hosts, two empty directories, only the serialized events cross between them."""
    host_a, host_b = tmp_path / "a", tmp_path / "b"
    host_a.mkdir()
    host_b.mkdir()
    # host A publishes the request; the wire form is plain json.
    wire_request = request(host_name="host-a").model_dump_json()
    # any serving host in the group handles it (here: host B's own consumer)
    served = handler.HandlerLaneReportRelay().handle(
        models.ModelLaneReportRelayRequest.model_validate_json(wire_request)
    )
    wire_result = served.model_dump_json()
    # host B's projection applies the result event it consumed
    projection = projection_mod.ProjectionLaneReports()
    projection.apply(json.loads(wire_result))
    assert projection.read(served.document_id) == BODY
    assert list(host_a.iterdir()) == []
    assert list(host_b.iterdir()) == []


def test_attach_report_reads_the_cited_id_and_names_a_missing_one():
    projection = projection_mod.ProjectionLaneReports()
    served = handler.HandlerLaneReportRelay().handle(request())
    projection.apply(served.model_dump())
    assert projection_mod.attach_report(projection, served.document_id) == BODY
    with pytest.raises(projection_mod.LaneReportMissingError) as exc:
        projection_mod.attach_report(projection, "lane-report:nope:0")
    assert "lane-report:nope:0" in str(exc.value)


def test_an_errored_result_event_never_enters_the_projection():
    projection = projection_mod.ProjectionLaneReports()
    bad = handler.HandlerLaneReportRelay().handle(request(report_text=""))
    projection.apply(bad.model_dump())
    assert projection.document_ids() == []


def test_the_contract_declares_the_consumer_group_and_both_topics():
    contract = json.loads(
        (Path(handler.__file__).resolve().parents[1] / "contract.yaml").read_text()
    )
    assert contract["consumer_group"] == "lane-report-relay"
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.lane-report-relay-requested.v1"
    ]
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.lane-report-relay-completed.v1"
    ]
    assert "ssh_timeout_seconds" not in contract["policy"]
