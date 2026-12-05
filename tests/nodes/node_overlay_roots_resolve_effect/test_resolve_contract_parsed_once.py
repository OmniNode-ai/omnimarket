# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The resolver parses its packaged contract once, not once per resolution (OMN-26930).

``omnimarket.handlers.node_overlay_reader`` resolves the overlay roots on every
lookup, and the deploy effect's roll-gate check does that lookup for every command.
Re-parsing the contract YAML each time cost about 7 ms per command, enough for the
1000-repeat backlog test of the deploy effect to exceed its 5 s budget on a quiet host.
"""

from __future__ import annotations

import pytest
import yaml

from omnimarket.models.overlay_roots import ModelOverlayRootsRequest
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers import (
    handler_overlay_roots_resolve as module,
)
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    HandlerOverlayRootsResolve,
    contract_config,
)


@pytest.mark.unit
def test_repeated_resolutions_parse_the_contract_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parse_calls = 0
    real_safe_load = yaml.safe_load

    def counting_safe_load(stream: object) -> object:
        nonlocal parse_calls
        parse_calls += 1
        return real_safe_load(stream)  # type: ignore[arg-type]

    monkeypatch.setattr(module.yaml, "safe_load", counting_safe_load)
    cache_clear = getattr(module, "_parsed_contract_config", None)
    if cache_clear is not None:
        cache_clear.cache_clear()

    request = ModelOverlayRootsRequest(declared_roots=(), registry_root=None, home=None)
    for _ in range(50):
        HandlerOverlayRootsResolve().handle(request)

    assert parse_calls <= 1, (
        f"the contract was parsed {parse_calls} times for 50 resolutions"
    )


@pytest.mark.unit
def test_a_caller_mutating_the_config_does_not_change_the_next_read() -> None:
    first = contract_config()
    first["overlay_file_name"] = "poisoned"
    assert contract_config()["overlay_file_name"] != "poisoned"
