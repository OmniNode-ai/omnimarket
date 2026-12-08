"""The route's whole-read bound and the policy's token-prefix command allowlist."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ruling_register_effect.models.model_ruling_register_effect import (
    EnumRouteKind,
    ModelRulingRoute,
)


def _route(total: int | None) -> ModelRulingRoute:
    return ModelRulingRoute(
        kind=EnumRouteKind.INMEMORY,
        timeout_seconds=25,
        total_timeout_seconds=total,
        remote_argv_prefix=("ssh", "{target}"),
        local_hosts=("local",),
        host_targets={},
        journal_env="J",
    )


@pytest.mark.unit
def test_total_timeout_is_optional_and_positive() -> None:
    # Absent means the ceiling (test_read_budget); an explicit None is no longer a route.
    assert _route(25).total_timeout_seconds == 25
    with pytest.raises(ValueError, match="valid integer"):
        _route(None)
    with pytest.raises(ValueError, match="greater than or equal"):
        _route(0)
