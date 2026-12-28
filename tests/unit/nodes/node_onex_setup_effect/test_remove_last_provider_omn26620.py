# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The last provider can be removed after one confirmation (OMN-26620 amendment 15).

The operator 2026-12-04, on a picture of Config refusing to remove OpenRouter:
"we can remove after one more confirmation?"

Failure modes:
  L1  the last usable provider is removed with no warning.
  L2  Keep it or Esc removes something.
  L3  the terminal command loses its refusal.
  L4  a refusal the app did not foresee is shown as a red error with a terminal
      command, and there is no way on from it.
  L5  a provider that is not the last one gets the last-provider question.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
    ModelModelTestResult,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    LOCAL_URL,
    QWEN,
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
    text_in,
    toasts,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_REFUSAL = (
    "OpenRouter is the last model delegation can use, and at least one is "
    "required. Add another and let its test pass first (onex models add "
    "<provider>), then remove this one. Nothing was changed."
)


def _only_openrouter_ready() -> ModelTuiSelection:
    return ModelTuiSelection(
        entries=(
            # AC86 counts an untested model as runnable.
            model_entry(QWEN, provider="local", url=LOCAL_URL, status="failed"),
            model_entry(GEMINI, price_in="0.08", price_out="0.30"),
        ),
        first=("openrouter", GEMINI),
    )


class _RefusingBackend(Backend):
    """The CLI as it is: removing without --allow-last refuses as the last one."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "remove") and "--allow-last" not in argv:
            self.calls.append(argv)
            self.stdins.append(stdin)
            return 1, "", f"Error: {_REFUSAL}"
        return await super().capture(argv, stdin)


def _removes(backend: Backend) -> list[tuple[str, ...]]:
    return [c for c in backend.calls if c[:2] == ("models", "remove")]


async def _press_x_on(pilot, the_app, provider: str) -> None:
    table = the_app.screen.query_one("#providers")
    row = next(i for i, key in enumerate(table.rows) if str(key.value) == provider)
    table.move_cursor(row=row)
    table.focus()
    await settle(pilot)
    await pilot.press("x")
    await settle(pilot, 12)


async def test_last_provider_removed_after_confirm() -> None:
    """L1: the amber question first; Remove anyway passes --allow-last."""
    backend = Backend()
    the_app = app(backend, chosen=_only_openrouter_ready)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _press_x_on(pilot, the_app, "openrouter")
        assert type(the_app.screen).__name__ == "RemoveProviderScreen"
        shown = screen_text(the_app)
        assert "only provider tasks can use" in shown, shown
        assert "Keep it" in shown, shown
        assert "Remove anyway" in shown, shown
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
    assert _removes(backend) == [("models", "remove", "openrouter", "--allow-last")]


@pytest.mark.parametrize("how", ["escape", "keep it"])
async def test_keep_it_and_esc_change_nothing(how: str) -> None:
    """L2: Esc, or Enter on the focused Keep it, removes nothing."""
    backend = Backend()
    the_app = app(backend, chosen=_only_openrouter_ready)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _press_x_on(pilot, the_app, "openrouter")
        await pilot.press("escape" if how == "escape" else "enter")
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == "ProvidersScreen"
    assert _removes(backend) == []


async def test_not_last_asks_plainly() -> None:
    """L5: with another ready provider, the plain question, and no --allow-last."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _press_x_on(pilot, the_app, "openrouter")
        shown = screen_text(the_app)
        assert "only provider tasks can use" not in shown
        assert "Remove anyway" not in shown
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
    assert _removes(backend) == [("models", "remove", "openrouter")]


async def test_refusal_turns_into_the_question() -> None:
    """L4: an unforeseen refusal is amber and plain; x again asks the
    last-provider question, and Remove anyway passes --allow-last."""
    backend = _RefusingBackend()
    the_app = app(backend)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _press_x_on(pilot, the_app, "openrouter")
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
        note = " ".join(text_in(the_app, the_app.screen.query_one("#note")).split())
        assert "Press x again to remove it anyway" in note, note
        assert "onex models add" not in screen_text(the_app)
        assert toasts(the_app, "error") == []
        await _press_x_on(pilot, the_app, "openrouter")
        # AC87 keeps another runnable provider available despite a CLI refusal.
        question = text_in(the_app, the_app.screen.query_one("#rm-question"))
        assert "Other saved models remain." in " ".join(question.split())
        await pilot.click("#rm-yes")
        await settle(pilot, 16)
    assert _removes(backend)[-1] == ("models", "remove", "openrouter", "--allow-last")


def test_terminal_still_refuses_last(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """L3: remove_key without allow_last refuses the last usable provider and
    deletes nothing; only allow_last deletes; the CLI flag is hidden."""
    from omnimarket.cli.cli_secret import models_group
    from omnimarket.handlers import handler_model_keys as keys

    deleted: list[str] = []
    monkeypatch.setattr(keys.catalog, "is_keyed", lambda *_a, **_k: True)
    monkeypatch.setattr(
        keys,
        "model_handler",
        lambda: SimpleNamespace(is_set_up=lambda _p: True, handle=lambda _r: None),
    )
    monkeypatch.setattr(
        keys,
        "LocalByokCredentialStore",
        lambda: SimpleNamespace(db_path=tmp_path / "k.db"),
    )
    monkeypatch.setattr(keys, "_removal_lock", lambda _path: contextlib.nullcontext())
    monkeypatch.setattr(
        keys,
        "list_providers",
        # Amended 2026-12-23 (OMN-26620 AC185): the real row, not a look-alike, since
        # whether a provider is usable now reads its local models' tests too.
        lambda: (
            ModelModelStatus(
                provider="openrouter",
                set_up=True,
                last_test=ModelModelTestResult(
                    provider="openrouter",
                    status="passed",
                    tested_at="2026-12-23T00:00:00+00:00",
                ),
            ),
        ),
    )
    monkeypatch.setattr(keys, "_delete_key", lambda ref, _echo: deleted.append(ref))

    with pytest.raises(keys.LastUsableModelRefusedError):
        keys.remove_key("openrouter")
    assert deleted == []
    keys.remove_key("openrouter", allow_last=True)
    assert deleted == ["llm.openrouter.api_key"]

    shown = CliRunner().invoke(models_group, ["remove", "--help"]).output
    assert "allow-last" not in shown
