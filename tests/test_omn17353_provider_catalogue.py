# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17353: the customer-facing provider catalogue is exactly the handler-backed set.

Launch rule (beta requirements r4 §2.4 / §2.5, axiom 2): local models by
default, bring-your-own key for any provider we ship a handler for. The axiom's
third clause, that Claude is never a delegation target, was lifted for customer
keys by operator ruling 2026-10-11T15:05:50Z (OMN-20990): ``anthropic`` is now an
offered customer-only provider. Until this ticket nothing asserted the
customer-visible catalogue (``configs/byok_provider_backends.v1.yaml``, the
only authority that mints a BYOK route — OMN-17372) matched that shape in
EITHER direction.

The gate is bidirectional and declared, never inferred:

* every house-keyed cloud rung in ``bifrost_delegation.yaml`` (a backend that
  carries a ``secret_ref``) names a provider slug; that slug must be either
  OFFERED (a ``providers`` row) or DECLARED NOT OFFERED (a ``not_offered`` row
  carrying a reason and a ticket). A rung added without either fails here.
* every ``providers`` row and every ``not_offered`` row must be backed by a
  rung. A catalogue row addressing a provider the platform has no backend for
  fails here.
* ``anthropic`` is offered as a customer-only row (OMN-20990), and no house
  platform rung is a Claude rung: the platform holds no Anthropic key.
* no row may carry a ``secret_ref`` — a house key on the customer path is
  impossible by construction, not by review.
* every offered provider id is accepted by the intake request model.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers.routing import byok_provider_backends as mod
from omnimarket.handlers.routing.byok_provider_backends import (
    CATALOG_PATH,
    ByokCatalogError,
    ModelByokProviderBackend,
    catalogue_parity_gap,
    customer_provider_catalogue,
    house_keyed_provider_slugs,
    load_byok_not_offered_providers,
    load_byok_plan_catalog,
    load_byok_provider_catalog,
)
from omnimarket.projection.credential_publisher import (
    ModelInferenceCredentialCreateRequest,
)

pytestmark = pytest.mark.unit

BIFROST_CONTRACT_PATH = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "configs"
    / "bifrost_delegation.yaml"
)


def _platform_backends() -> list[dict[str, Any]]:
    payload = yaml.safe_load(BIFROST_CONTRACT_PATH.read_text(encoding="utf-8"))
    backends = [b for b in payload.get("backends", []) if isinstance(b, dict)]
    assert backends, "bifrost_delegation.yaml declared no backends"
    return backends


def _catalogue_text(**overrides: Any) -> str:
    """The live catalogue with top-level keys replaced — a mutation fixture."""
    payload = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    payload.update(overrides)
    return yaml.safe_dump(payload, sort_keys=False)


@pytest.fixture(autouse=True)
def _fresh_caches() -> Any:
    load_byok_provider_catalog.cache_clear()
    load_byok_not_offered_providers.cache_clear()
    yield
    load_byok_provider_catalog.cache_clear()
    load_byok_not_offered_providers.cache_clear()


class TestHandlerBackedSetDerivation:
    def test_house_keyed_slugs_come_from_the_secret_ref_not_the_backend_id(
        self,
    ) -> None:
        slugs = house_keyed_provider_slugs(
            [
                {"backend_id": "cloud-x", "secret_ref": "llm.openrouter.api_key"},
                {"backend_id": "local-coder"},  # keyless local rung: not BYOK-shaped
                {"backend_id": "cloud-y", "secret_ref": "llm.vertex.access_token"},
            ]
        )
        assert slugs == frozenset({"openrouter", "vertex"})

    def test_a_house_secret_ref_off_the_llm_slug_shape_fails_closed(self) -> None:
        with pytest.raises(ByokCatalogError, match=r"llm\.<provider>"):
            house_keyed_provider_slugs(
                [{"backend_id": "cloud-z", "secret_ref": "OPENROUTER_API_KEY"}]
            )

    def test_the_shipped_contract_yields_a_non_empty_house_keyed_set(self) -> None:
        # Positive control for every zero-gap assertion below.
        assert "openrouter" in house_keyed_provider_slugs(_platform_backends())


def _customer_only_providers() -> frozenset[str]:
    """Providers every one of whose plans mirrors no house rung (OMN-17373).

    The platform holds no key for these (OpenAI), so no house-keyed rung can back
    them. They are exempt from the handler-backed parity direction only; the
    endpoint check (no bifrost rung addresses a customer-only endpoint) in
    test_omn17372_byok_routing_overlay_bridge.py still binds them.
    """
    mirrored: dict[str, bool] = {}
    for backend in load_byok_plan_catalog().values():
        mirrored[backend.provider] = (
            mirrored.get(backend.provider, False) or backend.mirrors_house_rung
        )
    return frozenset(
        provider for provider, any_mirror in mirrored.items() if not any_mirror
    )


class TestCatalogueIsExactlyTheHandlerBackedSet:
    def test_openai_is_a_customer_only_provider(self) -> None:
        # Positive control for the exemption: it must name openai and nothing
        # that a house rung backs.
        assert "openai" in _customer_only_providers()
        assert "anthropic" in _customer_only_providers()
        assert not _customer_only_providers() & house_keyed_provider_slugs(
            _platform_backends()
        )

    def test_every_house_keyed_rung_is_offered_or_declared_not_offered(
        self,
    ) -> None:
        gap = catalogue_parity_gap(
            house_keyed_provider_slugs(_platform_backends()),
            offered=set(customer_provider_catalogue()) - _customer_only_providers(),
            not_offered=tuple(load_byok_not_offered_providers()),
        )
        assert gap.missing_from_catalogue == (), (
            "bifrost_delegation.yaml ships a house-keyed rung for "
            f"{gap.missing_from_catalogue} that the customer catalogue neither "
            "offers nor declares not-offered. Add a `providers` row (with a "
            "zero-cost default) or a `not_offered` row carrying a ticket."
        )
        assert gap.unbacked_in_catalogue == (), (
            f"{CATALOG_PATH.name} names {gap.unbacked_in_catalogue}, which no "
            "rung in bifrost_delegation.yaml backs; a catalogue row must never "
            "address a backend that does not exist."
        )

    def test_a_rung_added_without_a_catalogue_row_fails(self) -> None:
        # Negative control: the gate must see a new house-keyed rung.
        backends = [*_platform_backends(), {"secret_ref": "llm.newprov.api_key"}]
        gap = catalogue_parity_gap(
            house_keyed_provider_slugs(backends),
            offered=customer_provider_catalogue(),
            not_offered=tuple(load_byok_not_offered_providers()),
        )
        assert gap.missing_from_catalogue == ("newprov",)

    def test_a_catalogue_row_with_no_backend_fails(self) -> None:
        gap = catalogue_parity_gap(
            house_keyed_provider_slugs(_platform_backends()),
            offered=(
                *(set(customer_provider_catalogue()) - _customer_only_providers()),
                "nobackend",
            ),
            not_offered=tuple(load_byok_not_offered_providers()),
        )
        assert gap.unbacked_in_catalogue == ("nobackend",)

    def test_offered_and_not_offered_are_disjoint_in_the_file(
        self, tmp_path: Path
    ) -> None:
        offered = next(iter(customer_provider_catalogue()))
        both = tmp_path / "both.yaml"
        both.write_text(
            _catalogue_text(
                not_offered=[
                    {"provider": offered, "reason": "x", "ticket": "OMN-17353"}
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(ByokCatalogError, match="both offered and not_offered"):
            mod._read_not_offered(both)

    def test_every_offered_provider_mirrors_a_rung_carrying_its_own_slug(
        self,
    ) -> None:
        """The endpoint/model a provider's mirrored rows address is the rung
        whose house secret_ref names the same provider — the slug convention is
        asserted, not assumed.

        OMN-20157: a provider can declare a customer-only plan that mirrors no
        house rung (the z.ai general API, the customer default) beside a plan
        that does (the Coding Plan, detection-only). The provider is handler-backed
        when at least one of its plans mirrors a rung, and every plan that claims
        to mirror one must mirror a rung of its own provider.
        """
        backends = _platform_backends()
        by_provider: dict[str, list[ModelByokProviderBackend]] = {}
        for backend in load_byok_plan_catalog().values():
            by_provider.setdefault(backend.provider, []).append(backend)
        assert by_provider, "positive control: the plan catalogue must not be empty"
        for provider, rows in by_provider.items():
            if provider in _customer_only_providers():
                continue
            mirroring = [row for row in rows if row.mirrors_house_rung]
            assert mirroring, f"{provider!r} mirrors no rung"
            for backend in mirroring:
                mirrored = [
                    b for b in backends if b.get("endpoint_url") == backend.endpoint_url
                ]
                if not mirrored:
                    # OMN-20173: the platform GLM Coding Plan rung is PARKED (null
                    # endpoint) because the plan's terms bar direct API use from
                    # our own systems. The customer row still mirrors that declared
                    # rung by provider slug (OMN-20157: rows pin no model).
                    mirrored = [
                        b
                        for b in backends
                        if b.get("endpoint_url") is None
                        and b.get("endpoint_url_env")
                        and b.get("provider") == provider
                    ]
                assert mirrored, f"{provider!r} plan {backend.plan!r} mirrors no rung"
                assert set(house_keyed_provider_slugs(mirrored)) == {provider}, (
                    f"{provider!r} mirrors rung(s) whose house secret_ref names a "
                    "different provider"
                )

    def test_not_offered_rows_carry_a_ticket_each(self) -> None:
        rows = load_byok_not_offered_providers()
        assert rows, "expected at least one declared not-offered house-keyed provider"
        for provider, row in rows.items():
            assert re.fullmatch(r"OMN-\d+", row.ticket), (provider, row.ticket)
            assert row.reason.strip()

    def test_customer_provider_catalogue_is_sorted_non_empty_and_lowercase(
        self,
    ) -> None:
        catalogue = customer_provider_catalogue()
        assert catalogue
        assert list(catalogue) == sorted(catalogue)
        assert all(p == p.lower() for p in catalogue)
        assert "openrouter" in catalogue

    def test_catalogue_includes_byok_catalog_providers(self) -> None:
        from omnimarket.handlers.routing.byok_catalog_providers import (
            load_byok_catalog_providers,
        )
        from omnimarket.handlers.routing.provider_feature_flags import (
            provider_turned_off,
        )

        catalog_provs = {
            pid: p
            for pid, p in load_byok_catalog_providers().items()
            if provider_turned_off(pid) is None
        }
        assert catalog_provs, (
            "byok_catalog_providers.yaml must ship at least one provider"
        )
        catalogue = customer_provider_catalogue()
        missing = set(catalog_provs) - set(catalogue)
        assert not missing, (
            f"catalog providers {missing} missing from customer_provider_catalogue()"
        )


#: The house platform has no Anthropic key and no Claude rung. That rule is about
#: the PLATFORM contract and still holds; only the customer catalogue's refusal
#: of an Anthropic key was lifted (operator ruling 2026-10-11T15:05:50Z, OMN-20990).
_CLAUDE_RUNG_PATTERN = re.compile(r"anthropic|claude", re.IGNORECASE)


class TestAnthropicIsACustomerOnlyProvider:
    """OMN-20990: the provider list offers Anthropic keys, as a customer surface."""

    def test_anthropic_is_offered(self) -> None:
        assert "anthropic" in customer_provider_catalogue()

    def test_the_anthropic_row_mirrors_no_house_rung(self) -> None:
        rows = [
            row
            for (provider, _plan), row in load_byok_plan_catalog().items()
            if provider == "anthropic"
        ]
        # OMN-20910: two plans on the same account. Amended 2026-12-06 (OMN-26620
        # Amendment 23, item 13): the native Messages row is now the default
        # plan; the OpenAI-compatible row is named explicitly ("api").
        assert [row.backend_id for row in rows] == [
            "byok-anthropic",
            "byok-anthropic-native",
        ]
        assert [row.default_plan for row in rows] == [False, True]
        assert all(row.mirrors_house_rung is False for row in rows)
        assert all(row.customer_routable is True for row in rows)

    def test_the_loader_accepts_a_claude_provider_row(self, tmp_path: Path) -> None:
        """The loader no longer refuses a provider id for naming Claude."""
        live = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
        row = next(r for r in live["providers"] if r["provider"] == "anthropic")
        renamed = {**row, "provider": "claude", "backend_id": "byok-claude"}
        catalogue = tmp_path / "claude.yaml"
        catalogue.write_text(
            _catalogue_text(providers=[*live["providers"], renamed]),
            encoding="utf-8",
        )
        assert "claude" in mod._read_catalog(catalogue)

    def test_anthropic_is_not_declared_not_offered(self) -> None:
        assert "anthropic" not in load_byok_not_offered_providers()


class TestNoHouseClaudeRung:
    def test_no_platform_rung_is_a_claude_rung(self) -> None:
        # "not as a default, not as a fallback": the platform contract the
        # catalogue mirrors has no Anthropic surface either.
        # OMN-20287: RULING 2026-10-05T22:27:48Z (decision D1) amends INV-064
        # so Claude Code may be a house-only delegation backend on the internal
        # surface. Such a backend is a declared `kind: harness` rung that no
        # customer reaches (INV-068); it is exempt here only when it declares
        # exactly that, and every other platform rung keeps the rule.
        for b in _platform_backends():
            if b.get("kind") == "harness":
                assert b.get("surface") == "internal", b.get("backend_id")
                assert b.get("tenant_scope") == "house", b.get("backend_id")
                assert not b.get("endpoint_url"), b.get("backend_id")
                assert not b.get("secret_ref"), b.get("backend_id")
                continue
            for field in ("backend_id", "endpoint_url", "model_name", "secret_ref"):
                value = b.get(field)
                if isinstance(value, str):
                    assert not _CLAUDE_RUNG_PATTERN.search(value), (
                        b.get("backend_id"),
                        field,
                        value,
                    )


class TestNoHouseCredentialByConstruction:
    def test_the_offered_row_model_has_no_secret_ref_field(self) -> None:
        assert "secret_ref" not in ModelByokProviderBackend.model_fields

    def test_the_catalogue_refuses_a_row_carrying_a_secret_ref(
        self, tmp_path: Path
    ) -> None:
        bad = tmp_path / "house.yaml"
        bad.write_text(
            _catalogue_text(
                providers=[
                    {
                        "provider": "openrouter",
                        "backend_id": "byok-openrouter",
                        "endpoint_url": "https://openrouter.ai/api/v1/chat/completions",
                        "models_url": "https://example.invalid/v1/models",
                        "model_preference": [{"pattern": "x", "tags": ["fixture"]}],
                        "secret_ref": "llm.openrouter.api_key",
                    }
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(ByokCatalogError, match="secret_ref"):
            mod._read_catalog(bad)


class TestIntakeAcceptsEveryOfferedProvider:
    def test_every_offered_provider_id_is_accepted_by_the_intake_model(
        self,
    ) -> None:
        for provider in customer_provider_catalogue():
            request = ModelInferenceCredentialCreateRequest(
                name="my-key",
                provider=provider,
                key_value=SecretStr("not-a-real-key"),
            )
            assert request.provider == provider
