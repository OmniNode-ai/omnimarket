# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation scenario settings found under the names that already exist (OMN-23602).

A scenario's settings overlay names, for each run variable, an existing secret (or a template of existing names, or a
literal). Each name is looked up in the process environment, then the host environment file (only the names asked for are
read from it), then, when a store is given, the store folder through the machine's identity. A looked-up value moves
in process only and lands only in the returned environment copy: nothing here logs or prints one, and the unresolved result
holds variable names, never values.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

import yaml
from pydantic import SecretStr

from omnimarket.handlers.node_overlay_reader import (
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.models.model_delegation_scenario_settings import (
    ModelScenarioSettingsOverlay,
    ModelScenarioStoreOverlay,
    ModelScenarioTenantReadOverlay,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)
from omnimarket.nodes.node_secret_store_effect.adapters import IdentityFileStore
from omnimarket.nodes.node_secret_store_effect.handlers.handler_house_model_key import (
    HOST_ENV_FILE,
    host_env_overlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)

#: Outcomes that are an answer from the store (or from a machine with none); any other one drops a held client.
_ANSWERED = frozenset(
    {
        EnumSecretStoreOutcome.RESOLVED,
        EnumSecretStoreOutcome.NOT_FOUND,
        EnumSecretStoreOutcome.NOT_CONFIGURED,
    }
)


class ProtocolSettingStore(Protocol):
    """The store seam the tick asks its settings of: one name at a time, in process."""

    async def read(self, folder: str, name: str) -> SecretStr | None: ...


class SecretStoreSettingsReader:
    """The real store seam: the machine's overlay first, the host env file's identity second.

    With ``overlay`` the reader resolves through that store block alone: no host env
    file fallback and no machine config attempt.

    Args:
        overlay: The store block to resolve through, instead of the machine's own config.
        onex_home: The ONEX home holding ``config.yaml``; defaults to the standard one.
        home: The user's home holding ``.omnibase/.env``; defaults to ``Path.home()``.
        reuse_login: Keep the store client, and so its login, from one read to the next. Without it every read logs
            in again, which costs a caller that reads many names most of its time. A read the store does not answer
            drops the client, so the next one logs in afresh.
    """

    def __init__(
        self,
        *,
        overlay: ModelSecretStoreOverlay | None = None,
        onex_home: Path | None = None,
        home: Path | None = None,
        reuse_login: bool = False,
    ) -> None:
        self._overlay = overlay
        self._onex_home = onex_home
        self._home = home
        self._reuse_login = reuse_login
        self._configured: HandlerSecretStore | None = None
        self._host_env: HandlerSecretStore | None = None

    def _configured_handler(self) -> HandlerSecretStore:
        handler = self._configured
        if handler is None:
            handler = HandlerSecretStore(
                overlay=self._overlay, onex_home=self._onex_home
            )
            if self._reuse_login:
                self._configured = handler
        return handler

    def _host_env_handler(self) -> HandlerSecretStore | None:
        handler = self._host_env
        if handler is None:
            home = self._home or Path.home()
            overlay = host_env_overlay(home)
            if overlay is None:
                return None
            handler = HandlerSecretStore(
                overlay=overlay,
                onex_home=self._onex_home,
                bootstrap_store=IdentityFileStore(home / HOST_ENV_FILE),
            )
            if self._reuse_login:
                self._host_env = handler
        return handler

    async def resolve(self, folder: str, name: str) -> ModelSecretStoreResult:
        """The store's whole answer: ``read`` answers None for "no such row" and for a store that is down alike."""
        request = ModelSecretStoreRequest(
            operation=EnumSecretStoreOperation.RESOLVE,
            folder=folder,
            key=name,
        )
        result = await self._configured_handler().handle(request)
        if (
            self._overlay is None
            and result.outcome is EnumSecretStoreOutcome.NOT_CONFIGURED
            and (host_env := self._host_env_handler()) is not None
        ):
            result = await host_env.handle(request)
        if result.outcome not in _ANSWERED:
            self._configured = self._host_env = None
        return result

    async def read(self, folder: str, name: str) -> SecretStr | None:
        value = (await self.resolve(folder, name)).value
        if value is None or not value.get_secret_value():
            return None
        return value


def load_settings_overlay(path: Path) -> ModelScenarioSettingsOverlay:
    """The settings overlay file at ``path``, validated."""
    return ModelScenarioSettingsOverlay.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def load_store_overlay(
    overlay_id: str, environ: Mapping[str, str] | None = None
) -> ModelSecretStoreOverlay | None:
    """The scenario node's ``secret_store`` block from its overlay document, or ``None`` when it declares none.

    A present but broken document raises: a store the overlay names badly must not read as no store.
    """
    if find_node_overlay(overlay_id, environ) is None:
        return None
    return load_structured_overlay(
        overlay_id, ModelScenarioStoreOverlay, environ
    ).secret_store


def load_tenant_read_overlay(
    overlay_id: str, environ: Mapping[str, str] | None = None
) -> ModelScenarioTenantReadOverlay | None:
    """The scenario node's ``tenant_read`` block (bus, lane, probe tenant, wait bound), or ``None`` when it declares none.

    A present but broken document raises: a block the overlay names badly must not read as no block.
    """
    if find_node_overlay(overlay_id, environ) is None:
        return None
    return load_structured_overlay(
        overlay_id, ModelScenarioStoreOverlay, environ
    ).tenant_read


def read_host_env_names(
    home: Path, relpath: str, wanted: frozenset[str]
) -> dict[str, str]:
    """The non-blank values of the ``wanted`` names in the host environment file; no other name is returned."""
    found: dict[str, str] = {}
    try:
        lines = (home / relpath).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return found
    for line in lines:
        name, sep, raw = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not sep or name not in wanted:
            continue
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value.strip():
            found[name] = value
    return found


async def _store_values(
    store: ProtocolSettingStore, folder: str, names: list[str]
) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in names:
        try:
            secret = await store.read(folder, name)
        except Exception:
            continue
        value = secret.get_secret_value() if secret is not None else ""
        if value.strip():
            found[name] = value
    return found


def fill_declared_settings(
    environment: Mapping[str, str],
    overlay: ModelScenarioSettingsOverlay,
    *,
    home: Path,
    store: ProtocolSettingStore | None = None,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """A copy of ``environment`` with each overlay setting the environment does not hold filled, and the names left unfilled.

    A setting the environment already holds is left as it is and nothing is looked up for it. Every other setting reads its
    existing names from the process environment, then the host environment file, then the store (only when one is given;
    a store that raises supplies nothing for that name). The unresolved names are in overlay order.
    """
    filled: dict[str, str] = dict(environment)
    pending = [s for s in overlay.settings if not filled.get(s.env, "").strip()]
    needed = list(dict.fromkeys(n for s in pending for n in s.source_names()))
    found: dict[str, str] = {
        n: environment[n] for n in needed if environment.get(n, "").strip()
    }
    missing = [n for n in needed if n not in found]
    if missing:
        found.update(
            read_host_env_names(home, overlay.host_env_file, frozenset(missing))
        )
        missing = [n for n in missing if n not in found]
    if missing and store is not None:
        found.update(asyncio.run(_store_values(store, overlay.folder, missing)))
    unresolved: list[str] = []
    for setting in pending:
        value = setting.render(found)
        if value is None:
            unresolved.append(setting.env)
        else:
            filled[setting.env] = value
    return filled, tuple(unresolved)


def fill_overlay_settings(
    environment: dict[str, str],
    relpath: str | None,
    *,
    node_dir: Path,
    store: ProtocolSettingStore | None = None,
    home: Path | None = None,
) -> dict[str, str]:
    """``environment`` filled from the node's overlay at ``node_dir / relpath``; unchanged when the node declares none."""
    if relpath is None:
        return environment
    overlay = load_settings_overlay(node_dir / relpath)
    filled, _ = fill_declared_settings(
        environment, overlay, home=home or Path.home(), store=store
    )
    return filled


__all__ = [
    "ProtocolSettingStore",
    "SecretStoreSettingsReader",
    "fill_declared_settings",
    "fill_overlay_settings",
    "load_settings_overlay",
    "load_store_overlay",
    "read_host_env_names",
]
