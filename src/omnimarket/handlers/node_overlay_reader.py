# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reader for node deployment overlays (OMN-20935).

Deployment facts (hosts, endpoints, repository paths) are supplied by whoever runs
the system, never by this package. A node that needs one looks it up in this order:
an explicit value from the caller, then a setting from the environment, then the
node's overlay file, ``<root>/<node name>/overlay.yaml``, found under the first
root in ``ONEX_SKILL_OVERLAY_ROOTS`` (an ``os.pathsep`` separated list) that holds
one. When none supplies the value the node refuses with an error that names the
setting and how to supply it. There is no packaged fallback value.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError as NodeOverlayError,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayNotFoundError as NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError as NodeOverlayStoreUnansweredError,
)
from omnimarket.models.overlay_roots import ModelOverlayRootsRequest
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    HandlerOverlayRootsResolve,
)

if TYPE_CHECKING:
    # Type-only: a runtime import pulls in omnibase_core, which the budget node must import without.
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"
OVERLAY_FILE_NAME = "overlay.yaml"


def local_host_short_name() -> str:
    """The local host name without any domain suffix."""
    return socket.gethostname().split(".", 1)[0]


class _DeclaredStore(Enum):
    """The default ``store`` of :func:`load_structured_overlay`: the settings store the process declares."""

    DECLARED = "declared"


DECLARED_STORE: Final = _DeclaredStore.DECLARED
"""Read the settings store the process's bootstrap declares, else the files (OMN-27410)."""

type OverlayStoreChoice = ProtocolOverlayStore | Literal[_DeclaredStore.DECLARED] | None


def resolved_overlay_roots(
    environ: Mapping[str, str] | None = None,
    registry_root: str | None = None,
) -> tuple[str, ...]:
    """The ordered overlay root paths the resolver names, or an empty tuple."""
    env = os.environ if environ is None else environ
    declared = [
        root for root in env.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep) if root
    ]
    if registry_root is None:
        for name in ("OMNIBASE_PATH", "OMNI_HOME"):
            value = env.get(name, "").strip()
            if value:
                registry_root = value
                break
    request = ModelOverlayRootsRequest(
        declared_roots=tuple(declared),
        registry_root=registry_root,
        home=env.get("HOME") or None,
    )
    try:
        result = HandlerOverlayRootsResolve().handle(request)
    except OSError:
        # The resolver reads its packaged contract; when that read fails (for
        # example descriptor exhaustion) the roots the caller declared still hold.
        return tuple(declared)
    return tuple(result.paths())


def find_node_overlay(
    node_name: str, environ: Mapping[str, str] | None = None
) -> Path | None:
    """Return the first ``<root>/<node_name>/overlay.yaml`` in root order, or ``None``."""
    for root in resolved_overlay_roots(environ):
        candidate = Path(root) / node_name / OVERLAY_FILE_NAME
        if candidate.is_file():
            return candidate
    return None


_REFUSED_ROOTS: set[tuple[str, str]] = set()


def _process_declared_overlay(
    overlay_id: str, environ: Mapping[str, str]
) -> Path | None:
    """The first ``<root>/<overlay_id>/overlay.yaml`` under a root the process's own ``ONEX_SKILL_OVERLAY_ROOTS`` names.

    The customer-path read of a process that declares no settings store (OMN-17427). Only the roots the process input
    names are looked at: no resolver, no store root, no overlay clone. No input, no file.
    """
    for root in environ.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep):
        if root.strip():
            candidate = Path(root).expanduser() / overlay_id / OVERLAY_FILE_NAME
            if candidate.is_file():
                return candidate
    return None


def find_declared_overlay(
    node_name: str, environ: Mapping[str, str] | None = None
) -> Path | None:
    """Return the first ``<root>/<node_name>/overlay.yaml`` under a root ``ONEX_SKILL_OVERLAY_ROOTS`` declares, or ``None``.

    The resolver also offers the store root and the canonical overlay-store clones, and a stale copy there ranked ahead of the
    declared roots (OMN-27098). A copy under a root that is not declared is never read; one line on stderr names each such
    root, once per process.
    """
    env = os.environ if environ is None else environ
    declared = [
        Path(root).expanduser()
        for root in env.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep)
        if root
    ]
    found = next(
        (
            c
            for c in (root / node_name / OVERLAY_FILE_NAME for root in declared)
            if c.is_file()
        ),
        None,
    )
    allowed = {str(root.resolve()) for root in declared}
    for root in resolved_overlay_roots(env):
        copy = Path(root) / node_name / OVERLAY_FILE_NAME
        key = (node_name, str(copy))
        if str(Path(root).resolve()) in allowed or not copy.is_file():
            continue
        if key not in _REFUSED_ROOTS:
            _REFUSED_ROOTS.add(key)
            sys.stderr.write(
                f"{node_name}: refused overlay root {root} (holds {copy}, not declared in {OVERLAY_ROOTS_ENV})\n"
            )
    return found


def pinned_overlay_root(
    node_name: str, environ: Mapping[str, str] | None = None
) -> Path:
    """Return the overlay root holding ``<node_name>/overlay.yaml``, for pinning in a unit.

    Raises :class:`NodeOverlayError` when no overlay file is found under the roots.
    """
    found = find_node_overlay(node_name, environ)
    if found is None:
        raise NodeOverlayError(
            "the overlay file cannot be found to pin its root in the unit"
        )
    return found.parent.parent


def load_node_overlay(
    node_name: str,
    *,
    fields: frozenset[str],
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Read the node's overlay as a mapping of ``fields`` to non-empty strings.

    Returns an empty mapping when no root supplies an overlay. A present overlay that
    is not a mapping, carries a field outside ``fields`` or a value that is not a
    non-empty string raises :class:`NodeOverlayError`: a broken overlay must not read
    as an absent one.
    """
    path = find_node_overlay(node_name, environ)
    if path is None:
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise NodeOverlayError(
            f"{OVERLAY_ROOTS_ENV}: overlay {path} is unreadable ({type(exc).__name__})"
        ) from None
    if not isinstance(raw, dict):
        raise NodeOverlayError(f"{OVERLAY_ROOTS_ENV}: overlay {path} must be a mapping")
    unknown = sorted(set(raw) - fields)
    if unknown:
        raise NodeOverlayError(
            f"{OVERLAY_ROOTS_ENV}: overlay {path} carries unknown fields {unknown}; "
            f"{node_name} reads {sorted(fields)}"
        )
    bad = sorted(
        key
        for key, value in raw.items()
        if not isinstance(value, str) or not value.strip()
    )
    if bad:
        raise NodeOverlayError(
            f"{OVERLAY_ROOTS_ENV}: overlay {path} fields {bad} must be non-empty strings"
        )
    return {key: value.strip() for key, value in raw.items()}


def _read_store_record(
    store: ProtocolOverlayStore, overlay_id: str
) -> Mapping[str, object] | None:
    """The store's current record of ``overlay_id`` from sync code, in or out of a running event loop."""
    coroutine = store.read_current(overlay_id)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def _declared_store(
    overlay_id: str, environ: Mapping[str, str], *, files: bool = True
) -> ProtocolOverlayStore | None:
    """The settings store the process's bootstrap declares, or ``None`` when it declares none (bootstrap mode).

    A declared source that cannot be built refuses, naming the overlay and the exception type: a process that declares a
    store never reads its settings from a file because the store could not be reached. An ``OSError`` (overlay roots that
    cannot be searched, a declared bootstrap file that cannot be read) is raised as it is, the same fact a file read raises.
    """
    # Imported here: the declared source reads the store provision node's overlay through this module.
    from omnimarket.handlers.overlay_store.declared_source import (
        resolve_declared_overlay_store,
    )
    from omnimarket.handlers.overlay_store.store_backend_registry import (
        StoreWiringRefusedError,
    )

    try:
        if files:
            return resolve_declared_overlay_store(environ)
        return resolve_declared_overlay_store(environ, bootstrap_overlay=False)
    except OSError:
        raise
    except (
        StoreWiringRefusedError
    ) as exc:  # its message names inputs and secrets only, never a value
        raise NodeOverlayError(
            f"{overlay_id}: the declared settings store could not be built: {exc}"
        ) from None
    except (
        Exception
    ) as exc:  # any wiring failure is one fact: the declared store did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{overlay_id}: the declared settings store did not answer; it could not be built "
            f"({type(exc).__name__})",
            overlay_id=overlay_id,
        ) from None


_WARNED_NO_RECORD: set[str] = set()


def _warn_store_has_no_record(overlay_id: str) -> None:
    """One line on stderr, once per process and overlay: the store is declared, holds no record, and the file is read."""
    if overlay_id in _WARNED_NO_RECORD:
        return
    _WARNED_NO_RECORD.add(overlay_id)
    sys.stderr.write(
        f"{overlay_id}: the declared settings store holds no record of it; reading the overlay file instead "
        f"(seed the store with `onex settings seed --overlay {overlay_id}`)\n"
    )


def _document_from_store(store: ProtocolOverlayStore, overlay_id: str) -> object | None:
    """The injected store's document for ``overlay_id``, or ``None`` when the store holds no record of it.

    A store that does not answer, or holds a record with no document, refuses: it never reads as absent, so a
    reader behind a store that is there never falls back to a file.
    """
    try:
        record = _read_store_record(store, overlay_id)
    except (
        Exception
    ) as exc:  # any backend failure is one fact: the store did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{overlay_id}: the settings store did not answer ({type(exc).__name__})",
            overlay_id=overlay_id,
        ) from None
    if record is None:
        return None
    document = record.get("document")
    if not isinstance(document, dict):
        raise NodeOverlayError(
            f"{overlay_id}: the settings store's record holds no document"
        )
    return document


def load_structured_overlay[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    file_env: str | None = None,
    missing_message: str | None = None,
    store: OverlayStoreChoice = DECLARED_STORE,
    declared_only: bool = False,
    files: bool = True,
    default: ModelT | None = None,
) -> ModelT:
    """Validate an explicit document, the settings store's document, a pinned file, or the first overlay, in order.

    ``store`` is the settings store read after an explicit document and before any file. By default it is the store
    the process's bootstrap declares (OMN-27410; ``ONEX_SETTINGS_STORE_KIND`` and its inputs, else the bootstrap file
    the store provision node's overlay names), so every caller reads a setting from the store first. A store that holds
    the overlay wins; a store that holds no record of it, or a process that declares no store, leaves the files as the
    bootstrap fallback; a declared store that does not answer, or cannot be built, refuses without trying a file. An
    injected store (OMN-24052) is read the same way. ``store=None`` reads the files only: it is for the bootstrap
    readers that hold the store's own address and the loader, reader and setter that fill and mirror it.

    ``declared_only`` reads the file only from a root ``ONEX_SKILL_OVERLAY_ROOTS`` declares and refuses, by name, a copy under
    a root the resolver adds (OMN-27098).

    ``files=False`` is the customer-path read (OMN-27465): the store is the only source after an explicit document, and
    no overlay clone and no overlay root the resolver adds is opened. A store that holds no record of the overlay
    yields ``default`` (the caller's own contract default) when one is given, else raises
    :class:`NodeOverlayNotFoundError`. A store that does not answer still refuses. A process that declares no store
    at all reads ``<root>/<overlay_id>/overlay.yaml`` under a root its own ``ONEX_SKILL_OVERLAY_ROOTS`` input names,
    and nothing else (OMN-17427): that is the cloud runtime's settings source until the settings store reaches the
    cloud (ruling 2026-12-05T18:31:18Z, the mounted overlay secret of OMN-26964). A customer's clean install declares
    neither, so it still answers from ``default`` or refuses.

    ``file_env`` names an environment variable containing a YAML file path. An
    unset or blank variable defers to ``<root>/<overlay_id>/overlay.yaml`` under
    ``ONEX_SKILL_OVERLAY_ROOTS``. ``environ`` defaults to the process environment.
    An explicit model or document takes precedence without reading either file.

    No source raises :class:`NodeOverlayNotFoundError` naming the id, the overlay
    file, and the roots searched.
    ``missing_message`` lets a key reader name the requested field and its input variables.
    A broken selected source refuses without trying a lower-priority source.
    Errors name the source, exception type and invalid fields, never document
    values or exception messages, which may contain private deployment facts.
    """
    env = os.environ if environ is None else environ
    if explicit is None and store is DECLARED_STORE:
        store = _declared_store(overlay_id, env, files=files)
    if explicit is not None:
        raw = explicit
        source = f"explicit overlay {overlay_id}"
    elif (
        store is not None
        and store is not DECLARED_STORE
        and (stored := _document_from_store(store, overlay_id)) is not None
    ):
        raw = stored
        source = f"settings store overlay {overlay_id}"
    elif not files:
        declared = _process_declared_overlay(overlay_id, env) if store is None else None
        if declared is None:
            if default is not None:
                return default
            raise NodeOverlayNotFoundError(
                missing_message
                or f"{overlay_id}: the settings store holds no record of it and the node has no contract default",
                overlay_id=overlay_id,
            )
        source = f"{OVERLAY_ROOTS_ENV} (no settings store declared): overlay {declared}"
        try:
            raw = yaml.safe_load(declared.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise NodeOverlayError(
                f"{source} is unreadable ({type(exc).__name__})"
            ) from None
    else:
        if store is not None:
            _warn_store_has_no_record(overlay_id)
        pinned = env.get(file_env, "").strip() if file_env else ""
        path = (
            Path(pinned)
            if pinned
            else (
                find_declared_overlay(overlay_id, env)
                if declared_only
                else find_node_overlay(overlay_id, env)
            )
        )
        if path is None:
            if missing_message is not None:
                raise NodeOverlayNotFoundError(missing_message, overlay_id=overlay_id)
            roots = [
                root
                for root in env.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep)
                if root
            ]
            message = (
                f"{overlay_id}: the overlay file is not configured; none was found at "
                f"<root>/{overlay_id}/{OVERLAY_FILE_NAME}; "
                f"{OVERLAY_ROOTS_ENV} names "
                + (", ".join(roots) if roots else "no root")
            )
            if file_env:
                message += f"; or set {file_env} to the overlay file"
            raise NodeOverlayNotFoundError(message, overlay_id=overlay_id)
        source = f"{file_env if pinned else OVERLAY_ROOTS_ENV}: overlay {path}"
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise NodeOverlayError(
                f"{source} is unreadable ({type(exc).__name__})"
            ) from None
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(str(part) for part in err["loc"]) or "<document>"
                for err in exc.errors(include_input=False, include_context=False)
            }
        )
        raise NodeOverlayError(
            f"{source} is invalid for {overlay_id} (ValidationError): fields {fields}"
        ) from None


def not_configured_message(
    node_name: str, setting: str, env_vars: tuple[str, ...] = ()
) -> str:
    """The error text of a deployment fact that nothing supplied."""
    overlay = (
        f"supply an overlay with field `{setting}` at "
        f"<root>/{node_name}/{OVERLAY_FILE_NAME} under a root named in {OVERLAY_ROOTS_ENV}"
    )
    sources = [f"set {name}" for name in env_vars] + [overlay]
    return f"{node_name}: {setting} is not configured; " + ", or ".join(sources)


def resolve_setting(
    node_name: str,
    setting: str,
    *,
    fields: frozenset[str],
    env_vars: tuple[str, ...] = (),
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve one deployment fact: the first set variable in ``env_vars``, else the overlay.

    Raises :class:`NodeOverlayError` naming how to supply it when neither does.
    """
    env = os.environ if environ is None else environ
    for name in env_vars:
        value = env.get(name, "").strip()
        if value:
            return value
    value = load_node_overlay(node_name, fields=fields, environ=env).get(setting, "")
    if not value:
        raise NodeOverlayError(not_configured_message(node_name, setting, env_vars))
    return value


def resolve_overlay_file(
    node_name: str,
    default: Path,
    *,
    env_var: str,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve a whole-file deployment config: the file ``env_var`` names, else the overlay.

    ``env_var`` pins a file and wins. Otherwise the first ``<root>/<node_name>/overlay.yaml``
    under ``ONEX_SKILL_OVERLAY_ROOTS`` is the file. With neither, ``default`` (the neutral
    file the package ships) is returned. A pinned file that does not exist raises
    :class:`NodeOverlayError` rather than falling through to a lower source.
    """
    env = os.environ if environ is None else environ
    pinned = env.get(env_var, "").strip()
    if pinned:
        path = Path(pinned)
        if not path.is_file():
            raise NodeOverlayError(f"{env_var}: {path} is not a file")
        return path
    return find_node_overlay(node_name, env) or default


PR_STATE_READ_NODE = "node_pr_state_read_effect"


def load_projection_api_url(
    environ: Mapping[str, str] | None = None, *, env_vars: tuple[str, ...] = ()
) -> str:
    """The pull request projection's address: a variable of ``env_vars``, else the settings store, else a declared file.

    The store is read first (OMN-28078): the address moves with one set and no file edit. A declared store that does
    not answer refuses, so a file's older address is never read behind it.
    """
    # Imported here: the overlay models are read through this module.
    from omnimarket.models.node_overlays.model_node_overlays import (
        ModelPrStateReadOverlay,
    )

    env = os.environ if environ is None else environ
    for name in env_vars:
        if value := env.get(name, "").strip():
            return value
    return load_structured_overlay(
        PR_STATE_READ_NODE,
        ModelPrStateReadOverlay,
        env,
        declared_only=True,
        missing_message=not_configured_message(
            PR_STATE_READ_NODE, "projection_api_url", env_vars
        ),
    ).projection_api_url


SWARM_REGISTRY_NODE = "node_swarm_registry_compute"
SWARM_REGISTRY_ENV = "OMNIMARKET_SWARM_ENDPOINT_REGISTRY"


def resolve_swarm_endpoint_registry_path(default: Path) -> Path:
    """The swarm endpoint registry in force: pinned file, else overlay, else ``default``."""
    return resolve_overlay_file(
        SWARM_REGISTRY_NODE, default, env_var=SWARM_REGISTRY_ENV
    )
