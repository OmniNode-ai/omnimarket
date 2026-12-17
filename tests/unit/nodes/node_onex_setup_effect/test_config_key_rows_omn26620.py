# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Details panel says where a key is kept and where it goes (OMN-26620 AC62).

The operator, 2026-12-04, on "Where the key goes: onex -> OpenRouter": "is key really
going? improve this too".

Failure modes:
  K1  the panel says "this computer" on a machine whose store keeps keys elsewhere.
  K2  it shows more of a key than its start and last four characters.
  K3  a local model (no key) shows key rows.
  K4  the old diagram and its unproven promise are still there.
  K5  the page never reads the keys, so a saved key still shows only "hidden".
"""

from __future__ import annotations

from typing import Any

import pytest
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect import cli_config_page
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    GivenModel,
    details,
    key_hint,
    read_keys,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    panels,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: A made-up key of the shape and length OpenRouter hands out (73 characters).
KEY = "sk-or-v1-" + "0123456789abcdef" * 4


def _plain(role: str) -> str:
    del role
    return ""


def _panel(**kw: Any) -> str:
    base: dict[str, Any] = {
        "hosted": True,
        "added": True,
        "last_check": "today 15:03",
        "address": None,
        "say": say,
        "style": _plain,
    }
    base.update(kw)
    shown: Text = details(
        "OpenRouter", [GivenModel("z-ai/zeta-5.4", "ready", None)], **base
    )
    return " ".join(shown.plain.split())


def test_key_shows_prefix_and_last_four_only() -> None:
    """K2: a 73-character key shows its start and four more characters, no more."""
    assert len(KEY) == 73
    shown = key_hint(KEY)
    assert shown == "sk-or-v1-\u2026cdef", shown
    visible = shown.replace("\u2026", "")
    assert len(visible) <= len("sk-or-v1-") + 4, shown
    assert key_hint("abcdefghijklmnopqrstuvwxyz") == "\u2026wxyz"
    assert key_hint("short-key") == "\u2026"


def test_details_key_rows_local_store() -> None:
    """K1, K4: the machine's own store, the provider it goes to, the key's ends."""
    said = _panel(stored_here=True, shown_key=key_hint(KEY))
    for words in (
        # Amendment 16's Providers picture: shorter words, no folder note.
        "Stored this computer only",
        "Sent to OpenRouter, only for tests and tasks",
        "Key sk-or-v1-\u2026cdef",
    ):
        assert words in said, (words, said)
    assert "Where the key goes" not in said
    assert "not sent to other providers" not in said


def test_details_key_rows_team_store() -> None:
    """K1: a machine whose store is elsewhere never says "this computer"."""
    said = _panel(stored_here=False, shown_key=key_hint(KEY))
    assert "Stored in your team's secret store" in said, said
    assert "this computer" not in said, said


def test_local_model_has_no_key_rows() -> None:
    """K3: a model server has an address and where requests go, no key."""
    said = _panel(hosted=False, address="http://192.0.2.10:8000")
    assert "Address http://192.0.2.10:8000" in said, said
    # AC68: the Details say where the server is, as the list once did.
    assert "Sent to your server on 192.0.2.10" in said, said
    assert "Stored" not in said, said
    assert "Key " not in said, said


async def test_read_keys_never_returns_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """K2: what the store answers is cut before it reaches the page."""
    from omnimarket.nodes.node_secret_store_effect.handlers import delegation_key_store

    async def secret(self: object, key: str) -> str | None:
        del self
        return KEY if key == "llm.openrouter.api_key" else None

    monkeypatch.setattr(delegation_key_store.NodeSecretStore, "get_secret", secret)
    here, hints = await read_keys(
        ["openrouter", "anthropic"], cli_config_page.Path("/nonexistent")
    )
    assert hints == {"openrouter": "sk-or-v1-\u2026cdef"}, hints
    assert isinstance(here, bool)


async def test_config_page_shows_the_key_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    """K5: opening Config reads the keys, and the Details panel shows the ends."""

    async def keys(providers: Any, onex_home: Any) -> tuple[bool, dict[str, str]]:
        del onex_home
        return True, {p: key_hint(KEY) for p in providers}

    monkeypatch.setattr(cli_config_page, "read_keys", keys)
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        for _ in range(10):
            await pilot.pause(0.05)
        said = " ".join(text_in(the_app, panels(the_app)["OpenRouter"]).split())
        assert "Key sk-or-v1-\u2026cdef" in said, said
        assert "Stored this computer only" in said, said
