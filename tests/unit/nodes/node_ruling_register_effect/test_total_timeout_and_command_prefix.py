"""The route's whole-read bound and the policy's token-prefix command allowlist."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ruling_register_effect.models.model_ruling_register_effect import (
    MAX_TOTAL_TIMEOUT_SECONDS,
    EnumRouteKind,
    ModelRulingRoute,
)


def _route(total: int | None = None) -> ModelRulingRoute:
    """A route; ``total=None`` leaves the key out, as a document written before it existed does."""
    extra = {} if total is None else {"total_timeout_seconds": total}
    return ModelRulingRoute(
        kind=EnumRouteKind.INMEMORY,
        timeout_seconds=25,
        remote_argv_prefix=("ssh", "{target}"),
        local_hosts=("local",),
        host_targets={},
        journal_env="J",
        **extra,
    )


@pytest.mark.unit
def test_total_timeout_defaults_to_the_ceiling_and_is_bounded() -> None:
    assert _route().total_timeout_seconds == MAX_TOTAL_TIMEOUT_SECONDS
    assert (
        _route(MAX_TOTAL_TIMEOUT_SECONDS).total_timeout_seconds
        == MAX_TOTAL_TIMEOUT_SECONDS
    )
    with pytest.raises(ValueError, match="greater than or equal"):
        _route(0)
    with pytest.raises(ValueError, match="less than or equal"):
        _route(MAX_TOTAL_TIMEOUT_SECONDS + 1)


@pytest.mark.unit
def test_an_explicit_null_total_is_refused_not_read_as_unbounded() -> None:
    with pytest.raises(ValueError, match="valid integer"):
        ModelRulingRoute.model_validate(
            {
                "kind": EnumRouteKind.INMEMORY,
                "timeout_seconds": 25,
                "total_timeout_seconds": None,
                "remote_argv_prefix": ("ssh", "{target}"),
                "local_hosts": ("local",),
                "host_targets": {},
                "journal_env": "J",
            }
        )
