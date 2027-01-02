# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How every surface names and orders the model providers (OMN-23413).

The TUI's /config picker and the ``onex models`` CLI list the same providers
in the same order under the same names; a provider only the CLI offers keeps
its own name.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import click

from omnimarket.models.model_provider_name import (
    DECLARED_PROVIDERS,
    RETIRED_PROVIDERS,
    all_providers,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelProvider,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)

#: OMN-23413: the order every surface lists providers in: the TUI's /config
#: picker first, then the ones only the CLI offers. Every model server the
#: developer runs is one Local Provider, named by its endpoint URL.
_PICKER = setup_provider_traits().picker_providers()
_PICKER_ORDER = [p.provider for p in _PICKER]
_DECLARED_ORDER: tuple[ModelProvider, ...] = tuple(
    sorted(
        DECLARED_PROVIDERS,
        key=lambda p: (
            _PICKER_ORDER.index(p) if p in _PICKER_ORDER else len(_PICKER_ORDER)
        ),
    )
)
#: OMN-26688: then each provider on the shipped models.dev list, A-Z by id.
LISTED_PROVIDERS: tuple[ModelProvider, ...] = (
    *_DECLARED_ORDER,
    *(p for p in all_providers() if p not in DECLARED_PROVIDERS),
)

#: The CLI's own name for a provider the TUI's /config does not offer.
_CLI_ONLY_LABELS: dict[str, str] = {
    "anthropic": "Anthropic",
    # docs.z.ai (read 2026-11-26): the provider is Z.AI; GLM is its model family.
    "glm": "Z.AI",
}
#: One name per provider on every surface (OMN-23413): the TUI's /config picker
#: names a provider, and the CLI says the same.
MODEL_LABELS: dict[str, str] = {
    **_CLI_ONLY_LABELS,
    **RETIRED_PROVIDERS,
    **{p.provider: p.label for p in _PICKER},
}
#: Where a provider's key is made and which kind it takes, as the TUI's key window says it.
KEY_HINTS: dict[str, str] = {p.provider: p.hint for p in _PICKER}
#: The provider column's width in text output: the longest name.
#: The declared providers' names set it; a longer models.dev name runs past it.
LABEL_WIDTH = max(len(MODEL_LABELS[p]) for p in DECLARED_PROVIDERS)


#: OMN-26688, operator 2026-11-26: the name a user types for a provider whose id
#: differs. Z.AI's keys stay stored under ``glm``, so a stored key keeps routing.
_ALIASES: dict[str, str] = {"zai": "glm"}
_SHOWN: dict[str, str] = {provider: alias for alias, provider in _ALIASES.items()}
#: Every name a user can type for a provider: the listed ids and the aliases.
TYPED_PROVIDERS: frozenset[str] = frozenset((*LISTED_PROVIDERS, *_ALIASES))
#: The declared providers as a user types them, in the order every surface uses.
SHOWN_DECLARED: tuple[str, ...] = tuple(_SHOWN.get(p, p) for p in _DECLARED_ORDER)


def offered_labels() -> tuple[str, ...]:
    """The providers that ``onex models add`` takes, by the names they are shown under."""
    return tuple(one.label for one in setup_provider_traits().offered())


class ModelProviderChoice(click.Choice[str]):
    """Accept stored provider names for commands that manage existing keys."""

    def __init__(self) -> None:
        super().__init__((*LISTED_PROVIDERS, *RETIRED_PROVIDERS), case_sensitive=False)

    def convert(
        self, value: object, param: click.Parameter | None, ctx: click.Context | None
    ) -> str:
        """``zai`` names Z.AI, whose keys are stored under the id ``glm``."""
        if isinstance(value, str):
            value = _ALIASES.get(value.strip().lower(), value)
        return str(super().convert(value, param, ctx))

    def get_metavar(self, param: click.Parameter, ctx: click.Context) -> str:
        """PROVIDER: the names, one token too long for an 80-column usage line,
        are in the command's help instead (verify pass 2026-11-26)."""
        return "PROVIDER"

    def get_invalid_choice_message(
        self, value: object, ctx: click.Context | None
    ) -> str:
        return (
            f"{value!r} is not a provider onex offers. Use one of "
            f"{', '.join(SHOWN_DECLARED)}, or a provider "
            "id from the models.dev "
            "list, such as deepseek."
        )


def offered_providers() -> tuple[str, ...]:
    """The providers a person can add, read at each use: a feature flag can change them."""
    return tuple(p.provider for p in setup_provider_traits().offered())


#: OMN-27629: what ``onex models add`` takes, exactly the providers the TUI's
#: /config offers (the ten, operator 2026-12-17).
ADDABLE_PROVIDERS: tuple[str, ...] = offered_providers()
#: The addable providers as a user types them, in /config's order.
SHOWN_ADDABLE: tuple[str, ...] = tuple(_SHOWN.get(p, p) for p in ADDABLE_PROVIDERS)


class ModelProviderAddChoice(ModelProviderChoice):
    """The PROVIDER argument of ``onex models add`` (OMN-27629 AC16): only the
    providers the TUI's /config offers. The other ``onex models`` commands keep
    :class:`ModelProviderChoice`, so a key saved earlier under a provider no
    longer offered can still be tested, listed and removed."""

    def __init__(self, server_name: Callable[[str], str | None]) -> None:
        """``server_name`` gives a local server's name for the word a person typed."""
        click.Choice.__init__(self, ADDABLE_PROVIDERS, case_sensitive=False)
        self._server_name = server_name

    @property
    def choices(self) -> tuple[str, ...]:
        """Read at each use, as the TUI's /config reads the feature flags, so a
        provider an operator turns on is offered by both and never by one only."""
        return offered_providers()

    @choices.setter
    def choices(self, value: Sequence[str]) -> None:
        """Only ``click.Choice.__init__``'s one assignment of the static list is
        taken (and the live list above still wins); any other list would leave
        ``onex models add`` and /config offering different providers."""
        if tuple(value) != ADDABLE_PROVIDERS:
            raise AttributeError(
                "onex models add offers what /config offers; its list is not set by hand"
            )

    def convert(
        self, value: object, param: click.Parameter | None, ctx: click.Context | None
    ) -> str:
        """The name of a model server on this computer is taken too, as its first
        spelling (OMN-26620 AC190): ``ollama`` adds it as a Local Provider."""
        server = self._server_name(value) if isinstance(value, str) else None
        return server or super().convert(value, param, ctx)

    def get_invalid_choice_message(
        self, value: object, ctx: click.Context | None
    ) -> str:
        from omnimarket.handlers import cli_failure

        return cli_failure.say(
            "models_add_not_offered",
            provider=value,
            names=", ".join(SHOWN_ADDABLE[:-1]) + " or " + SHOWN_ADDABLE[-1],
        )


__all__: list[str] = [
    "ADDABLE_PROVIDERS",
    "LABEL_WIDTH",
    "LISTED_PROVIDERS",
    "MODEL_LABELS",
    "RETIRED_PROVIDERS",
    "SHOWN_ADDABLE",
    "SHOWN_DECLARED",
    "TYPED_PROVIDERS",
    "ModelProviderAddChoice",
    "ModelProviderChoice",
    "offered_labels",
    "offered_providers",
]
