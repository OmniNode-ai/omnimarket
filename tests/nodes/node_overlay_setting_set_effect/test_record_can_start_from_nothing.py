# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every declared overlay must be writable through the setter starting with no record."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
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
    changed = {**document, "max_text_bytes": document["max_text_bytes"] + 1}
    updated = write("max_text_bytes", changed["max_text_bytes"], first["revision"])
    assert updated.exit_code == 0, updated.output
    second = read()
    assert second == {"revision": 2, "value": changed}
    stale = write("enabled", False, first["revision"], actor="second-writer")
    assert stale.exit_code == runtime.EXIT_REVISION_MOVED
    assert "SettingBaseRevisionStaleError" in stale.output
    assert read() == second
    disabled = write("enabled", False, second["revision"])
    assert disabled.exit_code == 0, disabled.output
    assert read() == {"revision": 3, "value": {**changed, "enabled": False}}
    assert len(bus.on(SET_TOPIC)) == len(bus.on(AUDIT_TOPIC)) == 3
