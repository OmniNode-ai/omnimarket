# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: the claude-hook-events projection against the capture contract.

The fixtures under ``tests/fixtures/claude_hook_capture`` are copied verbatim
from the omniclaude capture-contract PR (omniclaude#2370, head 22c255f242),
where ``scripts/generate_claude_hook_capture_fixtures.py`` generates them:

* ``events/<Hook>.json`` -- one wire event per hook type, all 33;
* ``scenarios/*.events.jsonl`` -- a nested subagent tree, a Workflow-spawned
  agent and an orphan agent whose sidecar was unreadable;
* ``expected_projection/*.jsonl`` -- the rows the contract says this writer
  must reproduce from those scenarios;
* ``capture_contract_pins.json`` -- the facts this node must agree with, read
  out of the contract at that head: the 33 hook types, the metadata payload
  keys, and the projection columns. (The contract YAML itself is not copied:
  it names topics, which this repo only accepts from contracts it owns.)

The scenario tests drive the REAL writer entry (``handle()``, the one the
runtime calls) against an in-memory stand-in for the database that executes
the writer's own statements, identified by the module constants. The SQL
semantics themselves are proven against real Postgres in
``test_omn19513_claude_hook_events_real_postgres.py``.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_projection_claude_hook_events.handlers import (
    handler_claude_hook_events_writer as writer_module,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_claude_hook_events_writer import (
    ClaudeHookEventsProjectionWriter,
)
from omnimarket.nodes.node_projection_claude_hook_events.handlers.handler_projection_claude_hook_events import (
    SOURCE_TOPIC,
    HandlerProjectionClaudeHookEvents,
)
from omnimarket.nodes.node_projection_claude_hook_events.models import (
    ALLOWED_PAYLOAD_KEYS,
    EnumClaudeHookEventName,
    EnumParentResolution,
    ModelClaudeHookEventWire,
    ModelClaudeHookProjectionRequest,
    ModelKnownParentToolCall,
)
from omnimarket.nodes.node_projection_claude_hook_events.models.model_claude_hook_event_wire import (
    TRANSPORT_STAMP_KEYS,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "claude_hook_capture"
SCENARIOS = ("subagent_tree", "workflow_agent", "orphan_agent")


#: The capture contract's metadata topic, as omniclaude#2370 declares it.
CAPTURE_TOPIC = "onex.evt.omniclaude.hook-event.v1"  # onex-topic-allow: the omniclaude capture contract's metadata topic


def _capture_contract() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (FIXTURES / "capture_contract_pins.json").read_text(encoding="utf-8")
    )
    return loaded


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _scenario_events(name: str) -> list[dict[str, Any]]:
    return _jsonl(FIXTURES / "scenarios" / f"{name}.events.jsonl")


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


class _InMemoryHookTables:
    """Executes the writer's own statements against two in-memory tables.

    Statements are recognised by identity with the writer's module constants,
    so a statement the writer issues that this stand-in does not know fails
    loudly instead of being answered with an empty list.
    """

    _EVENT_COLUMNS = (
        "event_id",
        "session_id",
        "agent_id",
        "is_subagent",
        "agent_type",
        "parent_tool_use_id",
        "parent_agent_id",
        "workflow_run_id",
        "spawn_depth",
        "hook_event_name",
        "tool_use_id",
        "tool_name",
        "prompt_id",
        "turn_id",
        "correlation_id",
        "causation_id",
        "emitted_at",
        "payload",
        "content_ref_ids",
        "source_topic",
        "goal_id",
        "parent_goal_id",
        "lane",
        "model",
        "host",
        "exit_code",
        "guard",
        "refusal_reason",
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "assistant_message_count",
        "producer_seq",
        "actor",
    )

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        self.spans: dict[tuple[str, str], dict[str, Any]] = {}
        self._cursor = 0
        self.connected = False

    async def connect(self) -> None:
        self.connected = True

    async def close(self) -> None:
        self.connected = False

    def _next_cursor(self) -> int:
        self._cursor += 1
        return self._cursor

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        assert self.connected, "call connect() first"
        if query is writer_module._SELECT_PARENT_CALL:
            session_id, tool_use_id = params
            return [
                {"agent_id": row["agent_id"]}
                for row in self.events.values()
                if row["session_id"] == session_id
                and row["tool_use_id"] == tool_use_id
                and row["hook_event_name"] == "PreToolUse"
            ][:1]
        if query is writer_module._INSERT_EVENT:
            return self._insert_event(params)
        if query is writer_module._UPSERT_SPAN:
            return self._upsert_span(params)
        if query is writer_module._REPAIR_CHILD_SPANS:
            session_id, parent_tool_use_id, parent_agent_id, resolution = params
            repaired = []
            for span in self.spans.values():
                if (
                    span["session_id"] == session_id
                    and span["parent_tool_use_id"] == parent_tool_use_id
                    and span["parent_resolution"] == "unknown"
                ):
                    span["parent_agent_id"] = parent_agent_id
                    span["parent_resolution"] = resolution
                    repaired.append({"agent_id": span["agent_id"]})
            return repaired
        if query is writer_module._REPAIR_CHILD_EVENTS:
            session_id, parent_tool_use_id, parent_agent_id = params
            repaired = []
            for row in self.events.values():
                if (
                    row["session_id"] == session_id
                    and row["parent_tool_use_id"] == parent_tool_use_id
                    and row["parent_agent_id"] != parent_agent_id
                ):
                    row["parent_agent_id"] = parent_agent_id
                    repaired.append({"event_id": row["event_id"]})
            return repaired
        if query is writer_module._SELECT_PARENT_CALLS_BATCH:
            sessions, tool_use_ids = params
            wanted = set(zip(sessions, tool_use_ids, strict=True))
            return [
                {
                    "session_id": row["session_id"],
                    "tool_use_id": row["tool_use_id"],
                    "agent_id": row["agent_id"],
                }
                for row in self.events.values()
                if (row["session_id"], row["tool_use_id"]) in wanted
                and row["hook_event_name"] == "PreToolUse"
            ]
        if query is writer_module._INSERT_EVENTS_BATCH:
            (document,) = params
            returned: list[dict[str, Any]] = []
            for item in json.loads(document):
                item["emitted_at"] = datetime.fromisoformat(item["emitted_at"])
                item["payload"] = json.dumps(item["payload"])
                inserted = self._insert_event(
                    tuple(item[name] for name in self._EVENT_COLUMNS)
                )
                returned.extend({**row, "event_inserted": True} for row in inserted)
            return returned
        if query is writer_module._UPSERT_SPANS_BATCH:
            (document,) = params
            spans: list[dict[str, Any]] = []
            for item in json.loads(document):
                item["started_at"] = datetime.fromisoformat(item["started_at"])
                if item["stopped_at"] is not None:
                    item["stopped_at"] = datetime.fromisoformat(item["stopped_at"])
                spans.extend(
                    self._upsert_span(
                        tuple(
                            item[name]
                            for name in (
                                "session_id",
                                "agent_id",
                                "agent_type",
                                "parent_tool_use_id",
                                "parent_agent_id",
                                "parent_resolution",
                                "workflow_run_id",
                                "spawn_depth",
                                "started_at",
                                "stopped_at",
                                "model",
                                "description",
                                "workflow_phase",
                            )
                        )
                    )
                )
            return spans
        raise AssertionError(f"unexpected statement: {query[:80]}")

    def _insert_event(self, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        columns = self._EVENT_COLUMNS
        assert len(params) == len(columns)
        row = dict(zip(columns, params, strict=True))
        key = str(row["event_id"])
        if key in self.events:
            return []
        row["projection_cursor"] = self._next_cursor()
        self.events[key] = row
        return [
            {"event_id": row["event_id"], "projection_cursor": row["projection_cursor"]}
        ]

    def _upsert_span(self, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        (
            session_id,
            agent_id,
            agent_type,
            parent_tool_use_id,
            parent_agent_id,
            parent_resolution,
            workflow_run_id,
            spawn_depth,
            started_at,
            stopped_at,
            model,
            description,
            workflow_phase,
        ) = params
        count = sum(
            1
            for row in self.events.values()
            if row["session_id"] == session_id
            and row["agent_id"] == agent_id
            and row["hook_event_name"] in {"PostToolUse", "PostToolUseFailure"}
        )
        key = (session_id, agent_id)
        span = self.spans.get(key)
        if span is None:
            span = {
                "session_id": session_id,
                "agent_id": agent_id,
                "agent_type": agent_type,
                "parent_tool_use_id": parent_tool_use_id,
                "parent_agent_id": parent_agent_id,
                "parent_resolution": parent_resolution,
                "workflow_run_id": workflow_run_id,
                "spawn_depth": spawn_depth,
                "started_at": started_at,
                "stopped_at": stopped_at,
                "tool_call_count": count,
                "model": model,
                "description": description,
                "workflow_phase": workflow_phase,
                "projection_cursor": self._next_cursor(),
            }
            self.spans[key] = span
        else:
            upgrade = (
                span["parent_resolution"] == "unknown"
                and parent_resolution != "unknown"
            )
            span["agent_type"] = span["agent_type"] or agent_type
            span["parent_tool_use_id"] = (
                span["parent_tool_use_id"] or parent_tool_use_id
            )
            span["workflow_run_id"] = span["workflow_run_id"] or workflow_run_id
            if span["spawn_depth"] is None:
                span["spawn_depth"] = spawn_depth
            span["model"] = span["model"] or model
            span["description"] = span["description"] or description
            span["workflow_phase"] = span["workflow_phase"] or workflow_phase
            if upgrade:
                span["parent_agent_id"] = parent_agent_id
                span["parent_resolution"] = parent_resolution
            span["started_at"] = min(span["started_at"], started_at)
            stops = [s for s in (span["stopped_at"], stopped_at) if s is not None]
            span["stopped_at"] = max(stops) if stops else None
            span["tool_call_count"] = count
        return [
            {
                "session_id": session_id,
                "agent_id": agent_id,
                "parent_resolution": span["parent_resolution"],
                "tool_call_count": span["tool_call_count"],
                "projection_cursor": span["projection_cursor"],
            }
        ]

    def event_rows_as_contract_json(self) -> dict[str, dict[str, Any]]:
        """Stored event rows in the shape the contract's expected rows use."""
        out: dict[str, dict[str, Any]] = {}
        for key, row in self.events.items():
            out[key] = {
                "event_id": str(row["event_id"]),
                "session_id": row["session_id"],
                "agent_id": row["agent_id"],
                "is_subagent": row["is_subagent"],
                "agent_type": row["agent_type"],
                "parent_tool_use_id": row["parent_tool_use_id"],
                "parent_agent_id": row["parent_agent_id"],
                "workflow_run_id": row["workflow_run_id"],
                "spawn_depth": row["spawn_depth"],
                "hook_event_name": row["hook_event_name"],
                "tool_use_id": row["tool_use_id"],
                "tool_name": row["tool_name"],
                "prompt_id": row["prompt_id"],
                "turn_id": row["turn_id"],
                "correlation_id": str(row["correlation_id"]),
                "causation_id": (
                    str(row["causation_id"])
                    if row["causation_id"] is not None
                    else None
                ),
                "emitted_at": _iso(row["emitted_at"]),
                "payload": json.loads(row["payload"]),
                "content_ref_ids": list(row["content_ref_ids"]),
                "source_topic": row["source_topic"],
            }
        return out

    def span_rows_as_contract_json(self) -> dict[tuple[str, str], dict[str, Any]]:
        return {
            key: {
                "session_id": span["session_id"],
                "agent_id": span["agent_id"],
                "agent_type": span["agent_type"],
                "parent_tool_use_id": span["parent_tool_use_id"],
                "parent_agent_id": span["parent_agent_id"],
                "parent_resolution": span["parent_resolution"],
                "workflow_run_id": span["workflow_run_id"],
                "spawn_depth": span["spawn_depth"],
                "started_at": _iso(span["started_at"]),
                "stopped_at": _iso(span["stopped_at"]),
                "tool_call_count": span["tool_call_count"],
                "model": span["model"],
                "description": span["description"],
                "workflow_phase": span["workflow_phase"],
            }
            for key, span in self.spans.items()
        }


def _writer(tables: _InMemoryHookTables) -> ClaudeHookEventsProjectionWriter:
    writer = ClaudeHookEventsProjectionWriter()
    writer._db = tables  # type: ignore[assignment]
    return writer


def _deliver(
    writer: ClaudeHookEventsProjectionWriter, event: dict[str, Any]
) -> dict[str, Any]:
    """Hand the writer exactly what the runtime hands it: event plus injections."""
    message: dict[str, Any] = json.loads(json.dumps(event))
    message["_topic"] = SOURCE_TOPIC
    message["_event_type"] = "hook-event"
    message["_partition"] = 0
    message["_offset"] = 7
    message["_db"] = object()
    return writer.handle(message)


# --------------------------------------------------------------------------
# Pins to the capture contract
# --------------------------------------------------------------------------


def test_the_hook_list_matches_the_capture_contract() -> None:
    contract = _capture_contract()
    contract_hooks = set(contract["coverage_hooks"])
    assert len(contract_hooks) == 33
    # OMN-18946: the two events a plugin hook derives ride the same topic.
    derived = set(contract["derived_hooks"])
    assert derived == {"GuardRefusal", "AssistantUsage"}
    assert {
        member.value for member in EnumClaudeHookEventName
    } == contract_hooks | derived


def test_the_payload_allowlist_matches_the_capture_contract() -> None:
    assert set(_capture_contract()["metadata_payload_keys"]) == ALLOWED_PAYLOAD_KEYS


def test_the_subscribe_topic_is_the_capture_contract_topic() -> None:
    assert SOURCE_TOPIC == CAPTURE_TOPIC


def test_every_fixture_payload_key_is_declared() -> None:
    """Positive control for the allowlist: the producer's own events pass it."""
    for path in sorted((FIXTURES / "events").glob("*.json")):
        payload = json.loads(path.read_text("utf-8"))["payload"]
        assert set(payload) <= ALLOWED_PAYLOAD_KEYS, path.name


def test_the_migration_declares_every_contract_column() -> None:
    """Every column the contract's projection declares exists in the DDL."""
    migrations_dir = Path(writer_module.__file__).resolve().parent.parent / "migrations"
    migration = "".join(
        path.read_text(encoding="utf-8")
        for path in sorted(migrations_dir.glob("*.sql"))
    )
    projection = _capture_contract()["projection"]
    for table in ("event_table", "lineage_table"):
        for column in projection[table]["columns"]:
            assert f"ADD COLUMN IF NOT EXISTS {column} " in migration, (
                f"{projection[table]['name']}.{column} missing from the DDL"
            )


def test_the_parent_resolution_values_match_the_contract() -> None:
    values = _capture_contract()["projection"]["lineage_table"][
        "parent_resolution_values"
    ]
    assert {member.value for member in EnumParentResolution} == set(values)


# --------------------------------------------------------------------------
# The fold, per hook type
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hook", [member.value for member in EnumClaudeHookEventName], ids=str
)
def test_every_hook_type_fixture_folds_to_one_row(hook: str) -> None:
    event = json.loads((FIXTURES / "events" / f"{hook}.json").read_text("utf-8"))
    result = HandlerProjectionClaudeHookEvents().handle(
        ModelClaudeHookProjectionRequest.model_validate(event)
    )
    row = result.event_row
    assert row.hook_event_name.value == hook
    assert row.session_id == event["lineage"]["session_id"]
    assert row.agent_id == event["lineage"]["agent_id"]
    assert row.payload == event["payload"]
    assert row.content_ref_ids == tuple(
        ref["content_record_id"] for ref in event["content_refs"]
    )
    assert row.source_topic == SOURCE_TOPIC
    assert (result.span_update is None) == (event["lineage"]["agent_id"] is None)


def test_the_fold_is_a_function_of_its_input() -> None:
    event = json.loads((FIXTURES / "events" / "PostToolUse.json").read_text("utf-8"))
    handler = HandlerProjectionClaudeHookEvents()
    first = handler.handle(ModelClaudeHookProjectionRequest.model_validate(event))
    second = handler.handle(ModelClaudeHookProjectionRequest.model_validate(event))
    assert first == second


def test_a_main_thread_parent_is_not_unknown() -> None:
    """The contract's central distinction: found-and-main-thread vs not found."""
    event = _scenario_events("subagent_tree")[2]
    assert event["hook_event_name"] == "SubagentStart"
    wire = ModelClaudeHookEventWire.model_validate(event)
    handler = HandlerProjectionClaudeHookEvents()

    unresolved = handler.handle(ModelClaudeHookProjectionRequest(event=wire))
    assert unresolved.span_update is not None
    assert unresolved.span_update.parent_resolution is EnumParentResolution.UNKNOWN

    resolved = handler.handle(
        ModelClaudeHookProjectionRequest(
            event=wire,
            known_parent_calls=(
                ModelKnownParentToolCall(
                    session_id=wire.lineage.session_id,
                    tool_use_id="toolu_main_1",
                    agent_id=None,
                ),
            ),
        )
    )
    assert resolved.span_update is not None
    assert resolved.span_update.parent_resolution is EnumParentResolution.MAIN_THREAD
    assert resolved.span_update.parent_agent_id is None


# --------------------------------------------------------------------------
# The scenarios, through the real writer entry
# --------------------------------------------------------------------------


def _expected_event_rows() -> dict[str, dict[str, Any]]:
    rows = _jsonl(FIXTURES / "expected_projection" / "claude_hook_events.jsonl")
    out = {}
    for row in rows:
        # ingested_at is projection-side write time: the database assigns it,
        # so the generator's placeholder (equal to emitted_at) is not a value
        # any real writer can reproduce. Every other column is compared.
        row.pop("ingested_at")
        out[row["event_id"]] = row
    return out


def _expected_span_rows() -> dict[tuple[str, str], dict[str, Any]]:
    rows = _jsonl(FIXTURES / "expected_projection" / "claude_agent_spans.jsonl")
    return {(row["session_id"], row["agent_id"]): row for row in rows}


def _run_all_scenarios(tables: _InMemoryHookTables) -> list[dict[str, Any]]:
    writer = _writer(tables)
    return [
        _deliver(writer, event)
        for name in SCENARIOS
        for event in _scenario_events(name)
    ]


def test_scenarios_reproduce_the_contract_expected_rows() -> None:
    tables = _InMemoryHookTables()
    results = _run_all_scenarios(tables)

    assert all(result["event_inserted"] for result in results)
    assert tables.event_rows_as_contract_json() == _expected_event_rows()
    assert tables.span_rows_as_contract_json() == _expected_span_rows()


def test_a_subagents_tool_calls_are_told_apart_from_the_main_threads() -> None:
    """The finding this node answers: same session, three different owners."""
    tables = _InMemoryHookTables()
    _run_all_scenarios(tables)
    tree = [
        row
        for row in tables.event_rows_as_contract_json().values()
        if row["session_id"] == "session-subagent-tree"
        and row["hook_event_name"] == "PostToolUse"
    ]
    owners = {(row["tool_use_id"], row["agent_id"]) for row in tree}
    assert owners == {
        ("toolu_sub_1", "a1"),
        ("toolu_sub_3", "a2"),
        ("toolu_sub_2", "a1"),
        ("toolu_main_1", None),
    }


def test_a_replay_changes_nothing() -> None:
    tables = _InMemoryHookTables()
    _run_all_scenarios(tables)
    events_before = tables.event_rows_as_contract_json()
    spans_before = tables.span_rows_as_contract_json()

    replayed = _run_all_scenarios(tables)

    assert not any(result["event_inserted"] for result in replayed)
    # A redelivered main-thread event writes nothing and says so.
    main_thread = [r for r in replayed if r["agent_id"] is None]
    assert main_thread
    assert all(r["rows_upserted"] == 0 for r in main_thread)
    assert tables.event_rows_as_contract_json() == events_before
    assert tables.span_rows_as_contract_json() == spans_before


def test_a_child_written_before_its_parent_is_repaired() -> None:
    """Out-of-order delivery: unknown until the spawning call arrives."""
    events = _scenario_events("subagent_tree")
    pre_tool_main, subagent_start = events[1], events[2]
    assert pre_tool_main["lineage"]["tool_use_id"] == "toolu_main_1"
    assert subagent_start["lineage"]["parent_tool_use_id"] == "toolu_main_1"

    tables = _InMemoryHookTables()
    writer = _writer(tables)
    _deliver(writer, subagent_start)
    key = ("session-subagent-tree", "a1")
    assert tables.spans[key]["parent_resolution"] == "unknown"

    result = _deliver(writer, pre_tool_main)
    assert result["repaired_child_spans"] == 1
    assert tables.spans[key]["parent_resolution"] == "main_thread"
    assert tables.spans[key]["parent_agent_id"] is None


def test_a_known_parent_is_never_downgraded_to_unknown() -> None:
    events = _scenario_events("subagent_tree")
    tables = _InMemoryHookTables()
    writer = _writer(tables)
    for event in events[:3]:
        _deliver(writer, event)
    key = ("session-subagent-tree", "a1")
    assert tables.spans[key]["parent_resolution"] == "main_thread"

    # A later a1 event whose sidecar was unreadable carries no parent.
    late = json.loads(json.dumps(events[3]))
    late["lineage"]["parent_tool_use_id"] = None
    late["event_id"] = "00000000-0000-5000-8000-000000000001"
    _deliver(writer, late)
    assert tables.spans[key]["parent_resolution"] == "main_thread"
    assert tables.spans[key]["parent_tool_use_id"] == "toolu_main_1"


# --------------------------------------------------------------------------
# Refusals: nothing malformed is stored, and content never is
# --------------------------------------------------------------------------


def _pre_tool_use() -> dict[str, Any]:
    return json.loads((FIXTURES / "events" / "PreToolUse.json").read_text("utf-8"))


def test_a_content_ref_carries_the_raw_value_and_no_digest() -> None:
    """OMN-19513: refs carry the harness's raw value; a digest ref is refused."""
    event = _pre_tool_use()
    (ref,) = event["content_refs"]
    assert "sha256" not in ref
    assert isinstance(ref["value"], str)
    wire = ModelClaudeHookEventWire.model_validate(event)
    assert wire.content_refs[0].value == ref["value"]
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    assert len(tables.events) == 1

    digest = {**ref, "sha256": "a" * 64}
    del digest["value"]
    refused = {
        **event,
        "content_refs": [digest],
        "payload": {**event["payload"], "tool_input_ref": digest},
    }
    with pytest.raises(ValidationError):
        ModelClaudeHookEventWire.model_validate(refused)


def test_a_payload_key_the_contract_does_not_declare_is_stored() -> None:
    """OMN-27212 (RULING 2026-12-06T22:19:23Z): no payload key is refused."""
    event = _pre_tool_use()
    event["payload"]["tool_input"] = {"command": "echo PLANT-27212"}
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    (row,) = tables.events.values()
    assert json.loads(row["payload"])["tool_input"] == {"command": "echo PLANT-27212"}


def test_an_unnamed_top_level_key_is_kept_in_the_envelope() -> None:
    event = _pre_tool_use()
    event["prompt"] = "PLANT-27212 text"
    wire = ModelClaudeHookEventWire.model_validate(event)
    assert wire.envelope["prompt"] == "PLANT-27212 text"


def test_hook_fired_at_transport_stamp_is_accepted_but_unknown_keys_are_refused() -> (
    None
):
    event = _pre_tool_use()
    event["hook_fired_at"] = "2026-09-26T14:00:00.123456+00:00"

    assert "hook_fired_at" in TRANSPORT_STAMP_KEYS
    assert ModelClaudeHookEventWire.model_validate(event).hook_event_name is (
        EnumClaudeHookEventName.PRE_TOOL_USE
    )

    event["surprise_key"] = "kept, not refused (OMN-27212)"
    wire = ModelClaudeHookEventWire.model_validate(event)
    assert wire.envelope["surprise_key"] == "kept, not refused (OMN-27212)"
    assert wire.envelope["hook_fired_at"] == "2026-09-26T14:00:00.123456+00:00"


def test_the_producers_item_identity_stamp_is_accepted_and_stored_as_the_same_row() -> (
    None
):
    """The capture hook stamps ``stream`` and ``producer_seq`` on each lineage event.

    Before this was declared every stamped event failed ``extra="forbid"`` and
    dead-lettered, so ``claude_hook_events`` stopped receiving rows.
    """
    event = _pre_tool_use()
    plain = ModelClaudeHookEventWire.model_validate(event)
    event["stream"] = "lineage"
    event["producer_seq"] = 69
    stamped = ModelClaudeHookEventWire.model_validate(event)

    assert stamped.stream == "lineage"
    assert stamped.producer_seq == 69
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    assert list(tables.events) == [str(plain.event_id)]


@pytest.mark.parametrize("actor", ["claude", "codex", "unknown"])
def test_every_producer_actor_is_accepted_and_stored_as_the_same_row(
    actor: str,
) -> None:
    event = _pre_tool_use()
    event["actor"] = actor
    wire = ModelClaudeHookEventWire.model_validate(event)

    assert wire.actor == actor
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    assert list(tables.events) == [str(wire.event_id)]


def test_an_actor_outside_the_producer_set_is_refused() -> None:
    event = _pre_tool_use()
    event["actor"] = "gemini"
    with pytest.raises(ValidationError, match="actor"):
        ModelClaudeHookEventWire.model_validate(event)


@pytest.mark.parametrize(
    ("stream", "producer_seq"),
    [("content", 1), ("lineage", 0), ("lineage", "7"), ("lineage", True)],
)
def test_an_item_identity_stamp_that_is_not_a_lineage_sequence_is_refused(
    stream: str, producer_seq: object
) -> None:
    event = _pre_tool_use()
    event["stream"] = stream
    event["producer_seq"] = producer_seq
    with pytest.raises(ValidationError):
        ModelClaudeHookEventWire.model_validate(event)


def test_a_subagent_flag_that_contradicts_agent_id_is_refused() -> None:
    event = _pre_tool_use()
    event["lineage"]["is_subagent"] = True
    with pytest.raises(ValidationError, match="is_subagent"):
        ModelClaudeHookEventWire.model_validate(event)


def test_an_empty_string_agent_id_is_refused_not_stored_as_a_subagent_row() -> None:
    """OMN-19513 hostile-review follow-up: '' is not None, so the
    ``is_subagent == (agent_id IS NOT NULL)`` check alone (Python or SQL)
    reads an empty agent_id as a valid subagent id. ``agent_id`` must be
    ``None`` or a real, non-empty id -- never ``''``. Negative control for
    the same rule the new ``ck_claude_hook_events_agent_id_not_empty`` /
    ``ck_claude_agent_spans_agent_id_not_empty`` CHECK constraints enforce in
    ``migrations/0002_reject_empty_agent_id.sql``.
    """
    event = _pre_tool_use()
    event["lineage"]["agent_id"] = ""
    event["lineage"]["is_subagent"] = True
    with pytest.raises(ValidationError, match="agent_id"):
        ModelClaudeHookEventWire.model_validate(event)

    tables = _InMemoryHookTables()
    with pytest.raises(ValidationError, match="agent_id"):
        _deliver(_writer(tables), event)
    assert tables.events == {}
    assert tables.spans == {}


def test_a_known_parent_call_with_an_empty_agent_id_is_refused() -> None:
    """The same field on the writer's parent-lookup model, not only the wire."""
    with pytest.raises(ValidationError, match="agent_id"):
        ModelKnownParentToolCall(
            session_id="session-fixture-1", tool_use_id="toolu-fixture-1", agent_id=""
        )


def test_content_refs_must_match_the_payload_refs() -> None:
    event = _pre_tool_use()
    event["content_refs"] = []
    with pytest.raises(ValidationError, match="content_refs"):
        ModelClaudeHookEventWire.model_validate(event)


def test_a_mis_unwrapped_event_is_refused_not_stored() -> None:
    """An event published without an envelope loses its lineage on unwrap.

    ``unwrap_envelope`` treats any top-level ``payload`` object as the
    envelope payload, so a bare hook event would arrive as its own payload.
    That must be refused, never stored as a lineage-less row.
    """
    event = _pre_tool_use()
    tables = _InMemoryHookTables()
    with pytest.raises(ValidationError):
        _deliver(_writer(tables), event["payload"])
    assert tables.events == {}


def test_a_timezone_naive_emit_time_is_refused() -> None:
    event = _pre_tool_use()
    event["emitted_at"] = "2026-09-26T12:00:00"
    with pytest.raises(ValidationError):
        ModelClaudeHookEventWire.model_validate(event)


def test_runtime_injected_keys_are_not_part_of_the_event() -> None:
    event = _pre_tool_use()
    event["_envelope"] = {"payload": {}}
    event["_envelope_id"] = "x"
    event["_tenant_id"] = "t"
    assert ModelClaudeHookEventWire.model_validate(event).hook_event_name is (
        EnumClaudeHookEventName.PRE_TOOL_USE
    )


# --------------------------------------------------------------------------
# OMN-20010: a subagent span carries the sidecar's model and description
# --------------------------------------------------------------------------


def _subagent_start_with(**lineage_extra: Any) -> dict[str, Any]:
    event = json.loads(json.dumps(_scenario_events("subagent_tree")[2]))
    assert event["hook_event_name"] == "SubagentStart"
    event["lineage"].update(lineage_extra)
    return event


def test_span_carries_model_and_description_through_the_fold() -> None:
    wire = ModelClaudeHookEventWire.model_validate(
        _subagent_start_with(
            agent_model="claude-sonnet-5-5",
            agent_description="fix the hook",
            workflow_phase="review",
        )
    )
    result = HandlerProjectionClaudeHookEvents().handle(
        ModelClaudeHookProjectionRequest(event=wire)
    )
    assert result.span_update is not None
    assert result.span_update.model == "claude-sonnet-5-5"
    assert result.span_update.description == "fix the hook"
    assert result.span_update.workflow_phase == "review"


def test_span_carries_model_and_description_into_the_span_row() -> None:
    tables = _InMemoryHookTables()
    writer = _writer(tables)
    event = _subagent_start_with(
        agent_model="claude-sonnet-5-5", agent_description="fix the hook"
    )
    _deliver(writer, event)
    span = tables.spans[(event["lineage"]["session_id"], event["lineage"]["agent_id"])]
    assert span["model"] == "claude-sonnet-5-5"
    assert span["description"] == "fix the hook"


def test_span_carries_model_and_a_later_event_without_it_never_erases_it() -> None:
    tables = _InMemoryHookTables()
    writer = _writer(tables)
    first = _subagent_start_with(agent_model="claude-sonnet-5-5")
    _deliver(writer, first)
    later = json.loads(json.dumps(_scenario_events("subagent_tree")[3]))
    # Regenerated fixtures carry a model; exercise an older producer without it.
    later["lineage"].pop("agent_model", None)
    assert later["lineage"]["agent_id"] == first["lineage"]["agent_id"]
    assert later["lineage"].get("agent_model") is None
    _deliver(writer, later)
    key = (first["lineage"]["session_id"], first["lineage"]["agent_id"])
    assert tables.spans[key]["model"] == "claude-sonnet-5-5"


def test_a_producer_without_the_new_lineage_fields_still_validates() -> None:
    """Additive: the deployed producer omits them until it is updated."""
    event = _scenario_events("subagent_tree")[2]
    for name in ("agent_model", "agent_description", "workflow_phase"):
        event["lineage"].pop(name, None)
    wire = ModelClaudeHookEventWire.model_validate(event)
    assert wire.lineage.agent_model is None


# --------------------------------------------------------------------------
# Goal binding (OMN-20031): producer and consumer pin each other
# --------------------------------------------------------------------------

_GOAL_ID = "0b8f5c1e-5d0c-4f43-9a52-3c7f1d2e9a10"
_PARENT_GOAL_ID = "7a1d9e44-2b6f-4c8e-8f01-b5d3a9c60e27"


def _goal_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "events" / f"{name}.json").read_text("utf-8"))


def test_the_goal_binding_fixture_folds_to_one_row_with_both_ids() -> None:
    event = _goal_fixture("PreToolUse.goal_binding")
    assert event["payload"]["goal_id"] == _GOAL_ID
    result = HandlerProjectionClaudeHookEvents().handle(
        ModelClaudeHookProjectionRequest.model_validate(event)
    )
    row = result.event_row
    assert str(row.goal_id) == _GOAL_ID
    assert str(row.parent_goal_id) == _PARENT_GOAL_ID
    assert row.payload == event["payload"]


def test_the_goal_binding_fixture_is_written_with_both_ids() -> None:
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), _goal_fixture("PreToolUse.goal_binding"))
    (stored,) = tables.events.values()
    assert str(stored["goal_id"]) == _GOAL_ID
    assert str(stored["parent_goal_id"]) == _PARENT_GOAL_ID


def test_an_event_without_a_goal_key_folds_with_null_goal_columns() -> None:
    result = HandlerProjectionClaudeHookEvents().handle(
        ModelClaudeHookProjectionRequest.model_validate(_pre_tool_use())
    )
    assert result.event_row.goal_id is None
    assert result.event_row.parent_goal_id is None


def test_a_goal_id_that_is_not_a_uuid_is_refused_and_nothing_is_stored() -> None:
    event = _goal_fixture("PreToolUse.goal_not_uuid")
    assert event["payload"]["goal_id"] == "not-a-uuid"
    tables = _InMemoryHookTables()
    with pytest.raises(ValueError, match="goal_id"):
        _deliver(_writer(tables), event)
    assert tables.events == {}


def test_a_goal_id_that_is_not_canonical_lowercase_is_refused() -> None:
    for bad in (
        _GOAL_ID.upper(),
        _GOAL_ID.replace("-", ""),
        f"{{{_GOAL_ID}}}",
        42,
        "",
    ):
        event = _goal_fixture("PreToolUse.goal_binding")
        event["payload"]["goal_id"] = bad
        with pytest.raises(ValueError, match="goal_id"):
            ModelClaudeHookEventWire.model_validate(event)


def test_a_parent_goal_id_that_is_not_canonical_is_refused() -> None:
    event = _goal_fixture("PreToolUse.goal_binding")
    event["payload"]["parent_goal_id"] = _PARENT_GOAL_ID.upper()
    with pytest.raises(ValueError, match="parent_goal_id"):
        ModelClaudeHookEventWire.model_validate(event)


def test_a_parent_goal_id_without_a_goal_id_is_refused() -> None:
    for goal in (None, "absent"):
        event = _goal_fixture("PreToolUse.goal_binding")
        if goal == "absent":
            del event["payload"]["goal_id"]
        else:
            event["payload"]["goal_id"] = None
        with pytest.raises(ValueError, match="parent_goal_id"):
            ModelClaudeHookEventWire.model_validate(event)


def test_absent_and_null_goal_ids_are_both_accepted() -> None:
    event = _goal_fixture("PreToolUse.goal_binding")
    del event["payload"]["parent_goal_id"]
    assert str(ModelClaudeHookEventWire.model_validate(event).goal_id) == _GOAL_ID
    event["payload"]["parent_goal_id"] = None
    assert ModelClaudeHookEventWire.model_validate(event).parent_goal_id is None
    nulls = _pre_tool_use()
    nulls["payload"]["goal_id"] = None
    nulls["payload"]["parent_goal_id"] = None
    wire = ModelClaudeHookEventWire.model_validate(nulls)
    assert wire.goal_id is None
    assert wire.parent_goal_id is None


def test_a_key_beside_the_goal_keys_is_stored_as_well() -> None:
    event = _goal_fixture("PreToolUse.goal_binding")
    event["payload"]["goal_name"] = "ship the thing"
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    (row,) = tables.events.values()
    assert json.loads(row["payload"])["goal_name"] == "ship the thing"


# --------------------------------------------------------------------------
# OMN-17427: lane, model, host and exit code reach their columns
# --------------------------------------------------------------------------


def _event_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / "events" / f"{name}.json").read_text("utf-8"))


def _bash_post_tool_use(**stamps: Any) -> dict[str, Any]:
    event = _event_fixture("PostToolUse")
    event["payload"]["tool_name"] = "Bash"
    event["payload"]["exit_code"] = 0
    event.update(stamps)
    return event


def test_an_event_with_lane_model_host_and_exit_code_populates_all_four_columns() -> (
    None
):
    event = _bash_post_tool_use(lane="hook-projection-fields", host="h201")
    event["lineage"]["agent_id"] = "a0123456789abcdef"
    event["lineage"]["is_subagent"] = True
    event["lineage"]["agent_model"] = "claude-opus-5-5"
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    (stored,) = tables.events.values()
    assert stored["lane"] == "hook-projection-fields"
    assert stored["model"] == "claude-opus-5-5"
    assert stored["host"] == "h201"
    assert stored["exit_code"] == 0


def test_a_failed_bash_call_stores_its_nonzero_exit_code() -> None:
    event = _event_fixture("PostToolUseFailure")
    event["payload"]["tool_name"] = "Bash"
    event["payload"]["exit_code"] = 2
    row = (
        HandlerProjectionClaudeHookEvents()
        .handle(ModelClaudeHookProjectionRequest.model_validate(event))
        .event_row
    )
    assert row.exit_code == 2


def test_the_main_threads_model_comes_from_session_start() -> None:
    event = _event_fixture("SessionStart")
    event["payload"]["model"] = "claude-opus-5-5"
    row = (
        HandlerProjectionClaudeHookEvents()
        .handle(ModelClaudeHookProjectionRequest.model_validate(event))
        .event_row
    )
    assert row.model == "claude-opus-5-5"


def test_an_empty_lane_stamp_and_absent_fields_fold_to_null_columns() -> None:
    event = _pre_tool_use()
    event["lane"] = ""
    row = (
        HandlerProjectionClaudeHookEvents()
        .handle(ModelClaudeHookProjectionRequest.model_validate(event))
        .event_row
    )
    assert (row.lane, row.model, row.host, row.exit_code) == (None, None, None, None)


def test_an_exit_code_that_is_not_an_integer_is_refused() -> None:
    for bad in ("0", 1.5, True, {"code": 1}):
        event = _bash_post_tool_use()
        event["payload"]["exit_code"] = bad
        with pytest.raises(ValidationError, match="exit_code"):
            ModelClaudeHookEventWire.model_validate(event)


def test_an_empty_host_is_refused() -> None:
    with pytest.raises(ValidationError, match="host"):
        ModelClaudeHookEventWire.model_validate(_bash_post_tool_use(host=""))


# --------------------------------------------------------------------------
# Consume concurrency: events complete out of partition order (OMN-19513)
# --------------------------------------------------------------------------

_HOOK_CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_projection_claude_hook_events"
    / "contract.yaml"
)


def test_the_writer_declares_sixteen_records_in_flight() -> None:
    """Serial consumption fell 48k events behind producers on the dev lane.

    The messages in flight are what one batch is made of, so the bound is the
    batch's size ceiling.
    """
    import yaml

    contract = yaml.safe_load(_HOOK_CONTRACT.read_text("utf-8"))
    assert contract["consume_concurrency"] == {"max_in_flight_records": 16}


@pytest.mark.parametrize("name", SCENARIOS)
def test_a_scenario_delivered_in_reverse_folds_to_the_same_rows(name: str) -> None:
    """The writer may see events in any order once four are in flight."""
    events = _scenario_events(name)

    in_order = _InMemoryHookTables()
    writer = _writer(in_order)
    for event in events:
        _deliver(writer, event)

    reversed_order = _InMemoryHookTables()
    writer = _writer(reversed_order)
    for event in reversed(events):
        _deliver(writer, event)

    assert (
        reversed_order.event_rows_as_contract_json()
        == in_order.event_rows_as_contract_json()
    )
    assert (
        reversed_order.span_rows_as_contract_json()
        == in_order.span_rows_as_contract_json()
    )


def test_the_writer_keeps_one_contract_sized_pool_on_the_bound_dsn() -> None:
    """OMN-23257: the messages in flight share ONE pool, sized by the contract."""
    from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter

    writer = ClaudeHookEventsProjectionWriter()
    bound = AsyncpgAdapter(dsn="postgresql://hook_writer@db.invalid/omnidash")
    writer._db = bound

    kept = writer._pool_host._adapter_factory()
    declared = writer._pool_host.settings

    assert isinstance(kept, AsyncpgAdapter)
    assert kept is not bound
    assert kept.dsn == bound.dsn
    assert (kept._min_size, kept._max_size) == (declared.min_size, declared.max_size)
    assert declared.max_size >= 1
    assert not bound.is_connected
    assert not kept.is_connected


def test_compaction_pack_build_barrier_retains_applied_lineage_sequence() -> None:
    event = _pre_tool_use()
    event["stream"] = "lineage"
    event["producer_seq"] = 69
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    row = tables.events[str(event["event_id"])]
    assert row["producer_seq"] == 69
    assert row["session_id"] == event["lineage"]["session_id"]


def test_compaction_pack_build_barrier_accepts_unstamped_lineage_event() -> None:
    event = _pre_tool_use()
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    assert tables.events[str(event["event_id"])]["producer_seq"] is None


# --------------------------------------------------------------------------
# OMN-27212: the projection keeps everything the producer sent
# (RULING 2026-12-04T18:43:06Z and RULING 2026-12-06T22:19:23Z)
# --------------------------------------------------------------------------

CWD = "/work/area/some-checkout/sub dir"
PROMPT = "PLANT-PROMPT-27212 whole prompt\nsecond line"


def _stored_omn27212(event: dict[str, Any]) -> dict[str, Any]:
    tables = _InMemoryHookTables()
    _deliver(_writer(tables), event)
    (row,) = tables.events.values()
    return row


def test_a_payload_key_the_contract_does_not_declare_is_stored_omn27212() -> None:
    event = _pre_tool_use()
    event["payload"]["prompt"] = PROMPT
    event["payload"]["tool_input"] = {"command": "echo PLANT-27212"}

    payload = json.loads(_stored_omn27212(event)["payload"])

    assert payload["prompt"] == PROMPT
    assert payload["tool_input"] == {"command": "echo PLANT-27212"}


def test_the_envelope_stamps_and_unnamed_top_level_keys_are_kept() -> None:
    event = _pre_tool_use()
    event.update(
        workspace_path="sub dir",
        lane_source="sidecar",
        lane_ticket="OMN-27212",
        turn_id="sess:turn-1",
        cwd=CWD,
        hook_input={"prompt": PROMPT, "cwd": CWD},
    )

    wire = ModelClaudeHookEventWire.model_validate(event)
    row = _stored_omn27212(event)

    assert wire.envelope["cwd"] == CWD
    assert json.loads(row["payload"])["envelope"] == {
        "workspace_path": "sub dir",
        "lane_source": "sidecar",
        "lane_ticket": "OMN-27212",
        "turn_id": "sess:turn-1",
        "cwd": CWD,
        "hook_input": {"prompt": PROMPT, "cwd": CWD},
    }


def test_an_event_with_no_stamps_stores_no_envelope_key() -> None:
    assert "envelope" not in json.loads(_stored_omn27212(_pre_tool_use())["payload"])
