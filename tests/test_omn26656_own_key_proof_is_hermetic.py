# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The own-key proof reads no runtime selector of the host it runs on (OMN-26656).

Under the hosted verifier the proof's positive control read an empty call log:
the verifier's runtime carries a database-topology overlay and may carry proxy
settings, and either one sent the call away from the loopback stub.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_dod_verify.services.behavior_check_execution import (
    scrub_database_environment,
)
from tests.chains.local.harness import no_ambient_provider_credentials

_RUNTIME_SELECTORS = (
    "ONEX_DATABASE_TOPOLOGY_PROFILE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


def test_behaviour_check_env_drops_the_topology_overlay() -> None:
    scrubbed = scrub_database_environment(
        {"ONEX_DATABASE_TOPOLOGY_PROFILE": "dev", "KEEP": "1"}
    )
    assert scrubbed == {"KEEP": "1"}


@pytest.mark.parametrize("name", _RUNTIME_SELECTORS)
def test_chain_rig_removes_runtime_selectors(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    monkeypatch.setenv(name, "http://127.0.0.1:9")
    assert os.environ[name], "positive control: the selector was set"
    with no_ambient_provider_credentials(monkeypatch):
        assert name not in os.environ
