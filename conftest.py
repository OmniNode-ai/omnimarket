# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Repo-root pytest configuration (OMN-17435).

A conftest.py at the repo root (next to pyproject.toml) is loaded by pytest for
EVERY invocation in this rootdir, regardless of which path is targeted -- unlike
tests/conftest.py, which only loads for collections that descend into tests/.
That property is what the heavy-suite host guard needs: it must fire for a bare
``uv run pytest tests/`` the same way it fires for the git-push path.

It matters more once a lab picker exists. A dispatched heavy run is executed by
a TRANSPLANTED copy of this repo on another machine, and that copy carries this
file. The guard below is what makes a `shadow` row in
the private deployment table mean something: without it, a non-authorizing
host would happily produce a green full-suite verdict that the picker would then
accept. It reads the same committed deployment table the bash guard reads, so the two
cannot drift into different notions of "a designated host".

``enforce`` returns immediately on CI (``CI`` / ``GITHUB_ACTIONS`` set) and on
any narrow target, so this adds nothing to a normal run.

It also keeps the tests that live beside a node (``src/omnimarket/**/tests``) off
the live bus (OMN-17427, AC1742800). Those tests do not load tests/conftest.py, which does it
for the rest of the suite. They also have the projection binding overlay variables
cleared, so a test beside a node resolves no configured record store.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# pyproject.toml's `pythonpath = ["src", "."]` puts the repo root on sys.path
# for every pytest run, which is what makes this dotted import resolve.
from scripts.hooks.pytest_full_suite_host_guard import enforce

# Single source of truth for "what the heavy run is" here: matches
# FULL_SUITE_TARGET in scripts/hooks/prepush_smart_tests.sh exactly.
_FULL_SUITE_TARGET = "tests/"

_SOURCE_ROOT = Path(__file__).resolve().parent / "src"
# The bus and record store names tests/conftest.py clears for the rest of the suite.
_LIVE_TARGET_ENV_NAMES = (
    "KAFKA_BOOTSTRAP_SERVERS",
    "KAFKA_BROKER",
    "KAFKA_BROKERS",
    "OMNIMARKET_PROJECTION_RUNTIME_BINDING_OVERLAY",
    "OMNIMARKET_PROJECTION_READ_BINDING_OVERLAY",
)


def pytest_configure(config: object) -> None:
    enforce(config, _FULL_SUITE_TARGET)


@pytest.fixture(autouse=True)
def _keep_tests_beside_a_node_off_the_bus(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A test beside a node publishes nothing outside itself (OMN-17427).

    Without this, a test that drives the real delegation port on a machine with a
    bus writes its stand-in runs into the live record as failed delegations.
    """
    if _SOURCE_ROOT not in request.path.parents:
        return

    from omnimarket.events import emit_effect_topic_publisher

    monkeypatch.setattr(
        emit_effect_topic_publisher.EmitEffectTopicPublisher,
        "publish",
        lambda _publisher, **_event: True,
    )
    for name in _LIVE_TARGET_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    # What the emit handler keeps on disk is sent by the next process that has a
    # broker, so a test keeps it in its own folder.
    monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_DIR", str(tmp_path / "emit-spool"))
