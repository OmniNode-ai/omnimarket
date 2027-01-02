# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every declared overlay must be writable through the setter starting with no record."""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.node_overlay_reader import NodeOverlayNotFoundError
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.store_bus_to_end import (
    OverlayStoreEndNotReachedError,
)
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import (
    ModelOverlayStoreLoadOverlay,
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    ModelStartLookSettings,
)
from omnimarket.nodes.node_overlay_setting_set_effect import (
    runtime_overlay_setting_set as runtime,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    HandlerOverlaySettingSet,
    OverlaySettingSetRefusedError,
    _document_model,
    load_settable_settings,
    record_from_source_file,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_settable_setting import (
    ModelSettableSetting,
)
from tests.nodes.node_overlay_setting_set_effect.first_record_examples import example
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    NOW,
    build,
    contract,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    AUDIT_TOPIC,
    SET_TOPIC,
    Loopback,
)

pytestmark = pytest.mark.unit

_CONTRACT = contract()
_ROWS: dict[str, list[ModelSettableSetting]] = defaultdict(list)
for _row in load_settable_settings(_CONTRACT):
    _ROWS[_row.overlay_id].append(_row)


def _request(
    row: ModelSettableSetting, tmp_path: Path
) -> ModelOverlaySettingSetRequest:
    schema = _document_model(row).model_json_schema()
    value = example(
        schema, None if row.whole_document or row.key == "document" else row.path
    )
    if row.source_file_keys:
        source = tmp_path / "source.json"
        source.write_text(json.dumps({k: value[k] for k in row.source_file_keys}))
        value = record_from_source_file(row, source)
    return ModelOverlaySettingSetRequest(
        overlay_id=row.overlay_id,
        key=re.sub(r"\{\w+\}", "example", row.key),
        value=value,
        actor=ACTOR,
    )


async def _write(order: tuple[ModelOverlaySettingSetRequest, ...]) -> dict[str, Any]:
    """Replay one candidate prefix from empty memory, never from a seeded snapshot."""
    loop = Loopback()
    overlay_id = order[0].overlay_id
    config = _CONTRACT["config"]
    handler = HandlerOverlaySettingSet(
        reader=loop,
        bus=loop,
        replies=loop,
        settings=_ROWS[overlay_id],
        loaded_topic=SET_TOPIC,
        audit_topic=AUDIT_TOPIC,
        clock=lambda: NOW,
        max_live_age_s=config["max_live_age_s"],
        reply_timeout_s=config["reply_timeout_s"],
        max_attempts=config["max_attempts"],
    )
    for request in order:
        await handler.handle(request)
    record = await loop.store.read_current(overlay_id)
    assert record is not None
    assert record["revision"] == len(order)
    assert len(loop.delivered) == len(order)
    return record["document"]


async def _try_keys(
    remaining: tuple[ModelOverlaySettingSetRequest, ...],
    refusals: dict[str, str],
    prefix: tuple[ModelOverlaySettingSetRequest, ...] = (),
) -> dict[str, Any] | None:
    """Only extend accepted prefixes. A later key may supply a missing parent."""
    for index, request in enumerate(remaining):
        order = (*prefix, request)
        try:
            document = await _write(order)
        except OverlaySettingSetRefusedError as error:
            refusals[request.key] = str(error)
            continue
        if len(remaining) == 1:
            return document
        rest = remaining[:index] + remaining[index + 1 :]
        result = await _try_keys(rest, refusals, order)
        if result is not None:
            return result
    return None


@pytest.mark.parametrize("overlay_id", sorted(_ROWS))
async def test_record_can_start_from_nothing(overlay_id: str, tmp_path: Path) -> None:
    rows = _ROWS[overlay_id]
    assert len({r.document_model for r in rows}) == 1
    model = _document_model(rows[0])
    refusals = {}
    for row in rows:
        if row.whole_document:
            request = _request(row, tmp_path)
            try:
                stored = await _write((request,))
            except OverlaySettingSetRefusedError as error:
                refusals[row.key] = str(error)
                continue
            assert stored == request.value
            model.model_validate(stored)
            return
    keys = tuple(_request(row, tmp_path) for row in rows if not row.whole_document)
    stored = await _try_keys(keys, refusals)
    assert stored is not None, f"{overlay_id} cannot start from nothing: {refusals}"
    model.model_validate(stored)


def test_start_look_record_can_start_from_nothing_in_one_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    overlay = "lane_queue_start_look"
    handler, bus, loop = build(live={})
    runner = CliRunner()

    async def run_in_memory(request: ModelOverlaySettingSetRequest, *_: Any) -> Any:
        return await handler.handle(request)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime,
        "load_structured_overlay",
        lambda *_args, **_kwargs: ModelOverlayStoreLoadOverlay(
            bus="inmemory", loaded_by=ACTOR
        ),
    )
    monkeypatch.setattr(runtime, "_run", run_in_memory)

    def write(
        key: str, value: Any, revision: int | None = None, actor: str = ACTOR
    ) -> Result:
        args = ["set", overlay, key, json.dumps(value), "--actor", actor]
        if revision is not None:
            args.extend(["--expect-revision", str(revision)])
        return runner.invoke(settings_group, args, obj={"table": loop.store})

    def read() -> dict[str, Any]:
        result = runner.invoke(
            settings_group,
            ["get", overlay, "document", "--with-revision"],
            obj={"table": loop.store},
        )
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    document = example(ModelStartLookSettings.model_json_schema())
    created = write("document", document)
    assert created.exit_code == 0, created.output
    assert len(bus.on(SET_TOPIC)) == len(bus.on(AUDIT_TOPIC)) == 1
    whole = [r for r in _ROWS[overlay] if r.whole_document]
    assert [(r.key, r.path, r.first_document) for r in whole] == [
        ("document", "document", {})
    ]
    first = read()
    assert first == {"revision": 1, "value": document}
    assert document["enabled"] is True
    for name in ("max_look_milliseconds", "max_rows_file_bytes"):
        document = {**document, name: document[name] + 1}
        revision = read()["revision"]
        result = write(name, document[name], revision)
        assert result.exit_code == 0, result.output
        assert read() == {"revision": revision + 1, "value": document}
    first = read()
    changed = {**document, "max_text_bytes": document["max_text_bytes"] + 1}
    updated = write("max_text_bytes", changed["max_text_bytes"], first["revision"])
    assert updated.exit_code == 0, updated.output
    second = read()
    assert second == {"revision": 4, "value": changed}
    stale = write("enabled", False, first["revision"], actor="second-writer")
    assert stale.exit_code == runtime.EXIT_REVISION_MOVED
    assert "SettingBaseRevisionStaleError" in stale.output
    assert read() == second
    disabled = write("enabled", False, second["revision"])
    assert disabled.exit_code == 0, disabled.output
    assert read() == {"revision": 5, "value": {**changed, "enabled": False}}
    assert len(bus.on(SET_TOPIC)) == len(bus.on(AUDIT_TOPIC)) == 5


# A whole row that only begins a record: with a record there it would drop every entry it does not name.
_ONLY_BEGINS = frozenset(
    {
        "declared_settings",
        "goal_scope",
        "goal_scope_ticket_rule",
        "lab_hosts",
        "lane_queue_start_look",
        "node_build_delegation_checks",
        "node_dev_roll_window_gate_effect",
        "node_factory_floor_publish_effect",
        "node_floor_fill_orchestrator",
        "node_github_repo_write_effect",
        "node_host_reading_effect",
        "node_job_log_filler_effect",
        "node_lane_result_sweep_effect",
        "node_lane_work_orchestrator",
        "node_private_hosted_minutes_watch_effect",
        "node_secret_reading_effect",
        "runtime_contract_hotload",
    }
)


def _whole(overlay_id: str) -> ModelSettableSetting:
    (row,) = [r for r in _ROWS[overlay_id] if r.whole_document]
    return row


def _key_names(overlay_id: str) -> list[str]:
    return [r.key for r in _ROWS[overlay_id] if not r.whole_document]


async def _seed(loop: Loopback, overlay_id: str, document: dict[str, Any]) -> None:
    """Put a record in the store through the projection, as a load does."""
    await loop.seed(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref=f"{overlay_id}@seed",
            loaded_by="loader",
            loaded_at=LIVE_LOADED_AT,
        ).model_dump(mode="json", exclude={"operator_paths", "revision"})
    )


def _existing(overlay_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    schema = _document_model(_whole(overlay_id)).model_json_schema()
    return {**example(schema), **entry}


_HELD: dict[str, dict[str, Any]] = {
    "goal_scope": {"paused_prs": ["example#1"]},
    "lab_hosts": {
        "hosts": [
            {"name": "example", "target": "example"},
            {"name": "h1", "target": "h1"},
        ]
    },
    "runtime_contract_hotload": {
        "lanes": {
            "lane-a": {
                "enabled": True,
                "mode": "full_load",
                "allowed_environments": ["stage"],
            }
        }
    },
    "declared_settings": {"declared_build_args": []},
}


def _command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, handler: HandlerOverlaySettingSet
) -> None:
    """The real settings command down to the handler; only the bus is the in-memory one."""

    async def run_in_memory(request: ModelOverlaySettingSetRequest, *_: Any) -> Any:
        return await handler.handle(request)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        runtime,
        "load_structured_overlay",
        lambda *_args, **_kwargs: ModelOverlayStoreLoadOverlay(
            bus="inmemory", loaded_by=ACTOR
        ),
    )
    monkeypatch.setattr(runtime, "_run", run_in_memory)


@pytest.mark.parametrize("overlay_id", sorted(_HELD))
def test_record_can_start_from_nothing_but_never_replaces_one(
    overlay_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler, bus, loop = build(live={})
    _command(monkeypatch, tmp_path, handler)
    held = _existing(overlay_id, _HELD[overlay_id])
    asyncio.run(_seed(loop, overlay_id, held))
    new = example(_document_model(_whole(overlay_id)).model_json_schema())
    assert new != held
    before = asyncio.run(loop.store.read_current(overlay_id))
    assert before is not None

    result = CliRunner().invoke(
        settings_group,
        ["set", overlay_id, "document", json.dumps(new), "--actor", ACTOR],
        obj={"table": loop.store},
    )

    assert asyncio.run(loop.store.read_current(overlay_id)) == before, "record changed"
    assert bus.on(SET_TOPIC) == bus.on(AUDIT_TOPIC) == [], "something was published"
    assert result.exit_code == runtime.EXIT_REFUSED, result.output
    assert "SettingRecordPresentError" in result.output
    for key in _key_names(overlay_id):
        assert key in result.output, f"the refusal does not name {key}"


def test_record_can_start_from_nothing_rows_that_only_begin_are_the_new_ones() -> None:
    declared = {
        row.overlay_id for rows in _ROWS.values() for row in rows if row.begins_record
    }
    assert declared == _ONLY_BEGINS
    for overlay_id in _ONLY_BEGINS:
        row = _whole(overlay_id)
        assert row.begins_record, overlay_id
        assert _key_names(overlay_id), f"{overlay_id} has no key row to edit with"


@pytest.mark.parametrize("overlay_id", sorted(_ONLY_BEGINS))
async def test_record_can_start_from_nothing_exactly_once(
    overlay_id: str, tmp_path: Path
) -> None:
    handler, bus, loop = build(live={})
    request = _request(_whole(overlay_id), tmp_path)
    await handler.handle(request)
    before = await loop.store.read_current(overlay_id)
    assert before is not None
    assert before["revision"] == 1
    for again in (
        request,
        request.model_copy(update={"expected_revision": 1}),
        request.model_copy(update={"expected_digest": before["digest"]}),
    ):
        with pytest.raises(OverlaySettingSetRefusedError) as refused:
            await handler.handle(again)
        assert type(refused.value).__name__ == "SettingRecordPresentError"
    assert await loop.store.read_current(overlay_id) == before
    assert len(bus.on(SET_TOPIC)) == 1


_OLD_WHOLE = sorted(
    (row.overlay_id, row.key)
    for rows in _ROWS.values()
    for row in rows
    if row.whole_document and row.overlay_id not in _ONLY_BEGINS
)


@pytest.mark.parametrize(("overlay_id", "key"), _OLD_WHOLE)
async def test_record_can_start_from_nothing_leaves_older_whole_rows_replacing(
    overlay_id: str, key: str, tmp_path: Path
) -> None:
    handler, _, loop = build(live={})
    (row,) = [r for r in _ROWS[overlay_id] if r.key == key]
    request = _request(row, tmp_path)
    await _seed(loop, overlay_id, {**request.value, "left_out": "x"})
    await handler.handle(request)
    record = await loop.store.read_current(overlay_id)
    assert record is not None
    assert record["document"] == request.value


async def test_record_can_start_from_nothing_not_from_a_cleared_record(
    tmp_path: Path,
) -> None:
    """Removals leave a record, never none: the setting's readers see it, so the setter does too."""
    overlay_id = "goal_scope"
    model = _document_model(_whole(overlay_id))
    handler, bus, loop = build(live={})
    # load_store_setting reads in its own loop, so it runs off this one.
    with pytest.raises(NodeOverlayNotFoundError):
        await asyncio.to_thread(
            load_store_setting, overlay_id, model, {}, store=loop.store
        )
    await _seed(loop, overlay_id, {"in_scope_prs": [], "paused_prs": ["example#1"]})

    def remove(key: str) -> ModelOverlaySettingSetRequest:
        return ModelOverlaySettingSetRequest(
            overlay_id=overlay_id, key=key, remove=True, actor=ACTOR
        )

    await handler.handle(remove("paused_prs"))
    with pytest.raises(OverlaySettingSetRefusedError, match="never empty"):
        await handler.handle(remove("in_scope_prs"))
    cleared = await loop.store.read_current(overlay_id)
    assert cleared is not None
    assert cleared["document"] == {"in_scope_prs": []}
    await asyncio.to_thread(load_store_setting, overlay_id, model, {}, store=loop.store)
    with pytest.raises(OverlaySettingSetRefusedError, match="only begins a record"):
        await handler.handle(_request(_whole(overlay_id), tmp_path))
    assert await loop.store.read_current(overlay_id) == cleared
    assert len(bus.on(SET_TOPIC)) == 1


async def test_record_can_start_from_nothing_once_when_two_start_together(
    tmp_path: Path,
) -> None:
    loop = Loopback(gate_first_reads=2)
    handler = loop.handler()
    overlay_id = "node_lane_work_orchestrator"
    first = _request(_whole(overlay_id), tmp_path)
    second = first.model_copy(update={"actor": "second-writer"})
    results = await asyncio.gather(
        handler.handle(first), handler.handle(second), return_exceptions=True
    )
    refused = [r for r in results if isinstance(r, BaseException)]
    assert [type(r).__name__ for r in refused] == ["SettingRecordPresentError"]
    record = await loop.store.read_current(overlay_id)
    assert record is not None
    assert record["revision"] == 1


async def test_record_can_start_from_nothing_not_over_an_unread_store(
    tmp_path: Path,
) -> None:
    overlay_id = "goal_scope"
    loop = Loopback()
    held = _existing(overlay_id, _HELD[overlay_id])
    await _seed(loop, overlay_id, held)
    before = await loop.store.read_current(overlay_id)

    async def unread(_overlay_id: str) -> None:
        raise OverlayStoreEndNotReachedError("not read to its end")

    loop.read_current = unread  # stands in for a broker that does not answer
    with pytest.raises(
        (OverlayStoreEndNotReachedError, OverlaySettingSetRefusedError)
    ) as raised:
        await loop.handler().handle(_request(_whole(overlay_id), tmp_path))
    assert type(raised.value) is OverlayStoreEndNotReachedError, "read as absent"
    assert loop.delivered == [], "a write left over an unread store"

    async def missed(_overlay_id: str) -> None:
        return None

    loop.read_current = missed
    with pytest.raises(OverlaySettingSetRefusedError):
        await loop.handler().handle(_request(_whole(overlay_id), tmp_path))
    assert await loop.store.read_current(overlay_id) == before
