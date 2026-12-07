# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scratch Postgres fixture finds server binaries with no system install (OMN-19998).

A lab host has no ``initdb`` or ``pg_ctl`` on PATH or under ``/usr/lib/postgresql``; the dev dependency group carries
the ``pixeltable-pgserver`` wheel, whose bundled binaries are the fixture's last resort.
"""

from __future__ import annotations

import os

import pytest

from tests.nodes import scratch_identity_postgres as scratch


@pytest.mark.parametrize("name", ["initdb", "pg_ctl"])
def test_binary_resolves_from_packaged_server_when_host_has_none(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scratch.shutil, "which", lambda _name: None)
    monkeypatch.setattr(scratch.glob, "glob", lambda _pattern: [])
    found = scratch._binary(name)
    assert found is not None
    assert os.path.basename(found) == name
    assert os.access(found, os.X_OK)


def test_binary_is_none_for_a_name_no_source_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scratch.shutil, "which", lambda _name: None)
    monkeypatch.setattr(scratch.glob, "glob", lambda _pattern: [])
    assert scratch._binary("no_such_pg_binary") is None
