# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A price that the provider's own list states is used before a fixed one (OMN-26688 AC20).

OpenRouter, OpenCode and OpenCode Go state prices in their model list. The runs here are
real local dispatches and the commands are the real ones; only the network is made here.
``_Net`` answers each request and counts it, so an extra request of a task is seen.

Failure modes, listed before the tests. "Guard" passes on the code before the change too:
  O1  a run is counted with a fixed price although the provider's list states another
  O2  guard: the charge that the provider reports no longer comes first
  O3  the menu and the run name another price for the same model, or the savings table
      counts a run at another price than its record does
  O4  a task sends a request besides the one to its model
  O5  a list that a command read is not kept, so a run does not know its prices
  O6  guard: keeping the list makes ``onex models add`` ask the provider a second time
  O7  a kept list older than 24 hours is not used, or is used without its date
  O8  ``onex models refresh-prices`` does not read the three lists, or sends a key
  P1  guard: "-1" (a price that varies) is read as a price
  P2  guard: one price without the other is read as the price
  P3  the list of one provider prices the same model name of another
  P4  guard: a damaged kept file stops the task
  P5  a refresh that is refused, that lists nothing, or whose list is larger than what
      may be read back, loses the earlier prices
  P6  guard: a stored run is counted again with today's price
  M1  the menu stands still, because each model without a price reads the registry again
  M2  a refresh that failed is told in a word of the code, or not as an error
  P9  "only free models" is set, and a model that is called free and has a price is used;
      or ``onex models list`` calls it free
P7 (the zero for Reflection AI) is held by test_omn26688_zero_price_unknown.py. The cloud
record is tested in tests/test_omn26688_live_prices_real_postgres.py.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import Mock

import httpx
import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers import model_catalog
from omnimarket.handlers.delegation_model_scope import DelegationModelScopeRefusedError
from omnimarket.handlers.routing import byok_model_discovery, byok_provider_backends
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.local_deployment import tenant_identity
from omnimarket.models.delegation.llm_cost_routing import ModelLlmModelRegistryLoader
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.priced_spend import (
    _catalogue_declares_free,
    historical_unpriced_zero,
    priced_spend,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_model_setup_effect.cli_catalog import refresh_prices_command
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    model_cost_class,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
    _detail_rows,
    provider_text,
)
from omnimarket.nodes.node_projection_delegation.handlers.byok_actual_cost import (
    byok_priced_actual_cost,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_run_savings_cost import (
    HandlerRunSavingsCost,
    ModelRunCall,
    ModelRunSavingsCostRequest,
)
from tests.unit.routing.test_omn26688_recorded_price import _ask, _Run, _source
from tests.unit.routing.test_omn26688_ten_providers import (
    _ANSWER,
    _MODEL,
    KEYED,
    _index,
    _Lists,
    _route,
    lists,
    state,
)

__all__ = ["lists", "state"]  # fixtures, used by name below

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

#: Dollars per 1M tokens, in and out, as each provider's own list states them here.
LISTED = {
    "openrouter": ("0.4", "0.8"),
    "opencode": ("1.2", "2.4"),
    "opencode-go": ("2", "4"),
}
#: A fixed price that must not win, and that no list states.
_FIXED = (Decimal(9), Decimal(9))
_TOKENS = (11, 22)
_HOUR = 3600
_KEY_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
_REAL_LIST_READ = byok_model_discovery.get_models_json

Prices = tuple[str | None, str | None]


def cost_of(prices: tuple[str, str] | tuple[Decimal, Decimal]) -> Decimal:
    """What a call of ``_TOKENS`` costs at these prices."""
    tokens_in, tokens_out = _TOKENS
    price_in, price_out = prices
    return (tokens_in * Decimal(price_in) + tokens_out * Decimal(price_out)) / Decimal(
        1_000_000
    )


def _row(provider: str, model: str, prices: Prices) -> dict[str, Any]:
    """One model as this provider's list states it. None leaves the price out."""
    sides = zip(("prompt", "completion"), ("input", "output"), prices, strict=True)
    if provider == "openrouter":  # dollars per token, as text
        pricing = {
            name: price if price == "-1" else str(Decimal(price) / 1_000_000)
            for name, _, price in sides
            if price is not None
        }
        return {
            "id": model,
            "pricing": pricing,
            "context_length": 90_000,
            "top_provider": {"max_completion_tokens": 77},
        }
    return {
        "id": model,
        "api": "openai",
        "owned_by": "opencode",
        "type": "chat",
        "limit": {"context": 90_000, "output": 77},
        "cost": {
            "text": {
                side: {"price": float(price)}
                for _, side, price in sides
                if price is not None
            }
        },
    }


class _Net:
    """The internet: each provider's list and its model, and every request it got."""

    def __init__(self) -> None:
        self.models: dict[str, dict[str, Prices]] = {
            provider: {_MODEL: prices} for provider, prices in LISTED.items()
        }
        self.sent: list[httpx.Request] = []
        self.refuse: dict[str, httpx.Response] = {}
        self.usage: dict[str, object] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.sent.append(request)
        url = str(request.url)
        for provider in LISTED:
            backend = resolve_byok_provider_backend(provider)
            assert backend is not None
            if url == backend.models_url:
                return self.refuse.get(provider) or httpx.Response(
                    200,
                    json={
                        "data": [
                            _row(provider, model, prices)
                            for model, prices in self.models[provider].items()
                        ]
                    },
                )
            if url == backend.endpoint_url:
                return self._answer(json.loads(request.content))
        return httpx.Response(404, json={"error": {"message": f"no page {url}"}})

    def _answer(self, asked: dict[str, Any]) -> httpx.Response:
        tokens = {"prompt_tokens": _TOKENS[0], "completion_tokens": _TOKENS[1]}
        return httpx.Response(
            200,
            json={
                "model": asked["model"],
                "choices": [{"message": {"content": _ANSWER}, "finish_reason": "stop"}],
                "usage": {**tokens, **self.usage},
            },
        )

    def urls(self) -> list[tuple[str, str]]:
        """Each request, without the question to ``/health`` whether the host is there,
        which a task asked before this change too. It is no list and has no key."""
        return [(r.method, str(r.url)) for r in self.sent if r.url.path != "/health"]


@pytest.fixture
def net(lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch) -> _Net:
    """The whole network, and one ONEX home for the commands and the runs."""
    found = _Net()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", found)
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _REAL_LIST_READ)
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: state)
    monkeypatch.setattr(
        tenant_identity, "default_evidence_db_path", lambda: state / "records.sqlite"
    )
    tenant_identity.reset_local_tenant_identity_cache()
    monkeypatch.setattr(dispatch, "RunStepRecorder", Mock())
    effect._health_cache.clear()
    return found


def _fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every model has a fixed price, as Z.AI's have today."""
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _FIXED
    )


def _add(provider: str, *models: str) -> None:
    (key,) = [p for p in KEYED if p.stored == provider]
    args = ["add", key.typed, *(a for m in models or (_MODEL,) for a in ("--model", m))]
    done = CliRunner().invoke(models_group, args, input=f"{key.key}\n")
    assert done.exit_code == 0, (done.output, done.exception)


def _show_menu(*providers: str) -> None:
    """The terminal app reads the provider's list, and keeps it."""
    for provider in providers:
        listing = model_catalog.list_and_remember_models(provider, "a made-up key")
        assert listing.outcome == "listed", listing.message


def _run(
    state: Path, monkeypatch: pytest.MonkeyPatch, provider: str, *, pinned: bool = True
) -> _Run:
    """One task on the provider's saved key, over the made-up network.

    ``pinned=False``: onex picks the model, as "only free models" needs. A task that
    names its model is not narrowed by that rule (OMN-21267).
    """
    port = dispatch.LocalDelegationDispatchPort(
        effect_handler=effect.HandlerLlmDelegationCall(),
        effect_process_boundary=False,
        evidence_db_path=state / "records.sqlite",
    )
    monkeypatch.setattr(port, "_quota_snapshot", Mock(return_value=None))
    monkeypatch.setattr(port, "_deliver_quota_observation", Mock())
    run = _ask(port, backend_id=_route(provider).backend_id if pinned else None)
    assert run.receipt["status"] == "completed", run.receipt
    return run


def _cost(run: _Run) -> Decimal | None:
    stored = run.row["cost_usd"]
    return None if stored is None else Decimal(str(stored))


def _kept(provider: str) -> Path:
    return model_catalog._listing_path(provider, model_catalog.onex_home())


def _age(provider: str, hours: int) -> str:
    """Make the kept list this old. Returns the date it then has."""
    then = time.time() - hours * _HOUR
    os.utime(_kept(provider), (then, then))
    return time.strftime("%Y-%m-%d", time.gmtime(then))


def _entry(provider: str, model: str = _MODEL) -> Any:
    """The row of a saved model, as the terminal app and ``onex models list`` build it."""
    (entry,) = model_catalog.stored_entries(
        [{"provider": provider, "set_up": True, "models": [model]}],
        index=model_catalog.EMPTY_INDEX,
        deployment_of=lambda _: "cloud",
        label_of=lambda name, _: name,
    )
    return entry


def _shown_price(entry: Any) -> tuple[Decimal | None, Decimal | None]:
    return entry.input_usd_per_million, entry.output_usd_per_million


def _decimals(prices: tuple[str, str]) -> tuple[Decimal, Decimal]:
    return Decimal(prices[0]), Decimal(prices[1])


def write_artifact(folder: Path, where: str, rows: dict[str, dict[str, Any]]) -> None:
    """Price, source and date of each provider's run, in one file for both records.

    ``OMN26688_LIVE_PRICES_FILE`` names a file to keep; without it, a temporary one."""
    path = Path(
        os.environ.get("OMN26688_LIVE_PRICES_FILE") or folder / "live-prices.json"
    )
    kept = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    kept.setdefault(where, {}).update(rows)
    path.write_text(json.dumps(kept, indent=2, sort_keys=True), encoding="utf-8")


# --------------------------------------------------------------- the order


@pytest.mark.parametrize("provider", LISTED)
def test_ac20_a_run_is_counted_at_the_price_of_the_providers_own_list(
    provider: str,
    net: _Net,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O1, O4, P3. All three lists are kept and state the same model at another price."""
    _fixed(monkeypatch)
    _add(provider)
    _show_menu(*LISTED)
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    net.sent.clear()

    run = _run(state, monkeypatch, provider)

    assert net.urls() == [("POST", backend.endpoint_url)]
    assert _cost(run) == cost_of(LISTED[provider])
    source, read_at = _source(run)
    assert source == provider
    assert read_at is not None
    write_artifact(
        tmp_path,
        "this computer",
        {
            provider: {
                "listed_usd_per_1m": LISTED[provider],
                "fixed_usd_per_1m": [str(p) for p in _FIXED],
                "cost_usd": str(_cost(run)),
                "source": source,
                "read_at": read_at,
            }
        },
    )


def test_ac20_the_list_wins_over_the_price_in_the_model_registry(
    lists: _Lists, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O1, as it is today: the registry has a fixed price for the first OpenRouter model."""
    (profile,) = [
        p
        for p in ModelLlmModelRegistryLoader().load().models.values()
        if p.provider == "openrouter" and p.pricing_per_1m_input > 0
    ]
    model = profile.model_name
    assert model is not None
    net.models["openrouter"] = {model: LISTED["openrouter"]}
    lists.models = [model]  # what the test call of ``onex models add`` answers with
    _add("openrouter", model)
    _show_menu("openrouter")
    run = _run(state, monkeypatch, "openrouter")
    assert run.row["model_name"] == model
    assert _cost(run) == cost_of(LISTED["openrouter"])
    assert _source(run)[0] == "openrouter"


def test_ac20_the_charge_that_the_provider_reports_stays_first(
    net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O2, guard."""
    net.usage = {"cost": 0.5}
    _add("openrouter")
    _show_menu("openrouter")
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == Decimal("0.5")
    assert _source(run) == ("provider_reported", None)


@pytest.mark.parametrize("listed", [True, False], ids=["kept list", "no list"])
@pytest.mark.parametrize("provider", LISTED)
def test_ac20_the_savings_table_counts_a_run_at_the_price_of_its_record(
    provider: str, listed: bool, net: _Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O3. Without a kept list both use the fixed price; that half is a guard."""
    _fixed(monkeypatch)
    if listed:
        _show_menu(provider)
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    call = ModelRunCall(
        tier=TENANT_OVERLAY_TIER_NAME,
        backend_id=backend.backend_id,
        endpoint_url=backend.endpoint_url,
        model=_MODEL,
        tokens=_TOKENS,
    )
    savings = HandlerRunSavingsCost().handle(ModelRunSavingsCostRequest(calls=(call,)))
    record = byok_priced_actual_cost(
        backend_id=backend.backend_id,
        endpoint_url=backend.endpoint_url,
        model_name=_MODEL,
        prompt_tokens=_TOKENS[0],
        completion_tokens=_TOKENS[1],
    )
    assert savings.cost_usd == cost_of(LISTED[provider] if listed else _FIXED)
    assert record is not None
    assert savings.cost_usd == Decimal(str(record))


@pytest.mark.parametrize("provider", ["openrouter", "glm", "anthropic"])
def test_ac20_the_menu_names_the_price_that_a_run_is_counted_at(
    provider: str, net: _Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O3. Z.AI and Anthropic state no price in a list: the menu then shows the fixed one."""
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    if provider in LISTED:
        _fixed(monkeypatch)
        _show_menu(provider)
        model, price = _MODEL, _decimals(LISTED[provider])
    else:
        stated = next(p for p in backend.model_prices if p.input_per_1m_usd > 0)
        model = stated.model_name
        price = stated.input_per_1m_usd, stated.output_per_1m_usd
    assert _shown_price(_entry(provider, model)) == price


# ------------------------------------------------------- the commands keep the list


def test_ac20_a_long_menu_reads_the_model_registry_once(
    net: _Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1: OpenAI states no price, so each of its models asks for the fixed one."""
    reads: list[int] = []
    load = ModelLlmModelRegistryLoader.load

    def counted(self: ModelLlmModelRegistryLoader) -> Any:
        reads.append(1)
        return load(self)

    monkeypatch.setattr(ModelLlmModelRegistryLoader, "load", counted)
    for number in range(20):
        _entry("openai", f"made-up-{number}")
    assert len(reads) <= 1


@pytest.mark.parametrize("provider", LISTED)
def test_ac20_the_command_keeps_the_list_that_it_read(
    provider: str, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O5, O6. The terminal app was never opened, and nobody else states a price."""
    _add(provider)
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    assert net.urls().count(("GET", backend.models_url)) == 1
    net.sent.clear()
    run = _run(state, monkeypatch, provider)
    assert net.urls() == [("POST", backend.endpoint_url)]
    assert _cost(run) == cost_of(LISTED[provider])
    assert _source(run)[0] == provider


def _models_url(provider: str) -> str:
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    return str(backend.models_url)


def _refresh() -> Any:
    return CliRunner().invoke(refresh_prices_command, ["--json"])


def test_ac20_refresh_prices_reads_the_three_public_lists_without_a_key(
    net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O8, and a run after it is counted at the new price."""
    _add("openrouter")
    _show_menu("openrouter")
    net.models["openrouter"] = {_MODEL: ("5", "7")}
    net.sent.clear()
    done = _refresh()
    assert done.exit_code == 0, (done.output, done.exception)
    rows = [resolve_byok_provider_backend(p) for p in LISTED]
    wanted = [("GET", row.models_url) for row in rows if row is not None]
    assert len(wanted) == len(LISTED)
    assert sorted(net.urls()) == sorted(wanted)
    for request in net.sent:
        assert not _KEY_HEADERS & {name.lower() for name in request.headers}
    said = json.loads(done.stdout)["provider_lists"]
    assert {name: row["error"] for name, row in said.items()} == dict.fromkeys(LISTED)
    assert _cost(_run(state, monkeypatch, "openrouter")) == cost_of(("5", "7"))


# ----------------------------------------------------------------- an old kept list


def test_ac20_a_list_of_25_hours_is_used_and_named_with_its_date(
    net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O7: the price and the size, in the run and in the menu."""
    _fixed(monkeypatch)
    _add("openrouter")
    _show_menu("openrouter")
    day = _age("openrouter", 25)
    net.sent.clear()

    run = _run(state, monkeypatch, "openrouter")

    assert [method for method, _ in net.urls()] == ["POST"]
    assert _cost(run) == cost_of(LISTED["openrouter"])
    source, read_at = _source(run)
    assert source == f"openrouter, price of {day}"
    assert str(read_at).startswith(day)
    assert json.loads(net.sent[-1].content)["max_tokens"] == 77

    entry = _entry("openrouter")
    assert _shown_price(entry) == _decimals(LISTED["openrouter"])
    assert entry.context_tokens == 90_000
    assert entry.provider_list_expired
    rows = [value for _, value in _detail_rows(entry, "OpenRouter")]
    assert sum(f"price of {day}" in str(value) for value in rows) == 2, rows


def test_ac20_a_list_of_today_has_no_date_beside_its_price(net: _Net) -> None:
    """O7, guard: the date marks an old price."""
    _show_menu("openrouter")
    rows = [value for _, value in _detail_rows(_entry("openrouter"), "OpenRouter")]
    assert not any("price of" in str(value) for value in rows), rows


@pytest.mark.parametrize("model", [_MODEL, "vendor/not-in-the-list"])
def test_ac20_the_row_that_says_the_list_has_expired_says_when_it_was_read(
    model: str, net: _Net
) -> None:
    """The date in the row itself, also for a model that the old list does not name."""
    _show_menu("openrouter")
    day = _age("openrouter", 25)
    row = provider_text(_entry("openrouter", model), "OpenRouter").plain
    assert row.endswith(f"  provider list expired, read {day}"), row


def test_ac20_the_row_says_nothing_about_a_list_of_today(net: _Net) -> None:
    """Guard: the words and the date are there only once the list is old."""
    _show_menu("openrouter")
    assert provider_text(_entry("openrouter"), "OpenRouter").plain.endswith(
        "OpenRouter"
    )


_REFUSALS: dict[str, Callable[[], httpx.Response]] = {
    "error 500": lambda: httpx.Response(500, json={"error": {"message": "made up"}}),
    "wants a key": lambda: httpx.Response(401, json={"error": {"message": "made up"}}),
    "not JSON": lambda: httpx.Response(200, text="<html>made up</html>"),
    "empty list": lambda: httpx.Response(200, json={"data": []}),
}


_REFUSAL_WORDS = {
    "error 500": "no usable answer",
    "wants a key": "it now asks for a key",
    "not JSON": "no usable answer",
    "empty list": "it names no model",
}


@pytest.mark.parametrize("case", _REFUSALS)
def test_ac20_a_refused_refresh_keeps_the_earlier_prices_and_says_so(
    case: str, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5. The two other lists are renewed all the same."""
    _add("openrouter")
    _show_menu(*LISTED)
    day = _age("openrouter", 25)
    _age("opencode", 25)
    before = _kept("openrouter").read_bytes()
    net.refuse = {"openrouter": _REFUSALS[case]()}

    done = _refresh()

    assert done.exit_code == 1, done.output
    said = json.loads(done.stdout)["provider_lists"]
    assert said["openrouter"]["error"] == _REFUSAL_WORDS[case]
    assert said["openrouter"]["read_at"].startswith(day)
    assert said["opencode"]["error"] is None
    assert not model_catalog.provider_listing_expired("opencode")
    assert _kept("openrouter").read_bytes() == before
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == cost_of(LISTED["openrouter"])
    assert _source(run)[0] == f"openrouter, price of {day}"


def test_ac20_an_empty_answer_in_the_menu_keeps_the_earlier_prices(net: _Net) -> None:
    """P5: the menu keeps what it reads too, and an empty list is no list."""
    _show_menu("openrouter")
    before = _kept("openrouter").read_bytes()
    net.refuse = {"openrouter": _REFUSALS["empty list"]()}
    model_catalog.list_and_remember_models("openrouter", "made-up-key")
    assert net.urls()[-1][0] == "GET"
    assert _kept("openrouter").read_bytes() == before


def _limit(monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    settings = model_catalog.catalog_config()["provider_listing"]
    monkeypatch.setitem(settings, "max_bytes", size)


_READERS: dict[str, Callable[[], object]] = {
    "refresh-prices": lambda: _refresh(),
    "the menu": lambda: _show_menu("openrouter"),
    "models add": lambda: _add("openrouter"),
}


@pytest.mark.parametrize("reader", _READERS)
def test_ac20_a_list_that_is_too_large_keeps_the_earlier_prices(
    reader: str, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5, for each command that keeps a list. None of them breaks."""
    _add("openrouter")
    day = _age("openrouter", 25)
    before = _kept("openrouter").read_bytes()
    _limit(monkeypatch, len(before))
    net.models["openrouter"] = {_MODEL: ("5", "7"), "vendor/one-more": ("5", "7")}
    net.sent.clear()

    _READERS[reader]()

    assert ("GET", _models_url("openrouter")) in net.urls()
    assert _kept("openrouter").read_bytes() == before
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == cost_of(LISTED["openrouter"])
    assert _source(run)[0] == f"openrouter, price of {day}"


def test_ac20_refresh_prices_says_that_a_list_is_too_large(
    net: _Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5: it is told as not renewed, with the date of the list that stays."""
    _show_menu("openrouter")
    day = _age("openrouter", 25)
    _limit(monkeypatch, _kept("openrouter").stat().st_size)
    net.models["openrouter"] = {_MODEL: ("5", "7"), "vendor/one-more": ("5", "7")}

    done = CliRunner().invoke(refresh_prices_command, [])

    assert done.exit_code == 1, done.output
    (line,) = [x for x in done.stderr.splitlines() if "OpenRouter" in x]
    assert "OpenRouter" not in done.stdout
    assert "could not be renewed (not kept: the list is too large)" in line
    assert f"the list read at {day}" in line


def test_ac20_a_list_of_exactly_the_limit_is_kept(
    net: _Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard: what may be read is also kept, so writer and reader share one limit."""
    _show_menu("openrouter")
    _age("openrouter", 25)
    _limit(monkeypatch, _kept("openrouter").stat().st_size)
    _show_menu("openrouter")
    assert not model_catalog.provider_listing_expired("openrouter")
    assert model_catalog.recalled_provider_listing("openrouter") is not None


@pytest.mark.parametrize("damage", ["half", "not a list", "no file", "a folder"])
def test_ac20_a_damaged_kept_list_costs_the_price_and_not_the_task(
    damage: str, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P4, guard. The next price in the order counts."""
    _fixed(monkeypatch)
    _add("openrouter")
    _show_menu("openrouter")
    path = _kept("openrouter")
    whole = path.read_bytes()
    path.unlink()
    if damage == "half":
        path.write_bytes(whole[: len(whole) // 2])
    elif damage == "not a list":
        path.write_bytes(b'{"provider": "openrouter", "models": 5}')
    elif damage == "a folder":
        path.mkdir()
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == cost_of(_FIXED)
    assert _source(run)[0] == "byok_provider_backends"


def test_ac20_a_kept_list_of_another_provider_is_not_used(
    net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: the file of OpenRouter holds the list of OpenCode."""
    _fixed(monkeypatch)
    _add("openrouter")
    _show_menu("opencode")
    _kept("openrouter").write_bytes(_kept("opencode").read_bytes())
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == cost_of(_FIXED)


# --------------------------------------------------------- lists without a whole price

_PARTIAL: dict[str, Prices] = {
    "varies": ("-1", "-1"),
    "only in": ("0.4", None),
    "only out": (None, "0.8"),
    "none": (None, None),
}


@pytest.mark.parametrize("fixed", [True, False], ids=["fixed price", "no other price"])
@pytest.mark.parametrize("case", _PARTIAL)
def test_ac20_a_list_without_both_prices_states_no_price(
    case: str,
    fixed: bool,
    net: _Net,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1, P2, guard: the next whole price counts, else the cost is unknown."""
    if fixed:
        _fixed(monkeypatch)
    net.models["openrouter"] = {_MODEL: _PARTIAL[case]}
    _add("openrouter")
    _show_menu("openrouter")
    run = _run(state, monkeypatch, "openrouter")
    assert _cost(run) == (cost_of(_FIXED) if fixed else None)
    assert _source(run)[0] == ("byok_provider_backends" if fixed else None)


# -------------------------------------------------------------------- free or paid


def _free_named() -> str:
    """The first model that OpenRouter's row calls free by its name."""
    backend = resolve_byok_provider_backend("openrouter")
    assert backend is not None
    known = json.loads(
        (
            Path(model_catalog.__file__).parents[1]
            / "data/model_prices/model_price_list.v1.json"
        ).read_text(encoding="utf-8")
    )["providers"]["openrouter"]
    return min(
        str(model)
        for model in known
        if any(
            "free" in preference.tags and preference.generation_of(model) is not None
            for preference in backend.model_preference
        )
    )


class _Case(NamedTuple):
    listed: Prices | None  #: what the list states for the model; None: no kept list
    free: bool


_FREE_CASES = {
    "a price": _Case(("0.4", "0.8"), False),
    "a price on one side": _Case(("0", "0.8"), False),
    "only one price": _Case(("0.4", None), False),
    "zero": _Case(("0", "0"), True),
    "varies": _Case(("-1", "-1"), True),
    "no list": _Case(None, True),
}


@pytest.mark.parametrize("case", _FREE_CASES)
def test_ac20_only_free_models_refuses_a_free_name_that_has_a_price(
    case: str, lists: _Lists, net: _Net, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P9: nothing is sent, so nobody pays. Guard: without a price the name counts."""
    model = _free_named()
    listed, free = _FREE_CASES[case]
    net.models["openrouter"] = {model: listed or ("0", "0")}
    lists.models = [model]
    _add("openrouter", model)
    if listed is None:
        _kept("openrouter").unlink(missing_ok=True)
    else:
        _show_menu("openrouter")
    done = CliRunner().invoke(models_group, ["only", "free"])
    assert done.exit_code == 0, (done.output, done.exception)
    net.sent.clear()
    if free:
        _run(state, monkeypatch, "openrouter", pinned=False)
        assert [method for method, _ in net.urls()] == ["POST"]
        return
    with pytest.raises(DelegationModelScopeRefusedError, match=re.escape(model)):
        _run(state, monkeypatch, "openrouter", pinned=False)
    assert net.urls() == []


@pytest.mark.parametrize("case", _FREE_CASES)
def test_ac20_the_list_of_models_calls_it_free_or_paid_by_the_same_rule(
    case: str, net: _Net
) -> None:
    """P9: the word in ``onex models list``."""
    model = _free_named()
    listed, free = _FREE_CASES[case]
    if listed is not None:
        net.models["openrouter"] = {model: listed}
        _show_menu("openrouter")
    assert model_cost_class("openrouter", model) == ("free" if free else "paid")


# -------------------------------------------------------------------- stored runs


@pytest.mark.parametrize("today", [("0", "0"), ("50", "70")], ids=["free", "dearer"])
@pytest.mark.parametrize("named", [True, False], ids=["with source", "older record"])
def test_ac20_a_stored_run_keeps_its_cost_when_the_list_changes(
    named: bool,
    today: tuple[str, str],
    net: _Net,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P6, guard. An older record does not say where its price came from."""
    index = _index({("openrouter", _MODEL): 0.4})
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    net.models["openrouter"] = {_MODEL: (None, None)}
    _add("openrouter")
    run = _run(state, monkeypatch, "openrouter")
    row = dict(run.row)
    if not named:
        row.update(price_source=None, price_read_at=None)
    before = priced_spend(row)
    assert before == cost_of(("0.4", "0.4"))

    net.models["openrouter"] = {_MODEL: today}
    _show_menu("openrouter")

    assert priced_spend(row) == before


@pytest.mark.parametrize("today", [("0", "0"), ("50", "70")], ids=["free", "dearer"])
def test_ac20_a_stored_zero_stays_unknown_when_the_list_changes(
    today: tuple[str, str], net: _Net
) -> None:
    """P6, guard: a zero that no price stood behind is not made free by today's list."""

    def unknown() -> bool:
        # The answer is remembered for as long as one command runs; ask as a new one does.
        _catalogue_declares_free.cache_clear()
        return historical_unpriced_zero(
            0,
            "no_cost_model",
            "tenant_overlay",
            "",
            None,
            _MODEL,
            _route_id("openrouter"),
        )

    assert unknown()
    net.models["openrouter"] = {_MODEL: today}
    _show_menu("openrouter")
    assert unknown()


def _route_id(provider: str) -> str:
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    return backend.backend_id
