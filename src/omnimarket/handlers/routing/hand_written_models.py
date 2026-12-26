# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local models written into the settings file, not added with ``onex models add``.

OMN-26620 AC189. onex's own refusal tells a person with no model to write one there
(``local-coder`` in ``bifrost_overrides.yaml``), the file takes a server under any
name, and onboarding (``onex models overlay``) writes the same entries. The list, the
pages and a run all read them by the one rule here, so none of them says a model is
missing that another would use. ``onex models`` never changes one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.routing.delegation_backend_resolution import (
    load_bifrost_backends,
)
from omnimarket.handlers.routing.local_byok_route import is_local_url_backend
from omnimarket.inference.secret_store_resolver import (
    SecretResolutionError,
    resolve_api_key_with_source_loop_safe,
)


def settings_file_rows(path: Path) -> list[dict[str, Any]]:
    """The ``backends`` entries in the file at ``path``; none when it cannot be read."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    rows = data.get("backends") if isinstance(data, dict) else None
    return [row for row in rows or () if isinstance(row, dict)]


def _written_by_onex(backend_id: str) -> bool:
    """An entry of ``onex models add local``, or of a named connection."""
    return is_local_url_backend(backend_id) or backend_id.startswith("connection-")


def is_hand_written_model(backend: Mapping[str, object]) -> bool:
    """Whether this entry is a local model, written by hand, that answers a question.

    Not another tier's, not one with no address or no model, not one that only makes
    embeddings, and not one that answers only when it is named.
    """
    backend_id = backend.get("backend_id")
    kinds = backend.get("capabilities")
    return (
        isinstance(backend_id, str)
        and not _written_by_onex(backend_id)
        and backend.get("tier") == "local"
        and bool(backend.get("endpoint_url"))
        and bool(backend.get("model_name"))
        and not backend.get("explicit_pin_only")
        and not (isinstance(kinds, list) and set(kinds) == {"embedding"})
    )


def local_models_in_order(
    merged: Iterable[dict[str, Any]], path: Path | None
) -> list[dict[str, Any]]:
    """The person's own local models in ``merged``, in the order their file has them.

    ``merged`` is onex's contract and the settings file at ``path`` read as one, where
    an entry under a name of the contract's stands in the contract's place. A run
    whose kind of task routing gives to none of them asks the first.
    """
    at: dict[object, int] = {}
    for row in settings_file_rows(path) if path is not None else ():
        at.setdefault(row.get("backend_id"), len(at))
    mine = [row for row in merged if is_hand_written_model(row)]
    return sorted(mine, key=lambda row: at.get(row["backend_id"], len(at)))


def hand_written_models(path: Path) -> list[dict[str, Any]]:
    """The models written by hand in the settings file at ``path``, in its order.

    Each is read together with onex's own contract, which holds the fields a short
    entry leaves out. A model written for two kinds of task counts once. None when the
    file adds nothing by hand, or when routing refuses it.
    """
    written = {
        backend_id
        for row in settings_file_rows(path)
        if isinstance(backend_id := row.get("backend_id"), str)
        and not _written_by_onex(backend_id)
    }
    if not written:
        return []
    try:
        merged = load_bifrost_backends(overlay_path=path, announce=False)
    except (OSError, ValueError, ProtocolConfigurationError):
        return []
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in local_models_in_order(merged, path):
        if row["backend_id"] in written:
            key = (str(row["model_name"]), str(row["endpoint_url"]))
            found.setdefault(key, dict(row))
    return list(found.values())


def asked_without_a_choice(path: Path) -> list[tuple[str, bool]]:
    """The address of each server that a task can get while no model was added in onex, and
    whether the person runs it: a local one without a key, as the rule for own models has it.

    OMN-26620 AC220. Such a run asks the settings file at ``path`` and onex's own contract,
    where an entry needs an address, of its own or from the environment, and its key.
    """
    try:
        rows = load_bifrost_backends(overlay_path=path, announce=False)
    except (OSError, ValueError, ProtocolConfigurationError):
        return []  # a run refuses such a file as well
    environment = terminal_environment()
    found: list[tuple[str, bool]] = []
    for row in rows:
        named_in = row.get("endpoint_url_env")
        address = row.get("endpoint_url") or environment.get(str(named_in), "")
        if address and not row.get("explicit_pin_only") and _has_its_key(row):
            keyless = not (row.get("secret_ref") or row.get("api_key_env"))
            found.append((str(address), keyless and row.get("tier") == "local"))
    return found


def _has_its_key(row: Mapping[str, Any]) -> bool:
    """Whether the entry needs no key, or onex has the one it needs."""
    try:
        resolve_api_key_with_source_loop_safe(
            row.get("secret_ref"), env_var_fallback=row.get("api_key_env")
        )
    except SecretResolutionError:
        return False
    return True


__all__ = [
    "asked_without_a_choice",
    "hand_written_models",
    "is_hand_written_model",
    "local_models_in_order",
    "settings_file_rows",
]
