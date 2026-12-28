# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract declares the daily trigger, and its tick runs the same probe the drill runs (OMN-22955)."""

from __future__ import annotations

import importlib
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.install_file_list import git

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

pytestmark = pytest.mark.unit

NODE = Path(__file__).parents[1]
TICK_TOPIC = "onex.intent.platform.runtime-tick.v1"
DAY_START = datetime(2026, 12, 23, tzinfo=UTC)
ROOT_DATA = "skills/merge-sweep/data.json"


def contract() -> dict[str, Any]:
    text = (NODE / "contract.yaml").read_text(encoding="utf-8")
    return cast("dict[str, Any]", yaml.safe_load(text))


def scheduled_handler() -> Any:
    """The handler the contract routes the runtime tick to, imported as the runtime imports it."""
    (entry,) = [
        h
        for h in contract()["handler_routing"]["handlers"]
        if h.get("topic") == TICK_TOPIC
    ]
    module = importlib.import_module(entry["handler"]["module"])
    return getattr(module, entry["handler"]["name"])


def daily_handler(store: Store) -> Any:
    """The routed handler, reading its paths from ``store`` instead of the process's declared settings store."""
    from omnimarket.nodes.node_install_canary_effect.overlay import daily_paths

    return scheduled_handler()(
        paths_loader=lambda: daily_paths({}, cast("ProtocolOverlayStore", store))
    )


def tick(now: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def commit(clone: Path) -> None:
    identity = ("-c", "user.name=lane", "-c", "user.email=lane@example.invalid")
    git(clone, "init", "-q", "-b", "main")
    git(clone, "add", "-A")
    git(clone, *identity, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "base")
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")


class Store:
    """The injected settings store: one record of this node, or none."""

    def __init__(self, document: dict[str, str] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == "node_install_canary_effect"
        return None if self.document is None else {"document": self.document}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """A just-synced plugin clone, and an install equal to it."""
    clone = tmp_path / "plugin-clone"
    install = tmp_path / "install"
    for root, rel in ((clone, f"plugins/omni/{ROOT_DATA}"), (install, ROOT_DATA)):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("{}\n", encoding="utf-8")
    commit(clone)
    (clone / ".git" / "FETCH_HEAD").write_text("", encoding="utf-8")
    return Store({"clone": str(clone), "install_dir": str(install)})


def test_daily_and_drill_contract_declares_a_once_a_day_tick_trigger() -> None:
    data = contract()
    schedule = data["config"]["install_canary"]["schedule"]
    assert schedule["interval_seconds"] == 86400
    assert TICK_TOPIC in data["event_bus"]["subscribe_topics"]
    assert {"topic": TICK_TOPIC, "operation": "install_canary.scheduled_tick"} in data[
        "input_subscriptions"
    ]


def test_daily_and_drill_the_tick_runs_the_daily_probe_once_per_day(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    handler = daily_handler(store)
    caplog.set_level("INFO")

    event = handler.handle(tick(DAY_START))
    assert event is not None
    assert (event.outcome, event.scheduled_for) == ("completed", DAY_START)
    assert "trigger=daily" in event.detail
    assert "install canary daily run: outcome=completed" in caplog.text
    assert handler.handle(tick(DAY_START + timedelta(hours=1))) is None


def test_daily_and_drill_the_tick_reports_a_lost_file(
    store: Store, tmp_path: Path
) -> None:
    (tmp_path / "install" / ROOT_DATA).unlink()
    event = daily_handler(store).handle(tick(DAY_START))
    assert (event.outcome, ROOT_DATA in event.detail) == ("failed", True)


@pytest.mark.parametrize("unmet", ["no_overlay", "no_install_dir", "stale_clone"])
def test_daily_and_drill_the_tick_never_passes_without_an_install_or_a_fresh_head(
    store: Store, tmp_path: Path, unmet: str
) -> None:
    if unmet == "no_overlay":
        store.document = None
        reason = "NodeOverlayNotFoundError"
    elif unmet == "no_install_dir":
        shutil.rmtree(tmp_path / "install")
        reason = "names no folder"
    else:
        os.utime(tmp_path / "plugin-clone" / ".git" / "FETCH_HEAD", (0, 0))
        reason = "last synced"
    event = daily_handler(store).handle(tick(DAY_START))
    assert (event.outcome, reason in event.detail) == ("failed", True)
