# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One entry in the data is a whole provider: listed, found and set up (OMN-26620 AC14).

An independent review of 26 December found that a new provider needed two entries: one with its
address, and one for the list. Failure modes:
O1  A new provider with its one entry is not in the list, stands in the wrong place, or the
    search does not find it.
O2  It is in the list, and adding its key fails, for nothing says where the key goes.
O3  An entry that does not say "offered" shows up in the list.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.handlers.routing import byok_catalog_providers
from omnimarket.nodes.node_onex_setup_effect.models import model_setup_provider_traits
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    _listed_picker,
    setup_provider_traits,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
    until,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_ENTRY = """\
schema_version: byok_catalog_added_providers.v1
providers:
  - id: middlewood
    name: Middlewood
    api: https://api.middlewood.example/v1
    doc: https://docs.middlewood.example/keys
    source: https://docs.middlewood.example/api
    read_on: "2026-12-26"
    offered: {offered}
"""


@pytest.fixture
def entry(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    """The data file with one entry more, and no other change."""
    path = tmp_path / "added.yaml"
    path.write_text(_ENTRY.format(offered=getattr(request, "param", "true")))
    caches = (
        byok_catalog_providers.load_byok_catalog_added_providers,
        byok_catalog_providers.load_byok_catalog_providers,
        _listed_picker,
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(byok_catalog_providers, "ADDED_PROVIDERS_PATH", path)
        # The folder's conftest shortens this list; here the real one is meant.
        patch.setattr(model_setup_provider_traits, "_listed_picker", _listed_picker)
        for cache in caches:
            cache.cache_clear()
        yield path
    for cache in caches:
        cache.cache_clear()


@pytest.mark.parametrize("window", [(80, 24), (140, 40)])
async def test_ac14_one_entry_puts_a_provider_into_the_list(
    entry: Path, window: tuple[int, int]
) -> None:
    """O1."""
    made = app()
    async with made.run_test(size=window) as pilot:
        await start(pilot)
        await command(pilot, "config")
        assert await until(pilot, lambda: "AVAILABLE TO ADD" in screen_text(made))
        await settle(pilot, 6)
        rest = screen_text(made).split("AVAILABLE TO ADD")[1]
        labels = {one.label for one in setup_provider_traits().offered()}
        assert "Middlewood" in labels
        listed = [
            name
            for row in rest.splitlines()
            if (name := row.strip(" │▌").split("  ")[0]) in labels
        ]
        assert "Middlewood" in listed, screen_text(made)
        assert listed == sorted(listed, key=str.casefold)
        await pilot.press(*"middle")
        await settle(pilot, 6)
        assert "Middlewood" in screen_text(made)
        assert "Anthropic" not in screen_text(made)


@pytest.mark.parametrize("entry", ["false"], indirect=True)
def test_ac14_an_entry_that_is_not_offered_stays_out_of_the_list(entry: Path) -> None:
    """O3."""
    assert "middlewood" not in {p.provider for p in setup_provider_traits().offered()}


_A_PERSON_ADDS_IT = """\
import asyncio, json, sys
from pathlib import Path
from omnimarket.handlers.routing import byok_catalog_providers
byok_catalog_providers.ADDED_PROVIDERS_PATH = Path(sys.argv[1])
from click.testing import CliRunner
from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_provider_backends import resolve_byok_provider_backend
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
asked, pinned = [], []
def models(*, url, **_):
    asked.append(url)
    return {"data": [{"id": "fixture-model-1", "object": "model"}]}
def delegate(backend_id):
    pinned.append(backend_id)
    receipt = Path.home() / "receipt.json"
    receipt.write_text(json.dumps({"status": "success", "backend_id": backend_id, "model": "fixture-model-1"}))
    return 0, '{"status": "success"}\\n', f"delegate artifacts: {receipt}"
byok_model_discovery.get_models_json = models
handler_model_setup.run_pinned_delegation = delegate
added = CliRunner().invoke(models_group, ["add", "middlewood", "--model", "fixture-model-1"], input=sys.argv[2] + "\\n")
listed = CliRunner().invoke(models_group, ["list"])
route = resolve_byok_provider_backend("middlewood")
print("RESULT" + json.dumps({"code": added.exit_code, "said": added.output, "listed": listed.output,
    "asked": asked, "pinned": pinned, "goes_to": route.endpoint_url if route else None}))
"""


def test_ac14_the_one_entry_is_enough_to_set_the_provider_up(
    entry: Path, tmp_path: Path
) -> None:
    """O2: in a process of its own, for names are also read when onex starts."""
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "PYTHONPATH", "LANG")}
    done = subprocess.run(
        [sys.executable, "-c", _A_PERSON_ADDS_IT, str(entry), "sk-" + "Zq8" * 14],
        env={**env, "HOME": str(home), "TMPDIR": str(tmp_path)},
        cwd=home,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert "RESULT" in done.stdout, done.stdout + done.stderr
    said = json.loads(done.stdout.split("RESULT")[1])
    assert said["code"] == 0, said
    assert said["goes_to"] == "https://api.middlewood.example/v1/chat/completions"
    assert set(said["asked"]) == {"https://api.middlewood.example/v1/models"}, said
    assert said["pinned"] == ["byok-middlewood"], said
    assert "Middlewood" in said["listed"], said
