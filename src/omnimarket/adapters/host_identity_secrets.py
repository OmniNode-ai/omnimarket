# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's secrets, read with the host's own Infisical identity (OMN-26906).

A host whose bootstrap declares ``ONEX_INFISICAL_KIND=infisical`` does not need the store password in every process
environment: a process that carries the host identity (``INFISICAL_ADDR``, ``INFISICAL_PROJECT_ID``,
``INFISICAL_ENVIRONMENT_SLUG``, ``INFISICAL_CLIENT_ID`` and ``INFISICAL_CLIENT_SECRET``) signs in and reads each secret from
the folder the secret store contract declares for it. A name the process environment already sets is never read from
Infisical. An incomplete identity, a name no contract entry declares, and a store that does not answer each refuse
naming the names only; a value, an address and an exception message are never carried.

The Infisical read is the host store reader's own (``runtime_host_store_env``, standard library only). It is loaded from its
file and never imported through its package, because the package import pulls the whole provision node.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import ModuleType

import yaml

from omnimarket.handlers.overlay_store.store_backend_registry import (
    StoreWiringRefusedError,
)
from omnimarket.handlers.overlay_store.store_wiring import SecretFetcher

INFISICAL_KIND_INPUT = "ONEX_INFISICAL_KIND"
INFISICAL_KIND = "infisical"
READ_TIMEOUT_SECONDS = 10.0
_IDENTITY_NAMES = (
    "INFISICAL_ADDR",
    "INFISICAL_PROJECT_ID",
    "INFISICAL_ENVIRONMENT_SLUG",
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
)
_SECRET_STORE_CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "nodes"
    / "node_secret_store_effect"
    / "contract.yaml"
)
_READER_RELATIVE = (
    Path("nodes") / "node_setup_local_provision_effect" / "runtime_host_store_env.py"
)


@lru_cache(maxsize=1)
def _reader_module() -> ModuleType:
    """The host store reader, loaded from its file beside the installed ``omnibase_infra``."""
    package = importlib.util.find_spec("omnibase_infra")
    if package is None or not package.submodule_search_locations:
        raise StoreWiringRefusedError(
            "omnibase_infra is not installed, so the host store reader cannot be found"
        )
    path = Path(next(iter(package.submodule_search_locations))) / _READER_RELATIVE
    spec = importlib.util.spec_from_file_location("_omn26906_host_store_env", path)
    if spec is None or spec.loader is None:
        raise StoreWiringRefusedError("the host store reader cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_host_store(
    identity: Mapping[str, str],
    requests: Mapping[str, str],
    folder: str,
    timeout: float,
) -> dict[str, str]:
    """``{NAME: value}`` read from ``folder`` with ``identity``; the one seam a test replaces."""
    reader = _reader_module().read_host_store
    values: dict[str, str] = reader(identity, requests, folder, timeout)
    return values


def secret_folders(contract: Path = _SECRET_STORE_CONTRACT) -> dict[str, str]:
    """``{key name: folder}`` of every ``generated_keys`` entry the secret store contract declares."""
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    entries = document.get("generated_keys", {}) if isinstance(document, dict) else {}
    return {
        str(entry["key"]): str(entry["folder"])
        for entry in entries.values()
        if isinstance(entry, dict) and "key" in entry and "folder" in entry
    }


def host_identity_fetcher(environ: Mapping[str, str]) -> SecretFetcher:
    """A fetcher that answers from ``environ`` first, then from Infisical with the host identity ``environ`` carries."""

    def fetch(names: tuple[str, ...]) -> Mapping[str, str]:
        found = {name: environ.get(name, "") for name in names}
        absent = tuple(name for name in names if not found[name])
        if (
            not absent
            or environ.get(INFISICAL_KIND_INPUT, "").strip() != INFISICAL_KIND
        ):
            return found
        identity = {name: environ.get(name, "").strip() for name in _IDENTITY_NAMES}
        missing = [name for name, value in identity.items() if not value]
        if missing:
            raise StoreWiringRefusedError(
                f"the store secrets {', '.join(absent)} are not in the environment and the host identity lacks "
                f"{', '.join(missing)}"
            )
        folders = secret_folders()
        undeclared = [name for name in absent if name not in folders]
        if undeclared:
            raise StoreWiringRefusedError(
                f"no secret store contract entry declares a folder for {', '.join(undeclared)}"
            )
        for folder in sorted({folders[name] for name in absent}):
            wanted = {name: name for name in absent if folders[name] == folder}
            try:
                found.update(
                    read_host_store(identity, wanted, folder, READ_TIMEOUT_SECONDS)
                )
            except StoreWiringRefusedError:
                raise
            except Exception as exc:  # any read failure is one fact: Infisical did not answer for these names
                raise StoreWiringRefusedError(
                    f"Infisical did not answer for {', '.join(wanted)} ({type(exc).__name__})"
                ) from None
        return found

    return fetch


__all__ = [
    "INFISICAL_KIND",
    "INFISICAL_KIND_INPUT",
    "host_identity_fetcher",
    "read_host_store",
    "secret_folders",
]
