# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The page shows the time of the newest publish the timer started (OMN-23391 AC5).

systemd sets ``TRIGGER_UNIT`` on a service its timer started; a run started by hand has none. The served status keeps
the time of the newest timer run, a hand run leaves it, and the front page draws it and marks it old past its limit.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
    load_runtime,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_publish import (
    ModelFactoryFloorPublishRequest,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    RECORD,
    LocalSsh,
    _overlay,
)

pytestmark = pytest.mark.unit

PAGE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_factory_floor_publish_effect/page/simple.html"
)
TIMER = {"TRIGGER_UNIT": "onex-factory-floor-publish.timer"}
FIRST = datetime(2027, 1, 2, 6, 0, tzinfo=UTC)


def _publish(tmp_path: Path, now: datetime, environ: dict[str, str]) -> str | None:
    home = tmp_path / "home"
    if home.exists():
        shutil.rmtree(home / load_runtime().source.relpath.split("/")[0])
    record = home / load_runtime().source.relpath
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(RECORD), encoding="utf-8")
    request = ModelFactoryFloorPublishRequest(
        home=str(home), overlay=_overlay(tmp_path), skip_refresh=True, now=now
    )
    HandlerFactoryFloorPublish(LocalSsh()).handle(request, environ=environ)
    status = json.loads((tmp_path / "site/publish-status.json").read_text())
    value = status["automatic_run_at"]
    assert value is None or isinstance(value, str)
    return value


def test_a_timer_run_records_its_time_and_a_hand_run_does_not_move_it(
    tmp_path: Path,
) -> None:
    assert _publish(tmp_path, FIRST, TIMER) == FIRST.isoformat()
    assert _publish(tmp_path, FIRST + timedelta(hours=1), {}) == FIRST.isoformat()
    later = FIRST + timedelta(hours=2)
    assert _publish(tmp_path, later, TIMER) == later.isoformat()


def test_with_no_timer_run_on_record_the_time_is_null(tmp_path: Path) -> None:
    assert _publish(tmp_path, FIRST, {}) is None


def _draw(automatic_run_at: str | None, now: datetime) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.fail("node is required to run the page's own function")
    text = PAGE.read_text(encoding="utf-8")
    parts: list[str] = []
    for head in ("const esc = ", "const ago = ", "const TIME_FMT = "):
        found = re.search(rf"^{head}.*?$", text, re.M)
        assert found, f"the page has no {head!r} line"
        parts.append(found.group(0))
    function = re.search(r"^function automaticRunLine\(.*?^\}$", text, re.M | re.S)
    assert function, "the page has no automaticRunLine function"
    script = "\n".join(
        [
            *parts,
            function.group(0),
            f"process.stdout.write(automaticRunLine({json.dumps(automatic_run_at)}, "
            f"{int(now.timestamp() * 1000)}, 900));",
        ]
    )
    return subprocess.run(
        [node, "-e", script], capture_output=True, check=True, text=True
    ).stdout


def test_the_page_shows_the_time_and_does_not_mark_a_recent_run_old() -> None:
    html = _draw(FIRST.isoformat(), FIRST + timedelta(seconds=300))
    assert "Last automatic run" in html
    assert "5 min ago" in html
    assert "old" not in html


def test_a_stopped_publisher_is_marked_old() -> None:
    html = _draw(FIRST.isoformat(), FIRST + timedelta(hours=1))
    assert 'class="age old"' in html
    assert "60 min ago" in html


def test_a_missing_time_is_marked_and_not_drawn_as_a_time() -> None:
    html = _draw(None, FIRST)
    assert 'class="age old"' in html
    assert "not recorded" in html


def test_the_front_page_draws_the_line() -> None:
    assert (
        "h += automaticRunLine(automaticRunAt, Date.now(), limit);"
        in PAGE.read_text(encoding="utf-8")
    )
