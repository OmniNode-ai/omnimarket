# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The join and overlay drift records are declared settings of the set node (OMN-27592).

Exemplar followed: test_item_owner_dispatch_setting_omn25981.py (the contract row, a set over the loopback store, then a read by
the product's own reader). The loopback store is in memory, so a set here writes nothing outside the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

import omnimarket
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.nodes.node_join_j16_effect.overlay import (
    ModelJoinJ16Overlay,
)
from omnimarket.nodes.node_join_j16_effect.overlay import (
    load_overlay as load_j16,
)
from omnimarket.nodes.node_join_refusal_effect.overlay import (
    ModelJoinRefusalOverlay,
)
from omnimarket.nodes.node_join_refusal_effect.overlay import (
    load_overlay as load_refusal,
)
from omnimarket.nodes.node_overlay_drift_effect.overlay import (
    ModelOverlayDriftOverlay,
)
from omnimarket.nodes.node_overlay_drift_effect.overlay import (
    load_overlay as load_drift,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

MODELS: dict[str, str] = {
    "node_join_j16_effect": (
        f"omnimarket.nodes.node_join_j16_effect.overlay:{ModelJoinJ16Overlay.__name__}"
    ),
    "node_join_refusal_effect": (
        "omnimarket.nodes.node_join_refusal_effect.overlay:"
        f"{ModelJoinRefusalOverlay.__name__}"
    ),
    "node_overlay_drift_effect": (
        "omnimarket.nodes.node_overlay_drift_effect.overlay:"
        f"{ModelOverlayDriftOverlay.__name__}"
    ),
}

READERS: dict[str, Any] = {
    "node_join_j16_effect": load_j16,
    "node_join_refusal_effect": load_refusal,
    "node_overlay_drift_effect": load_drift,
}


def _document(overlay_id: str) -> dict[str, Any]:
    path = (
        Path(omnimarket.__file__).parent / "nodes" / overlay_id / "overlay.example.yaml"
    )
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _request(overlay_id: str, key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": key, "value": value, "actor": ACTOR}
    )


def _command_route() -> dict[str, Any]:
    return {
        "route": "command",
        "command_env": "EXAMPLE_LEDGER_READ_COMMAND",
        "timeout_seconds": 90,
        "row_limit": 100000,
    }


def _ledger_read(overlay_id: str, overlay: Any) -> Any:
    if overlay_id == "node_overlay_drift_effect":
        return overlay.upstream.ledger_read
    return overlay.ledger_read


@pytest.mark.parametrize("overlay_id", sorted(MODELS))
def test_join_and_drift_settings_are_declared_on_the_set_node(
    overlay_id: str,
) -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == overlay_id
    ]
    assert rows == [
        {
            "overlay_id": overlay_id,
            "loader_asserted": False,
            "key": "document",
            "path": "document",
            "document_model": MODELS[overlay_id],
            "first_document": {},
            "whole_document": True,
        }
    ]


@pytest.mark.parametrize("overlay_id", sorted(MODELS))
def test_join_and_drift_settings_are_declared_and_listed(
    overlay_id: str,
) -> None:
    _handler, _bus, loop = build({})
    listed = CliRunner().invoke(
        settings_group, ["list", "--overlay", overlay_id], obj={"table": loop}
    )
    assert listed.exit_code == 0, listed.output
    assert listed.output.splitlines() == [f"{overlay_id}\tdocument\t<unset>"]


@pytest.mark.parametrize("overlay_id", sorted(MODELS))
async def test_join_and_drift_settings_are_declared_and_a_stored_document_is_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, overlay_id: str
) -> None:
    handler, _bus, loop = build({})
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.resolve_declared_overlay_store",
        lambda *_a, **_k: loop,
    )
    document = _document(overlay_id)
    if overlay_id == "node_overlay_drift_effect":
        assert document["upstream"]["ledger_read"]["route"] == "file"
        document["upstream"]["ledger_read"] = _command_route()
    else:
        assert document["ledger_read"]["route"] == "file"
        document["ledger_read"] = _command_route()
    example_path = tmp_path / "roots" / overlay_id / "overlay.yaml"
    example_path.parent.mkdir(parents=True)
    example_path.write_text(yaml.safe_dump(_document(overlay_id)), encoding="utf-8")
    env = {"HOME": str(tmp_path), "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}
    before = READERS[overlay_id](env)
    assert _ledger_read(overlay_id, before).route == "file"
    await handler.handle(_request(overlay_id, "document", document))
    after = READERS[overlay_id](env)
    assert _ledger_read(overlay_id, after).route == "command"
    assert _ledger_read(overlay_id, after).row_limit == 100000


@pytest.mark.parametrize(
    ("overlay_id", "missing"),
    [
        ("node_join_refusal_effect", "ledger_read"),
        ("node_join_refusal_effect", "joins"),
        ("node_join_j16_effect", "ledger_read"),
        ("node_join_j16_effect", "join"),
        ("node_overlay_drift_effect", "home"),
        ("node_overlay_drift_effect", "ledger_append"),
    ],
)
async def test_join_and_drift_settings_are_declared_and_a_partial_document_is_refused(
    overlay_id: str, missing: str
) -> None:
    handler, bus, _loop = build({})
    document = _document(overlay_id)
    del document[missing]
    with pytest.raises(SettingValueInvalidError, match=missing):
        await handler.handle(_request(overlay_id, "document", document))
    assert bus.published == []


@pytest.mark.parametrize("overlay_id", sorted(MODELS))
async def test_join_and_drift_settings_are_declared_and_an_undeclared_key_is_refused(
    overlay_id: str,
) -> None:
    handler, bus, _loop = build({})
    await handler.handle(_request(overlay_id, "document", _document(overlay_id)))
    before = list(bus.published)
    with pytest.raises(OverlaySettingSetRefusedError):
        await handler.handle(_request(overlay_id, "no_such_key", 1))
    assert list(bus.published) == before
