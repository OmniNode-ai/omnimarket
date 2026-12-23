# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The client's proof overlay and the door's lab overlay, loaded together and joined (OMN-25548).

Each file loads through its node's own overlay model. Every rule has a control: a copy of the committed documents
with one value changed must be refused at load or named by the join.

The door bounds a key and a value by the length of their base64 text, the client by their bytes, so those two limits
are compared after encoding. The door bounds each header other than ``authorization`` by ``max_header_bytes`` on its
own, so the header budget is checked per header.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.contracts.model_ingest_contract import (
    CLIENT_HEADER_SET,
    HEADER_BUDGET_MARGIN,
)
from pydantic import ValidationError

from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_gateway_batch_ingest_effect.kafka_publisher import (
    KafkaConfirmingPublisher,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    MAX_SLUG_CHARS,
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.record_admission import (
    effective_limit,
    kafka_record_size,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.models.model_https_event_bus import (
    BATCH_OVERHEAD_BYTES,
    ModelHttpsEventBus,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.overlay import (
    ModelRuntimeBusForwardOverlay,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import overlay_document
from tests.nodes.node_gateway_batch_ingest_effect.overlay_files import (
    CLIENT_PROOF_OVERLAY,
    DOOR_OVERLAY,
    ROOT_ENV,
    load_document,
)

pytestmark = pytest.mark.unit

_EVENT_ID_CHARS = 64


def _b64_chars(size: int) -> int:
    return 4 * ((size + 2) // 3)


def _https(client: ModelRuntimeBusForwardOverlay) -> ModelHttpsEventBus:
    assert isinstance(client.event_bus, ModelHttpsEventBus)
    return client.event_bus


def _door_record_bound(door: ModelBatchIngestOverlay) -> int:
    """The longest serialized record the door's field limits admit, ids and JSON punctuation included."""
    lim = door.limits
    members = (
        '{"topic":"","key":"","value":"","headers":{},"event_id":"","envelope_id":""}'
    )
    header = lim.max_header_name_chars + lim.max_header_value_chars + len('"":"",')
    return (
        len(members)
        + lim.max_topic_chars
        + lim.max_key_chars
        + lim.max_value_chars
        + lim.max_record_headers * header
        + 2 * _EVENT_ID_CHARS
    )


def _door_confirm_seconds(door: ModelBatchIngestOverlay) -> float:
    """The confirm bound the door's own publisher is built with from this overlay; no broker is contacted."""
    broker = ModelNodeBroker(kind="kafka", bootstrap_servers="broker.invalid:9092")
    publisher = KafkaConfirmingPublisher.from_overlay(door, {}, broker=broker)
    return publisher._confirm_timeout_s


def _header_problems(
    bus: ModelHttpsEventBus, door: ModelBatchIngestOverlay
) -> list[str]:
    """The shared client header set at its worst case plus the margin, and the proxy headers inside that margin."""
    lim = door.limits
    extra_count, extra_percent = HEADER_BUDGET_MARGIN
    worst = {
        name: len(name)
        + (
            bus.max_authorization_bytes
            if bound == "max_authorization_bytes"
            else int(bound)
        )
        for name, bound in CLIENT_HEADER_SET.items()
    }
    found: list[str] = []
    if len(worst) + extra_count > lim.max_header_count:
        found.append("header-count")
    if any(
        size * (100 + extra_percent) > lim.max_header_bytes * 100
        for name, size in worst.items()
        if name != "authorization"
    ):
        found.append("header-bytes")
    proxy_bytes = sum(len(p.name) + p.max_value_bytes for p in door.proxy_headers)
    if (
        len(door.proxy_headers) > extra_count
        or proxy_bytes * 100 > sum(worst.values()) * extra_percent
    ):
        found.append("proxy-allowlist")
    return found


def join_problems(
    client: ModelRuntimeBusForwardOverlay, door: ModelBatchIngestOverlay
) -> list[str]:
    """Every way a batch the client may legally send could be refused by the door."""
    bus = _https(client)
    lim = door.limits
    at_most = {
        "max_batch_records": (bus.max_batch_records, lim.max_batch_records),
        "max_batch_bytes": (bus.max_batch_bytes, lim.max_body_bytes),
        "max_event_bytes": (bus.max_event_bytes, _door_record_bound(door)),
        "max_authorization_bytes": (
            bus.max_authorization_bytes,
            lim.max_authorization_bytes,
        ),
        "max_key_bytes": (_b64_chars(bus.max_key_bytes), lim.max_key_chars),
        "max_value_bytes": (_b64_chars(bus.max_value_bytes), lim.max_value_chars),
        "max_record_headers": (bus.max_record_headers, lim.max_record_headers),
        "max_header_name_chars": (
            bus.max_header_name_chars,
            lim.max_header_name_chars,
        ),
        "max_header_value_chars": (
            bus.max_header_value_chars,
            lim.max_header_value_chars,
        ),
        "max_topic_chars": (bus.max_topic_chars, lim.max_topic_chars),
    }
    found = [name for name, (ours, theirs) in at_most.items() if ours > theirs]
    found.extend(_header_problems(bus, door))
    if bus.door_record_confirm_timeout_seconds < _door_confirm_seconds(door):
        found.append("door_record_confirm_timeout_seconds")
    return found


def kafka_problems(
    client: ModelRuntimeBusForwardOverlay, door: ModelBatchIngestOverlay
) -> list[str]:
    """The topics whose Kafka limit the client's largest record, with the door's stamps, would pass."""
    bus = _https(client)
    headers = (
        *(
            (
                f"{index:02d}".ljust(bus.max_header_name_chars, "h"),
                b"v" * bus.max_header_value_chars,
            )
            for index in range(bus.max_record_headers)
        ),
        ("message-id", b"e" * _EVENT_ID_CHARS),
        ("onex-tenant-id", b"0" * 36),
        ("onex-tenant-slug", b"s" * MAX_SLUG_CHARS),
        ("onex-ingest-door", b"gateway-batch-ingest"),
    )
    size = kafka_record_size(
        door, b"k" * bus.max_key_bytes, b"v" * bus.max_value_bytes, headers
    )
    return [
        entry.topic
        for entry in door.topics
        if size > effective_limit(door, entry.topic)
    ]


def _with_bus(document: dict[str, Any], **bus: object) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    changed["event_bus"].update(bus)
    return changed


def _committed() -> tuple[dict[str, Any], dict[str, Any]]:
    return load_document(CLIENT_PROOF_OVERLAY), load_document(DOOR_OVERLAY)


def _joined(
    client: dict[str, Any], door: dict[str, Any]
) -> tuple[ModelRuntimeBusForwardOverlay, ModelBatchIngestOverlay]:
    return (
        ModelRuntimeBusForwardOverlay.model_validate(client),
        ModelBatchIngestOverlay.model_validate(door),
    )


def test_control_the_door_confirm_bound_is_the_one_its_publisher_waits() -> None:
    """Runs with no documents directory: the bound the join reads follows the message timeout."""
    door = ModelBatchIngestOverlay.model_validate(overlay_document())
    assert _door_confirm_seconds(door) == 2.0


def test_the_overlay_job_runs_the_join_against_its_checkout() -> None:
    """Runs with no documents directory: the one CI job holding a checkout runs both join files against it."""
    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/ci.yml"
    job = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"][
        "overlay-main-load"
    ]
    steps = [s for s in job["steps"] if "test_overlay_join.py" in s.get("run", "")]
    assert len(steps) == 1
    assert "test_deadline_join.py" in steps[0]["run"]
    assert steps[0]["env"][ROOT_ENV].endswith(
        "${{ env.OVERLAYS_CHECKOUT }}/${{ env.OVERLAYS_DOCUMENTS_DIR }}"
    )
    assert "if" not in steps[0]
    assert "continue-on-error" not in steps[0]


@pytest.mark.overlay_documents
def test_the_committed_overlays_load_and_join() -> None:
    client, door = _joined(*_committed())
    assert join_problems(client, door) == []
    assert kafka_problems(client, door) == []


@pytest.mark.overlay_documents
def test_a_client_without_max_attempts_does_not_load() -> None:
    client = copy.deepcopy(load_document(CLIENT_PROOF_OVERLAY))
    del client["event_bus"]["max_attempts"]
    with pytest.raises(ValidationError, match="max_attempts"):
        ModelRuntimeBusForwardOverlay.model_validate(client)


@pytest.mark.overlay_documents
@pytest.mark.parametrize(
    ("field", "door_field", "above"),
    [
        ("max_authorization_bytes", "max_authorization_bytes", 1),
        ("max_key_bytes", "max_key_chars", 1),
        ("max_value_bytes", "max_value_chars", 1),
        ("max_record_headers", "max_record_headers", 1),
        ("max_header_name_chars", "max_header_name_chars", 1),
        ("max_header_value_chars", "max_header_value_chars", 1),
        ("max_topic_chars", "max_topic_chars", 1),
    ],
)
def test_one_client_limit_above_the_door_is_named(
    field: str, door_field: str, above: int
) -> None:
    client, door = _committed()
    changed = _with_bus(client, **{field: door["limits"][door_field] + above})
    assert field in join_problems(*_joined(changed, door))


@pytest.mark.overlay_documents
def test_a_client_record_count_of_101_is_named() -> None:
    client, door = _committed()
    changed = _with_bus(
        client, max_batch_records=101, request_timeout_seconds=101 * 11.0 + 6.0
    )
    changed["flush_timeout_seconds"] = 100_000
    assert join_problems(*_joined(changed, door)) == ["max_batch_records"]


@pytest.mark.overlay_documents
def test_a_client_batch_above_the_door_body_bound_is_named() -> None:
    client, door = _committed()
    changed = _with_bus(client, max_batch_bytes=door["limits"]["max_body_bytes"] + 1)
    assert join_problems(*_joined(changed, door)) == ["max_batch_bytes"]


@pytest.mark.overlay_documents
def test_a_client_event_above_the_door_record_bound_is_named() -> None:
    client, door = _committed()
    bound = _door_record_bound(ModelBatchIngestOverlay.model_validate(door))
    changed = _with_bus(
        client,
        max_event_bytes=bound + 1,
        max_batch_bytes=bound + 1 + BATCH_OVERHEAD_BYTES,
    )
    changed["flush_timeout_seconds"] = 100_000
    assert "max_event_bytes" in join_problems(*_joined(changed, door))


@pytest.mark.overlay_documents
def test_a_door_header_bound_without_the_margin_is_named() -> None:
    client, door = _committed()
    worst = max(
        len(name) + int(bound)
        for name, bound in CLIENT_HEADER_SET.items()
        if bound != "max_authorization_bytes"
    )
    door["limits"]["max_header_bytes"] = worst
    assert "header-bytes" in join_problems(*_joined(client, door))


@pytest.mark.overlay_documents
def test_a_proxy_allowlist_above_the_margin_is_named() -> None:
    client, door = _committed()
    door["proxy_headers"].append({"name": "x-oversized", "max_value_bytes": 4096})
    assert join_problems(*_joined(client, door)) == ["proxy-allowlist"]


@pytest.mark.overlay_documents
def test_a_client_confirm_assumption_below_the_door_is_named() -> None:
    client, door = _committed()
    changed = _with_bus(client, door_record_confirm_timeout_seconds=10.0)
    assert join_problems(*_joined(changed, door)) == [
        "door_record_confirm_timeout_seconds"
    ]


@pytest.mark.overlay_documents
def test_a_flush_bound_of_one_request_does_not_load() -> None:
    client = copy.deepcopy(load_document(CLIENT_PROOF_OVERLAY))
    client["flush_timeout_seconds"] = client["event_bus"]["request_timeout_seconds"]
    with pytest.raises(ValidationError, match="flush_timeout_seconds"):
        ModelRuntimeBusForwardOverlay.model_validate(client)


@pytest.mark.overlay_documents
def test_a_client_value_above_the_smallest_kafka_limit_is_named() -> None:
    client, door = _committed()
    smallest = min(t["topic_max_message_bytes"] for t in door["topics"])
    loaded, loaded_door = _joined(_with_bus(client, max_value_bytes=smallest), door)
    assert kafka_problems(loaded, loaded_door) != []


@pytest.mark.overlay_documents
@pytest.mark.parametrize("section", ["limits", "kafka"])
def test_overlay_required_keys_each_deleted_key_refuses_the_door_load(
    section: str,
) -> None:
    door = load_document(DOOR_OVERLAY)
    keys = [key for key in door[section] if key != "workspace_config_root"]
    assert keys
    for key in keys:
        changed = copy.deepcopy(door)
        del changed[section][key]
        with pytest.raises(ValidationError, match=key):
            ModelBatchIngestOverlay.model_validate(changed)
