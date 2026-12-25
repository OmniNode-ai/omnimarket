"""The route's whole-read bound and the policy's token-prefix command allowlist."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ruling_register_effect.models.model_ruling_register_effect import (
    MAX_TOTAL_TIMEOUT_SECONDS,
    EnumRouteKind,
    ModelRulingRoute,
)


def _route(total: int | None) -> ModelRulingRoute:
    # An absent total is the ceiling, not None: the whole read stays bounded.
    bound = {} if total is None else {"total_timeout_seconds": total}
    return ModelRulingRoute(
        kind=EnumRouteKind.INMEMORY,
        timeout_seconds=25,
        **bound,
        remote_argv_prefix=("ssh", "{target}"),
        local_hosts=("local",),
        host_targets={},
        journal_env="J",
    )


@pytest.mark.unit
def test_total_timeout_defaults_to_the_ceiling_and_is_positive() -> None:
    assert _route(None).total_timeout_seconds == MAX_TOTAL_TIMEOUT_SECONDS
    assert _route(25).total_timeout_seconds == 25
    with pytest.raises(ValueError, match="greater than or equal"):
        _route(0)
