# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Local Provider's last test after its server has moved, and a failed one in the list
(OMN-26620 AC182, AC183, AC185).

Failure modes, listed before the code:
  M1  the settings file gets another address, and the list still shows the test of the
      server before.
  M2  Providers still says when that server was tested.
  M3  its pass counts, so the last key that works can be removed.
  M4  a failed test is shown without its time, or without what went wrong.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _key,
    _models,
    _test_local,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server
from tests.unit.cli.test_stale_local_test_omn26620_a29 import (
    _listed,
    _PinnedOnItsServer,
    other_server,
    pinned,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline
from tests.unit.nodes.node_onex_setup_effect.test_stale_local_pages_omn26620_a29 import (
    _add,
    _said,
    _stamp,
)

__all__ = ["offline", "other_server", "pinned", "pytestmark", "server", "state"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _move(state: Path, before: str, after: str) -> None:
    """The same model on another server, as an edited settings file has it."""
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    for backend in data["backends"]:
        backend["endpoint_url"] = backend["endpoint_url"].replace(before, after)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.parametrize("failing", [("local-url",), ()], ids=["failed", "passed"])
def test_ac182_a_test_of_the_server_before_is_not_shown(
    server: str,
    other_server: str,
    pinned: _PinnedOnItsServer,
    state: Path,
    failing: tuple[str, ...],
) -> None:
    """M1, M2."""
    _add(_A, server)
    _test_local(pinned, *failing)
    assert ("FAILED" if failing else "last test passed") in _listed()
    assert "Last test today" in _said(state, "config", "local")
    _move(state, server, other_server)
    shown = _listed()
    assert "set up, not tested yet" in shown, shown
    assert "FAILED" not in shown, shown
    assert "passed" not in shown, shown
    assert "Last test not recorded" in _said(state, "config", "local")


def test_ac185_the_pass_of_the_server_before_does_not_free_the_last_key(
    server: str, other_server: str, pinned: _PinnedOnItsServer, state: Path
) -> None:
    """M3."""
    _add(_A, server)
    _key()
    tested = _models("test", "openrouter")
    assert tested.exit_code == 0, tested.output
    _test_local(pinned)
    _move(state, server, other_server)
    removed = _models("remove", "openrouter")
    assert removed.exit_code != 0, removed.output
    assert "last model delegation can use" in removed.output, removed.output
    _test_local(pinned)
    removed = _models("remove", "openrouter")
    assert removed.exit_code == 0, removed.output


def test_ac183_a_failed_test_is_shown_with_its_time_and_its_reason(
    server: str, pinned: _PinnedOnItsServer, state: Path
) -> None:
    """M4."""
    _add(_A, server)
    _test_local(pinned, "local-url")
    _stamp(state, {"local": "09:12", "local:local-url": "09:12"})
    line = next(row for row in _listed().splitlines() if "FAILED" in row)
    said, _, why = line.partition(f" on {_A}: ")
    assert "last test FAILED" in said, line
    assert "09:12" in said, line
    assert why.startswith("connection refused"), line
