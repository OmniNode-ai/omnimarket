# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23391: the delegation page takes the tracker from its bus projection, not from a file.

A projection that is absent, older than its bound or not a tracker is served as unread with its reason, even when the
old file is still on the disk.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.nodes.node_factory_floor_publish_effect.test_compare_page import (
    NOW,
    _publish_and_read,
)
from tests.nodes.node_factory_floor_publish_effect.test_delegation_page import (
    _render,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    _home,
)
from tests.nodes.node_factory_floor_publish_effect.tracker_bundle_support import (
    TRACKER_FILE_RELPATH,
    write_tracker_bundle,
)

pytestmark = pytest.mark.unit

NAMES = ("delegation-tracker.json", "publish-status.json")
TRACKER = {
    "schema_id": "omnimarket.floor_delegation.v1",
    "generated_at": "2026-11-12T15:30:00Z",
}


def _old_file(home: Path) -> None:
    path = home / TRACKER_FILE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**TRACKER, "generated_at": "old-file"}), "utf-8")


def _served(tmp_path: Path) -> tuple[dict, str]:
    served = _publish_and_read(tmp_path, NAMES)
    status = json.loads(served["publish-status.json"])
    return json.loads(served["delegation-tracker.json"]), status["delegation_tracker"]


def test_a_fresh_projection_is_served_with_no_tracker_file(tmp_path: Path) -> None:
    home = _home(tmp_path)
    write_tracker_bundle(home, TRACKER, as_of=NOW)

    document, status = _served(tmp_path)

    assert document == TRACKER
    assert status == "published"


@pytest.mark.parametrize(
    ("age", "payload", "words"),
    [
        (timedelta(hours=2), TRACKER, "over its"),
        (timedelta(0), {"schema_id": "something.else"}, "not a delegation tracker"),
    ],
)
def test_a_stale_or_foreign_projection_reads_unread_though_the_file_exists(
    tmp_path: Path, age: timedelta, payload: dict[str, str], words: str
) -> None:
    home = _home(tmp_path)
    _old_file(home)
    write_tracker_bundle(home, payload, as_of=NOW - age)

    document, status = _served(tmp_path)

    assert document["unread"] is True
    assert words in document["reason"]
    assert status.startswith("unread: ")
    assert "generated_at" not in document


def test_no_bundle_reads_unread_though_the_file_exists(tmp_path: Path) -> None:
    _old_file(_home(tmp_path))

    document, status = _served(tmp_path)

    assert document["unread"] is True
    assert status == "unread: the projection reads were not written"


def test_the_page_draws_the_reason_of_an_unread_tracker() -> None:
    drawn = _render(
        json.dumps({"unread": True, "reason": "the projection is 7200s old"}).encode()
    )
    assert "the projection is 7200s old" in drawn["els"]["alert"]
    assert drawn["els"]["ship"] == ""
