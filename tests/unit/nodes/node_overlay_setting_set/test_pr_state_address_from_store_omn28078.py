# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pull request projection's address is a setting a lane can set, and its readers take the stored one (OMN-28078).

Each case starts from an overlay file that names an address nothing listens on, the state that left piece 9
unreadable. Every address is a documentation address and every request is answered in process.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnimarket.handlers import node_overlay_reader
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_pr_state_read_effect import cli
from omnimarket.nodes.node_reading_writer_effect.adapters.landing_adapters import (
    ProjectionLandingSource,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract
from tests.unit.nodes.node_reading_writer_effect.test_landing_projection_source import (
    REQUIREMENTS,
    ROUTE,
)

pytestmark = pytest.mark.unit

NODE = "node_pr_state_read_effect"
KEY = "projection_api_url"
FILE_URL = "http://192.0.2.10:8086/projection-api"
STORE_URL = "http://192.0.2.20:33002"
NOW = datetime(2026, 12, 22, 6, 15, tzinfo=UTC)


class _SilentStore:
    """A declared store that does not answer."""

    async def read(self, overlay_id: str) -> Mapping[str, Any] | None:
        raise TimeoutError


def _environ(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "files"
    (root / NODE).mkdir(parents=True)
    (root / NODE / "overlay.yaml").write_text(
        yaml.safe_dump({KEY: FILE_URL}), encoding="utf-8"
    )
    scope = tmp_path / "scope.yaml"
    scope.write_text(
        yaml.safe_dump({"ruling": "test", "in_scope_repos": ["scoped"]}),
        encoding="utf-8",
    )
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(root),
        ROUTE.goal_scope_file_env: str(scope),
    }


async def _stored(value: str) -> object:
    handler, _bus, store = build(live={})
    await handler.handle(
        ModelOverlaySettingSetRequest(
            overlay_id=NODE, key=KEY, value=value, actor=ACTOR
        )
    )
    return store


def _declare(monkeypatch: pytest.MonkeyPatch, store: object) -> None:
    """The process declares ``store`` for the address only; the goal scope stays the pinned file."""
    monkeypatch.setattr(
        node_overlay_reader,
        "_declared_store",
        lambda overlay_id, *_a, **_k: store if overlay_id == NODE else None,
    )


def _read(environ: dict[str, str]) -> tuple[str | None, list[str]]:
    """Piece 9's read through its real caller: the error it answers and the addresses it asked."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.url.host}:{request.url.port}")
        return httpx.Response(503, json={"error": "down"})

    source = ProjectionLandingSource(
        ROUTE.model_copy(update={"retry": None}),
        environ,
        client_factory=lambda url: httpx.Client(
            base_url=url, transport=httpx.MockTransport(answer)
        ),
    )
    return source.read(REQUIREMENTS, NOW).error, asked


def test_the_contract_declares_the_projection_address() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == NODE
    ]
    assert keys == [KEY]


async def test_piece_9_asks_the_stored_address_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = await _stored(STORE_URL)
    _declare(monkeypatch, store)
    _error, asked = _read(_environ(tmp_path))
    assert asked == ["192.0.2.20:33002"]


def test_a_process_with_no_store_asks_the_file_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare(monkeypatch, None)
    _error, asked = _read(_environ(tmp_path))
    assert asked == ["192.0.2.10:8086"]


def test_a_store_that_does_not_answer_leaves_piece_9_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable source stays an error: the file address is not tried behind a silent store."""
    _declare(monkeypatch, _SilentStore())
    error, asked = _read(_environ(tmp_path))
    assert error is not None
    assert "projection address" in error
    assert asked == []


async def test_the_pr_state_command_reads_the_stored_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = await _stored(STORE_URL)
    _declare(monkeypatch, store)
    monkeypatch.delenv("OMNIDASH_API_URL", raising=False)
    monkeypatch.setenv(
        "ONEX_SKILL_OVERLAY_ROOTS", _environ(tmp_path)["ONEX_SKILL_OVERLAY_ROOTS"]
    )
    asked: list[str] = []
    monkeypatch.setattr(
        cli,
        "open_projection_client",
        lambda url: asked.append(url) or httpx.Client(base_url=url),
    )
    cli._runtime_for(None)
    assert asked == [STORE_URL]
