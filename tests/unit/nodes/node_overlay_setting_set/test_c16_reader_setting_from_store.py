# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check-workflow values the board readers hold are settings a lane can set, and the reader takes the stored one.

Each case starts from an empty store and an overlay file that names the old repository, creates the record with the
whole document, sets the one repository key, and loads the document the way the reader does.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers import node_overlay_reader
from omnimarket.models.floor_17a.model_mvp_launch import ModelMvpLaunchOverlay
from omnimarket.nodes.node_beta_board_effect.handlers.handler_beta_board import (
    load_runtime,
)
from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    DEFAULTS_FILE,
    load_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_beta_board_effect.support import OVERLAY as BOARD_DOCUMENT
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OLD = "OmniNode-ai/omnibase_infra"
NEW = "example-org/private-estate"
WORKFLOW = "chain-canary-c16-receipt-identity.yml"
BOARD = "node_beta_board_effect"
TRANSITION = "node_delegation_check_transition_effect"
MVP = "node_product_floor_verdict_compute_mvp_launch"
MVP_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "nodes/node_floor_simple_effect/fixtures/mvp_launch/overlay.yaml"
)


def _board_document() -> dict[str, Any]:
    document: dict[str, Any] = copy.deepcopy(dict(BOARD_DOCUMENT))
    document["probes"].append(
        {
            "id": "c16-receipt-identity",
            "repository": OLD,
            "workflow": WORKFLOW,
            "max_age_seconds": 7200,
        }
    )
    return document


def _yaml(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _read_board() -> str:
    probes = load_runtime().overlay.probes
    return next(p for p in probes if p.id == "c16-receipt-identity").repository


def _read_transition() -> str:
    return next(c for c in load_settings().checks if c.check_id == "C16").repository


def _mvp() -> ModelMvpLaunchOverlay:
    return node_overlay_reader.load_structured_overlay(MVP, ModelMvpLaunchOverlay)


def _read_reading() -> str:
    source = next(r for r in _mvp().readings if r.id == "C16").source
    assert source is not None
    return source.repo


def _read_scenario() -> str:
    source = next(s for s in _mvp().scenarios if s.id == "R7").source
    assert source is not None
    return source.repo


CASES: list[tuple[str, str, Callable[[], dict[str, Any]], Callable[[], str]]] = [
    (BOARD, "probes.c16-receipt-identity.repository", _board_document, _read_board),
    (
        TRANSITION,
        "checks.C16.repository",
        lambda: _yaml(DEFAULTS_FILE),
        _read_transition,
    ),
    (MVP, "readings.C16.source.repo", lambda: _yaml(MVP_FIXTURE), _read_reading),
    (MVP, "scenarios.R7.source.repo", lambda: _yaml(MVP_FIXTURE), _read_scenario),
]


@pytest.mark.parametrize(
    ("overlay_id", "key", "document", "read"),
    CASES,
    ids=["board-probe", "transition-check", "mvp-reading", "mvp-scenario"],
)
def test_c16_reader_setting_from_store(
    overlay_id: str,
    key: str,
    document: Callable[[], dict[str, Any]],
    read: Callable[[], str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = tmp_path / overlay_id / "overlay.yaml"
    file.parent.mkdir()
    file.write_text(yaml.safe_dump(document()), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    handler, _bus, store = build(live={})

    async def _set() -> None:
        for name, value in (("document", document()), (key, NEW)):
            await handler.handle(
                ModelOverlaySettingSetRequest(
                    overlay_id=overlay_id, key=name, value=value, actor=ACTOR
                )
            )

    asyncio.run(_set())
    monkeypatch.setattr(node_overlay_reader, "_declared_store", lambda *_a, **_k: store)

    assert read() == NEW
    assert OLD in file.read_text(encoding="utf-8")


def test_c16_reader_setting_from_store_unknown_check_is_refused() -> None:
    """A check the document does not list is refused, never created as a partial row."""
    handler, _bus, _store = build(live={})

    async def _set() -> None:
        for name, value in (
            ("document", _yaml(DEFAULTS_FILE)),
            ("checks.C99.repository", NEW),
        ):
            await handler.handle(
                ModelOverlaySettingSetRequest(
                    overlay_id=TRANSITION, key=name, value=value, actor=ACTOR
                )
            )

    with pytest.raises(Exception, match=r"no mapping at 'checks/\[check_id=C99\]'"):
        asyncio.run(_set())
