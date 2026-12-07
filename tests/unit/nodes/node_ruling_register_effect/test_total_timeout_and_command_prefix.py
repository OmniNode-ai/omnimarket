"""The route's whole-read bound and the policy's token-prefix command allowlist."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ruling_register_effect.models.model_ruling_register_effect import (
    MAX_TOTAL_TIMEOUT_SECONDS,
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
def test_total_timeout_defaults_to_the_ceiling_and_is_bounded() -> None:
    absent = ModelRulingRoute(
        kind=EnumRouteKind.INMEMORY,
        timeout_seconds=25,
        remote_argv_prefix=("ssh", "{target}"),
        local_hosts=("local",),
        host_targets={},
        journal_env="J",
    )
    assert absent.total_timeout_seconds == MAX_TOTAL_TIMEOUT_SECONDS
    assert _route(25).total_timeout_seconds == 25
    with pytest.raises(ValueError, match="greater than or equal"):
        _route(0)
    with pytest.raises(ValueError, match="less than or equal"):
        _route(MAX_TOTAL_TIMEOUT_SECONDS + 1)
    with pytest.raises(ValueError, match="valid integer"):
        _route(None)
