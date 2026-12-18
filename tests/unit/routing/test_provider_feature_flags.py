# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A retired provider cannot be re-enabled by an old environment."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.routing import (
    byok_catalog_providers,
    byok_provider_backends,
    provider_feature_flags,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models import (
    model_setup_provider_traits,
)

FLAG = "ONEX_ENABLE_HOPSCOTCH"


def _clear() -> None:
    byok_catalog_providers.load_byok_catalog_added_providers.cache_clear()
    byok_catalog_providers.load_byok_catalog_providers.cache_clear()
    byok_provider_backends.load_byok_provider_catalog.cache_clear()
    byok_provider_backends.load_byok_plan_catalog.cache_clear()
    model_setup_provider_traits._listed_picker.cache_clear()
    provider_feature_flags.provider_flags.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_catalogs() -> Iterator[None]:
    _clear()
    yield
    _clear()


def _shown() -> dict[str, bool]:
    return {
        "provider list": "hopscotch"
        in byok_catalog_providers.load_byok_catalog_providers(),
        "config choices": "hopscotch" in {p.provider for p in cli_tui._picker()},
        "backend": byok_provider_backends.resolve_byok_provider_backend("hopscotch")
        is not None,
        "backend by id": byok_provider_backends.resolve_byok_backend_by_id(
            "byok-hopscotch"
        )
        is not None,
        "customer catalogue": "hopscotch"
        in byok_provider_backends.customer_provider_catalogue(),
    }


@pytest.mark.parametrize("value", [None, "1", "true", "YES", "on", "0", "", "no"])
def test_hopscotch_is_unavailable_regardless_of_the_old_flag(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, value)
    assert "openai" in byok_provider_backends.customer_provider_catalogue()
    assert "hopscotch" not in provider_feature_flags.provider_flags()
    shown = _shown()
    assert not any(shown.values()), shown


def test_a_key_is_refused_before_anything_is_touched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3."""
    monkeypatch.setenv(FLAG, "1")

    def touched(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the credential store was touched")

    monkeypatch.setattr(model_keys, "drain_pending_credential_events", touched)
    monkeypatch.setattr(model_keys, "store_key", touched)
    with pytest.raises(model_keys.ModelKeyRefusedError) as refused:
        model_keys.add_key("hopscotch", "ub_live_example", ("openai/gpt-4o-mini",))
    assert "Nothing was stored" in str(refused.value)


@pytest.mark.parametrize(
    ("value", "off"),
    [
        ("1", False),
        ("true", False),
        ("YES", False),
        ("on", False),
        ("0", True),
        ("", True),
        ("no", True),
    ],
)
def test_the_flag_reads_on_and_off(
    monkeypatch: pytest.MonkeyPatch, value: str, off: bool
) -> None:
    """F5."""
    flag = "ONEX_ENABLE_EXAMPLE"
    monkeypatch.setitem(provider_feature_flags.provider_flags(), "example", flag)
    monkeypatch.setenv(flag, value)
    assert (provider_feature_flags.provider_turned_off("example") == flag) is off
