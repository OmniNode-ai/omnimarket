# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Shared routing tiers path authority and private harness overlay loader.

The delegation routing overlay resolves in this order: the explicit
``overlay_path`` argument, then the ``delegation_routing`` document
(``<root>/delegation_routing/overlay.yaml``) under the first root in
``ONEX_SKILL_OVERLAY_ROOTS`` that holds one (OMN-23826), then the file
``DELEGATION_ROUTING_OVERLAY_PATH`` names; nothing bound supplies the empty
overlay, with no packaged or home-directory file. A document that fails to
load refuses rather than falling through to a lower source.

A document under a named root is a file, not the settings store: the root may
be a checkout or a plugin that ships the file. So when a root holds one and the
process declares no settings store, the machine's kept copy of the store's
``delegation_routing`` record is read in its place, whole (OMN-28334). The
folder of kept copies is ``delegation_routing.store_snapshot_root`` of the
routing node's contract. A kept copy that is damaged, has no bound in the
machine's keep list or is older than its bound refuses, and no file answers. A
machine that keeps no copy reads the file. A process that names no root and no
file never reads the kept copy.

Only a root the process's own ``ONEX_SKILL_OVERLAY_ROOTS`` names is read here
(OMN-27465): a customer's machine holds no overlay clone, so no root the
overlay resolver would add is searched.

A runtime that declares a settings store takes its local model endpoints from
the store's own ``delegation_routing`` record (OMN-28167), whatever the file
under a named root or its pinned file names. A store that does not answer
refuses.

The ONE derivation of where the delegation routing tier ladder lives. Both the
routing authority (``node_delegation_routing_reducer``, which parses the file
into the tier config) and the delegation orchestrator
(``node_delegation_orchestrator``, which records the file's sha256 as replay
provenance) import from here, so neither node depends on the other's handler
package.

Why this module exists: the orchestrator previously re-derived the path with
its own ``Path(__file__).parent`` walk. It was off by one ``.parent``, pointed
at a nonexistent ``src/configs/routing_tiers.yaml``, and never read the
``DELEGATION_ROUTING_TIERS_PATH`` env pin — so the provenance hash on every
terminal delegation result was silently ``None``. Two derivations of one shape
is the defect; this module is the single derivation that replaces them.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.errors import ProtocolConfigurationError
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_ROOTS_ENV,
    find_process_declared_overlay,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.inference.delegation_config_provenance import (
    DELEGATION_ROUTING_OVERLAY_CONFIG_KEY,
    resolve_optional_path_config,
    resolve_path_config,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    EMPTY_DELEGATION_ROUTING_OVERLAY,
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.model_harness_tier import ModelHarnessTier
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    OVERLAY_ID,
    ModelClaudeApiCreditsOverlay,
)

#: Env key a contract overlay / deployment MUST bind to pin the tiers file.
ROUTING_TIERS_PATH_ENV_KEY = "DELEGATION_ROUTING_TIERS_PATH"
DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY = DELEGATION_ROUTING_OVERLAY_CONFIG_KEY

#: The node whose overlay (``<root>/node_delegation_routing_reducer/overlay.yaml`` under
#: ``ONEX_SKILL_OVERLAY_ROOTS``) is a deployment's complete tier ladder (OMN-20935).
ROUTING_TIERS_OVERLAY_NODE = "node_delegation_routing_reducer"

#: The store record of the harness routing overlay, and the document
#: (``<root>/delegation_routing/overlay.yaml`` under ``ONEX_SKILL_OVERLAY_ROOTS``)
#: read before the ``DELEGATION_ROUTING_OVERLAY_PATH`` pin (OMN-23826).
ROUTING_OVERLAY_STORE_ID = "delegation_routing"

#: What an error about the machine's kept copy of that record names (OMN-28334).
_KEPT_COPY_SOURCE = "kept copy of the settings store"

# OMN-15628: this is the single canonical routing_tiers.yaml location (the
# diverged omnibase_infra copy was deleted; this repo's packaged copy is the
# only source of truth). OMN-16200: it is also what an installed package
# resolves when DELEGATION_ROUTING_TIERS_PATH is unbound -- a customer's clean
# install has no deployment to bind the key, and the shipped ladder is the one
# it runs. The fallback is logged with provenance (source=bootstrap_default),
# never silent, exactly as the sibling TASK_CLASS_CONTRACT_PATH read already is.
#
# ``.parent`` x2 from ``src/omnimarket/handlers/routing/routing_tiers_path.py`` lands on
# ``src/omnimarket`` → ``src/omnimarket/configs/routing_tiers.yaml``, the single
# committed tiers file in this repo.
ROUTING_TIERS_PACKAGED_DEFAULT_PATH = (
    Path(__file__).parent.parent.parent / "configs" / "routing_tiers.yaml"
)


def resolve_routing_tiers_path() -> Path:
    """Resolve the ``routing_tiers.yaml`` path the routing authority reads.

    OMN-15628. The SINGLE canonical derivation of this path — every surface that
    needs to know which tiers file is in force (the config loader, the
    delegation orchestrator's replay-provenance ``routing_tiers_hash``) calls
    THIS function instead of walking ``Path(__file__).parent`` itself. The
    orchestrator's private re-derivation was off by one ``.parent`` and pointed
    at a nonexistent ``src/configs/routing_tiers.yaml``, silently nulling the
    provenance hash; one derivation per shape is the fix.

    OMN-16200: an unbound key resolves to the packaged file rather than
    refusing. The refusal left a clean install with no way to delegate at all:
    the customer's first ``onex delegate`` died naming an env var nothing they
    installed documents, while the file it wanted ships inside the wheel. The
    choice is recorded, not hidden -- :func:`resolve_path_config` logs a
    ``source=bootstrap_default`` provenance line naming the resolved path, and
    a deployment that binds the key still gets exactly the file it bound.

    OMN-20935: the tier ladder is a deployment's routing order, so between the pin
    and the packaged file sits the node overlay a deployment supplies:
    ``<root>/node_delegation_routing_reducer/overlay.yaml`` under the first root in
    ``ONEX_SKILL_OVERLAY_ROOTS`` that holds one. It is a complete ladder, not a patch.

    Returns:
        The env-pinned :class:`Path` from ``DELEGATION_ROUTING_TIERS_PATH`` when
        bound, otherwise the node overlay's ladder when a root supplies one,
        otherwise :data:`ROUTING_TIERS_PACKAGED_DEFAULT_PATH`.
    """
    config_path, _ = resolve_path_config(
        ROUTING_TIERS_PATH_ENV_KEY,
        ROUTING_TIERS_PACKAGED_DEFAULT_PATH,
        node_overlay=find_process_declared_overlay(
            ROUTING_TIERS_OVERLAY_NODE, os.environ
        ),
    )
    return config_path


def delegation_routing_block() -> dict[str, Any]:
    """The ``delegation_routing`` block of the routing node's contract."""
    text = (
        resources.files(f"omnimarket.nodes.{ROUTING_TIERS_OVERLAY_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["delegation_routing"])


def _kept_routing_copy(now: datetime | None) -> Path | None:
    """The file of the machine's kept copy of the routing record, or ``None`` when it keeps none.

    A kept copy that is present and cannot be used refuses (OMN-28334).
    """
    root = Path(delegation_routing_block()["store_snapshot_root"]).expanduser()
    try:
        held = read_fresh_snapshot_overlay(
            ROUTING_OVERLAY_STORE_ID,
            ModelDelegationRoutingOverlay,
            str(root),
            now=datetime.now(UTC) if now is None else now,
        )
    except (StoreSnapshotUnusableError, OSError, UnicodeError) as exc:
        msg = f"{_KEPT_COPY_SOURCE} under {root} is refused: {ROUTING_OVERLAY_STORE_ID}: {exc}"
        raise ProtocolConfigurationError(msg) from exc
    if held is None:
        return None
    return FileOverlaySnapshot(root).path_of(ROUTING_OVERLAY_STORE_ID)


def _resolve_routing_overlay(
    overlay_path: Path | None,
    now: datetime | None,
) -> tuple[Path | None, str]:
    """The path of the delegation routing overlay and the source an error about it names."""
    if overlay_path is not None:
        return overlay_path, DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY
    root_overlay = find_process_declared_overlay(ROUTING_OVERLAY_STORE_ID, os.environ)
    if root_overlay is not None:
        # Only a process that declares no settings store reads the kept copy: a declared one is asked itself.
        if not os.environ.get(KIND_INPUT, "").strip():
            kept = _kept_routing_copy(now)
            if kept is not None:
                return kept, _KEPT_COPY_SOURCE
        return root_overlay, OVERLAY_ROOTS_ENV
    path, _ = resolve_optional_path_config(DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY)
    return path, DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY


def resolve_delegation_routing_overlay_path(
    overlay_path: Path | None = None,
    *,
    now: datetime | None = None,
) -> Path | None:
    """Resolve the path of the delegation routing overlay that the loader reads.

    The ONE derivation of the order: the explicit ``overlay_path`` argument;
    then, when the first root in ``ONEX_SKILL_OVERLAY_ROOTS`` that holds a
    ``delegation_routing`` document exists, the machine's kept copy of the store
    record if the process declares no settings store and the machine keeps one,
    else that document; then the file ``DELEGATION_ROUTING_OVERLAY_PATH`` names.
    ``now`` is the time the kept copy's age is judged at, the current time when
    not given.

    Returns:
        The resolved :class:`Path`, or ``None`` when nothing is bound; the
        caller then supplies the empty overlay.

    Raises:
        ProtocolConfigurationError: the kept copy is present and cannot be used.
    """
    return _resolve_routing_overlay(overlay_path, now)[0]


def _with_declared_local_endpoints(
    overlay: ModelDelegationRoutingOverlay,
) -> ModelDelegationRoutingOverlay:
    """``overlay`` with the local endpoints of the settings store this process declares (OMN-28167).

    Which model servers a deployment has is a setting, so it lives in the store. A lab runtime declared the store and
    still read one server from its mounted file while the store named six, so its requests queued behind that one. Only
    ``local_endpoints`` is taken: the record's harness tiers and escalation chains are the house's own, and a runtime
    that answers customers must not gain them. No declared store, no record or no such section leaves ``overlay``; a
    declared store that does not answer refuses, as every settings read does.
    """
    try:
        stored = load_structured_overlay(
            ROUTING_OVERLAY_STORE_ID,
            ModelDelegationRoutingOverlay,
            files=False,
            default=EMPTY_DELEGATION_ROUTING_OVERLAY,
        )
    except NodeOverlayError as exc:
        raise ProtocolConfigurationError(str(exc)) from exc
    if stored.local_endpoints is None:
        return overlay
    return overlay.model_copy(update={"local_endpoints": stored.local_endpoints})


def load_claude_api_credits() -> ModelClaudeApiCreditsOverlay:
    """The ``claude_api_credits`` setting of the settings store (OMN-27099); raises when absent or unreadable."""
    return load_structured_overlay(
        OVERLAY_ID, ModelClaudeApiCreditsOverlay, files=False
    )


def load_delegation_routing_overlay(
    overlay_path: Path | None = None,
    *,
    now: datetime | None = None,
) -> ModelDelegationRoutingOverlay:
    """Load the delegation routing overlay (OMN-20287).

    Which harness backends a deployment has, the harness tiers they serve and
    each task class's escalation chain are deployment facts: the operator
    ruled that routing decisions come from overlays, never from this public
    package's packaged config. The package declares the overlay contract
    (:class:`ModelDelegationRoutingOverlay`) and its neutral default, the empty
    overlay, which is what an unbound selector resolves to. There is
    deliberately no home-directory fallback: a stray file must not route house
    traffic on a machine that never opted in.

    The path resolves through :func:`resolve_delegation_routing_overlay_path`.
    The explicit path and the machine's kept copy of the store record are read
    alone and whole. A document under a named root, the pinned file and the
    empty overlay take their local endpoints from a declared settings store that
    names some (:func:`_with_declared_local_endpoints`).

    A bound selector (or an explicit ``overlay_path``) naming a missing,
    unreadable, non-YAML or invalid file raises
    :class:`ProtocolConfigurationError` naming the key and the path, rather
    than degrading to the empty overlay (rule 8: no silent config fallback).
    A broken document under a named root refuses the same way, naming
    ``ONEX_SKILL_OVERLAY_ROOTS`` and the path, and never falls through to the
    pinned key: a deployment that ships a bad document must see it, not the
    file the key names behind it. A kept copy that cannot be used refuses too,
    naming the record, its folder and the reason.
    """
    path, source = _resolve_routing_overlay(overlay_path, now)
    if path is None:
        return _with_declared_local_endpoints(EMPTY_DELEGATION_ROUTING_OVERLAY)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            msg = "Expected YAML mapping at root"
            raise ValueError(msg)
        overlay = ModelDelegationRoutingOverlay.model_validate(data)
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError, ValueError) as exc:
        msg = f"{source} overlay at {path} is invalid: {exc}"
        raise ProtocolConfigurationError(msg) from exc
    if overlay_path is not None or source == _KEPT_COPY_SOURCE:
        return overlay
    return _with_declared_local_endpoints(overlay)


def load_harness_tiers(
    overlay: ModelDelegationRoutingOverlay | None = None,
) -> tuple[ModelHarnessTier, ...]:
    """Return the harness tiers of the delegation routing overlay (OMN-20287).

    Harness tiers are deployment facts, so the packaged ``routing_tiers.yaml``
    declares none; they come only from the overlay
    :func:`load_delegation_routing_overlay` resolves. Unbound selector -> ``()``.
    """
    resolved = overlay if overlay is not None else load_delegation_routing_overlay()
    return resolved.harness_tiers


__all__ = [
    "DELEGATION_ROUTING_OVERLAY_PATH_ENV_KEY",
    "ROUTING_OVERLAY_STORE_ID",
    "ROUTING_TIERS_OVERLAY_NODE",
    "ROUTING_TIERS_PACKAGED_DEFAULT_PATH",
    "ROUTING_TIERS_PATH_ENV_KEY",
    "delegation_routing_block",
    "load_claude_api_credits",
    "load_delegation_routing_overlay",
    "load_harness_tiers",
    "resolve_delegation_routing_overlay_path",
    "resolve_routing_tiers_path",
]
