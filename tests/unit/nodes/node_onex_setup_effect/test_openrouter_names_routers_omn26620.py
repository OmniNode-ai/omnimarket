# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OpenRouter's own model names, full ids, and its routers (OMN-26620 Amendment 22).

Seen 2026-12-05: the Providers panel listed OpenRouter's "Free Models Router"
(``openrouter/free``) as a bare "free", Not working. onex cut every id after its
last "/", and a router always answers from the model it picks, which the model
test refused.

Failure modes:
  N1  a model is shown by a cut id ("free") instead of the provider's name
      (AC110), on the Providers panel, the Models page or the model picker;
  N2  the full id is cut or missing under the name (AC110);
  N3  a model with no provider name shows its id twice, or a made-up name
      (AC110);
  R1  a router's test answered by the model it picked is recorded as failed
      (AC111);
  R2  a router tested as the key's first model is recorded under the model
      that answered, so the router keeps no result (AC111);
  R3  the exemption leaks: an ordinary model answered by another passes
      (AC111, OMN-20844);
  R4  the router's line does not say what it is or who answered last (AC111);
  R5  a router's stored failure from before this change is shown as Ready
      without a new test (AC112).
"""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers import model_catalog
from omnimarket.handlers.model_catalog import ModelsDevIndex, stored_entries
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    ModelByokModelListing,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    model_entry,
    offline,
    screen_lines,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
    _enter,
)
from tests.unit.nodes.node_onex_setup_effect.test_providers_page_omn26620 import (
    NARROW,
    WIDE,
    _details,
    _go_to,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

ROUTER = "openrouter/free"
ROUTER_NAME = "Free Models Router"
PICKED = "nvidia/nemotron-3-ultra-550b-a55b:free"
PICKED_NAME = "NVIDIA: Nemotron 3 Ultra (free)"
FLINT = "recursive/flint-v1.1:free"
FLINT_NAME = "Recursive: Flint 1.1 (free)"
NANO = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
NANO_NAME = "NVIDIA: Nemotron 3 Nano Omni (free)"
LOCAL = "qwen3-coder-30b-a3b-instruct"


# ---------------------------------------------------------------- the model test


def _handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    answered: str,
    chosen: str | None,
    stored: str,
) -> handler_model_setup.HandlerModelSetup:
    """A handler whose pinned run succeeds and whose receipt names ``answered``."""
    receipt = tmp_path / "receipt.json"

    def run(backend_id: str, **_: object) -> tuple[int, str, str]:
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": "byok-openrouter",
                    "model": answered,
                    "receipt": {"result": {"metrics": {"latency_ms": 900}}},
                }
            )
        )
        return 0, "", f"artifacts {receipt}"

    handler = handler_model_setup.HandlerModelSetup(run_delegation=run)
    monkeypatch.setattr(handler, "backend_for", lambda _provider: "byok-openrouter")
    monkeypatch.setattr(handler, "is_set_up", lambda _provider: True)
    monkeypatch.setattr(handler, "_chosen_model", lambda _provider: chosen)
    monkeypatch.setattr(handler, "_stored_model", lambda _provider: stored)
    monkeypatch.setattr(
        handler_model_setup,
        "local_model_tests_path",
        lambda *_args, **_kwargs: tmp_path / "model_tests.json",
    )
    return handler


def _saved(tmp_path: Path) -> dict[str, dict[str, object]]:
    return json.loads((tmp_path / "model_tests.json").read_text())


def test_a_router_answered_by_the_model_it_picked_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1."""
    handler = _handler(
        tmp_path, monkeypatch, answered=PICKED, chosen=None, stored=FLINT
    )
    result = handler._test("openrouter", model=ROUTER, primary=False)
    assert result.status == "passed", result
    assert result.model == ROUTER
    assert result.answered_by == PICKED
    assert _saved(tmp_path)[f"model:openrouter:{ROUTER}"]["answered_by"] == PICKED


def test_a_router_tested_first_keeps_its_own_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2."""
    handler = _handler(
        tmp_path, monkeypatch, answered=PICKED, chosen=None, stored=ROUTER
    )
    result = handler._test("openrouter")
    assert result.status == "passed", result
    assert result.model == ROUTER
    assert result.answered_by == PICKED
    saved = _saved(tmp_path)
    assert saved["openrouter"]["model"] == ROUTER
    assert f"model:openrouter:{PICKED}" not in saved


def test_a_router_answered_by_itself_names_no_other_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1, the plain case."""
    handler = _handler(
        tmp_path, monkeypatch, answered=ROUTER, chosen=None, stored=ROUTER
    )
    result = handler._test("openrouter", model=ROUTER, primary=False)
    assert result.status == "passed", result
    assert result.answered_by is None


def test_an_ordinary_model_answered_by_another_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3."""
    handler = _handler(
        tmp_path, monkeypatch, answered=PICKED, chosen=None, stored=FLINT
    )
    result = handler._test("openrouter", model=FLINT, primary=False)
    assert result.status == "failed", result
    assert result.answered_by is None
    assert "not your chosen model" in (result.reason or "")


def test_a_look_alike_router_id_is_not_a_router(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3: only ids under openrouter/ are routers."""
    handler = _handler(
        tmp_path, monkeypatch, answered=PICKED, chosen=None, stored="openrouterx/free"
    )
    result = handler._test("openrouter", model="openrouterx/free", primary=False)
    assert result.status == "failed", result


# ---------------------------------------------------------------- the catalog


def test_the_catalog_carries_names_and_who_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N1, R4: the provider's names and the router's last answer reach the entry."""
    listing = ModelByokModelListing(
        provider="openrouter",
        outcome="listed",
        models=(
            ModelByokListedModel(id=ROUTER, name=ROUTER_NAME),
            ModelByokListedModel(id=PICKED, name=PICKED_NAME),
            ModelByokListedModel(id=FLINT, name=FLINT_NAME),
        ),
    )
    monkeypatch.setattr(
        model_catalog,
        "recalled_provider_listing",
        lambda *_a, **_k: (listing, datetime.now(UTC)),
    )
    rows = [
        {
            "provider": "openrouter",
            "set_up": True,
            "models": [ROUTER, FLINT],
            "model_tests": [
                {
                    "provider": "openrouter",
                    "status": "passed",
                    "tested_at": "2026-12-06T08:10:00+00:00",
                    "model": ROUTER,
                    "answered_by": PICKED,
                },
                {
                    "provider": "openrouter",
                    "status": "passed",
                    "tested_at": "2026-12-06T08:10:00+00:00",
                    "model": FLINT,
                },
            ],
        }
    ]
    index = ModelsDevIndex(
        models={}, fetched_at="2026-12-06T00:00:00+00:00", stale=False, error=None
    )
    router, flint = stored_entries(
        rows,
        index=index,
        deployment_of=lambda _p: "cloud",
        label_of=lambda _p, _s: "OpenRouter",
    )
    assert (router.model_id, router.display_name) == (ROUTER, ROUTER_NAME)
    assert router.router_answered_by == PICKED_NAME
    assert (flint.display_name, flint.router_answered_by) == (FLINT_NAME, None)


# ---------------------------------------------------------------- the screens


def _named(model: str, name: str, status: str = "ready", **update: object):
    return model_entry(model, status=status).model_copy(
        update={"display_name": name, **update}
    )


def _selection(router_status: str = "ready", answered: str | None = PICKED_NAME):
    return ModelTuiSelection(
        entries=(
            _named(FLINT, FLINT_NAME),
            _named(ROUTER, ROUTER_NAME, router_status, router_answered_by=answered),
            _named(NANO, NANO_NAME),
            model_entry(LOCAL, provider="local", url="http://127.0.0.1:8000"),
        )
    )


def _inside(line: str) -> str:
    """A screen line's text with panel borders and the scrollbar taken out."""
    # Amended 2026-12-23 (OMN-26620 AC192): at 80x24 the Details can have a scrollbar.
    line = re.sub(r"[│┃]|[▁▂▃▄▅▆▇█](?=│|$)", " ", line)
    return " ".join(line.split())


async def _views(pilot, read, keys: tuple[str, ...]) -> list[str]:
    """What ``read`` shows now and after each of ``keys``: a short window shows
    a long list a part at a time."""
    seen = [read()]
    for key in keys:
        await pilot.press(key)
        await settle(pilot, 3)
        seen.append(read())
    return seen


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_providers_shows_names_over_full_ids(size: tuple[int, int]) -> None:
    """N1, N2, R4 on the Providers panel."""
    the_app = app(chosen=_selection)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        views = await _views(pilot, lambda: _details(the_app), ("pagedown",) * 6)
        everything = "\n".join(views)
        lines = [_inside(line) for line in everything.splitlines()]
        assert not any(line in ("● free", "● free Ready") for line in lines), everything
        shown = next(
            (view for view in views if ROUTER_NAME in view and ROUTER in view), None
        )
        assert shown is not None, everything
        lines = [_inside(line) for line in shown.splitlines()]
        at = next(i for i, line in enumerate(lines) if ROUTER_NAME in line)
        assert lines[at].startswith("●"), shown
        after = lines[at + 1 :]
        if "Ready" not in lines[at]:  # a narrow panel puts the status under the name
            assert after[0] == "Ready", shown
            after = after[1:]
        assert after[0] == ROUTER, shown
        flat = " ".join(lines)
        assert (
            f"picks a free model each time · last answered by {PICKED_NAME}"
            in " ".join(_inside(line) for line in everything.splitlines())
        ), everything
        joined = "".join(everything.replace("│", "").split())
        for model, name in ((FLINT, FLINT_NAME), (NANO, NANO_NAME)):
            assert name.replace(" ", "") in joined, (name, everything)
            assert model in joined, (model, everything)
        del flat


async def test_providers_router_never_answered_says_only_what_it_is() -> None:
    """R4 before a test has passed."""
    the_app = app(chosen=lambda: _selection(answered=None))
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        flat = " ".join(_inside(line) for line in _details(the_app).splitlines())
        assert "picks a free model each time" in flat, flat
        assert "last answered by" not in flat, flat


async def test_a_router_failure_from_before_stays_until_tested() -> None:
    """R5: a stored failure is not rewritten."""
    the_app = app(chosen=lambda: _selection(router_status="failed", answered=None))
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "openrouter")
        lines = [_inside(line) for line in _details(the_app).splitlines()]
        row = next(
            line for line in lines if line.startswith("●") and ROUTER_NAME in line
        )
        assert "Not working" in row, lines


async def test_a_model_with_no_provider_name_shows_its_id_once() -> None:
    """N3 on the Providers panel."""
    the_app = app(chosen=_selection)
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await _go_to(pilot, the_app, "local")
        details = _details(the_app)
        assert details.count(LOCAL) == 1, details


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_models_page_shows_names_over_full_ids(size: tuple[int, int]) -> None:
    """N1, N2, N3 on the Models page."""
    the_app = app(chosen=_selection)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 10)
        lines = screen_lines(the_app)
        at = next(i for i, line in enumerate(lines) if ROUTER_NAME in line)
        assert ROUTER in lines[at + 1], "\n".join(lines)
        assert "Free Models Router" not in lines[at + 1], "\n".join(lines)
        joined = "".join("".join(lines).replace("│", "").split())
        for model in (FLINT, NANO):
            assert model in joined, (model, "\n".join(lines))
        shown = "\n".join(lines)
        assert shown.count(LOCAL) == 1, shown


@asynccontextmanager
async def _picker(size: tuple[int, int]):
    """The add window's model list for OpenRouter, the router first."""
    made, _backend = _app()
    listing = made._list_models

    def models(provider, key):
        result = listing(provider, key)
        first, second = result.models
        return result.model_copy(
            update={
                "models": (
                    first.model_copy(update={"id": ROUTER, "name": ROUTER_NAME}),
                    second.model_copy(update={"id": NANO, "name": NANO_NAME}),
                )
            }
        )

    made._list_models = models
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        yield pilot, made


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_the_picker_shows_names_over_full_ids(size: tuple[int, int]) -> None:
    """N1, N2 in the model picker; a long id folds whole, never cut (AC85)."""
    async with _picker(size) as (pilot, made):
        await settle(pilot, 5)
        views = await _views(pilot, lambda: screen_text(made), ("down",) * 4)
        shown = next((v for v in views if ROUTER_NAME in v), None)
        assert shown is not None, "\n".join(views)
        lines = shown.splitlines()
        at = next(i for i, line in enumerate(lines) if ROUTER_NAME in line)
        assert ROUTER in lines[at + 1], shown
        rows = made.screen.query_one("#found").query_one("#mt-rows")
        key = next(k for k in rows.rows if str(k.value).endswith(NANO))
        cell = next(
            c
            for c in rows.get_row(key)
            if "Nemotron" in getattr(getattr(c, "renderable", c), "plain", "")
        )
        lines = cell.renderable.plain.split("\n")
        at = next(i for i, line in enumerate(lines) if line.startswith("nvidia/"))
        assert "".join(lines[at:]) == NANO, lines
        assert " ".join(lines[:at]) == NANO_NAME, lines
        assert rows.rows[key].height == len(lines), (rows.rows[key].height, lines)
