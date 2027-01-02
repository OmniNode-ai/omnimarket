# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store a process's declared source names, for a handler the runtime builds by its constructor alone.

The runtime auto-wires a node's handler from its ``contract.yaml`` and passes it only the bus, so a handler cannot
receive the store as an argument there. The source is declared in two places, read in this order: the process's
bootstrap inputs (``ONEX_SETTINGS_STORE_KIND`` and the inputs of its kind), then the bootstrap file the store provision
node's overlay declares (``bootstrap_file``). A process that declares neither has no store, and the caller keeps the
overlay file in force (bootstrap mode). A declared source that cannot be read or built raises: it is never skipped.

A lab lane's in-process ``onex delegate`` has no store inputs and no store password, so :func:`resolve_lane_overlay_store`
gives it the read ``onex settings get`` makes: the snapshot topic the store's projection publishes, on the bus the loader's
overlay names under a root the process declares (OMN-23631). A customer's install declares no such overlay.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml

from omnimarket.handlers.node_overlay_reader import (
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.bootstrap_file import parse_bootstrap_file
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.handlers.overlay_store.store_backend_registry import (
    ProtocolStoreBackend,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
    environ_secrets,
)

if TYPE_CHECKING:
    # Annotation only: importing the SPI protocol package costs a read process about a second (OMN-27756).
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

    from omnimarket.handlers.overlay_store.store_bus_snapshot import (
        BusSnapshotOverlayStore,
    )

PROVISION_NODE = "node_settings_store_provision_effect"
PROVISION_BOOTSTRAP_KEY = "bootstrap_file"


def _declared_bootstrap_inputs(environ: Mapping[str, str]) -> dict[str, str]:
    """The bindings of the bootstrap file the provision overlay declares, or none when it declares no file."""
    overlay = find_node_overlay(PROVISION_NODE, environ)
    if overlay is None:
        return {}
    document = yaml.safe_load(overlay.read_text(encoding="utf-8"))
    declared = (
        document.get(PROVISION_BOOTSTRAP_KEY) if isinstance(document, dict) else None
    )
    if not isinstance(declared, str) or not declared.strip():
        return {}
    return parse_bootstrap_file(Path(declared).expanduser().read_text(encoding="utf-8"))


#: A store a run has declared for itself; while it is set it stands in place of the process's declared source.
_SCOPED_STORE: ContextVar[ProtocolOverlayStore | None] = ContextVar(
    "scoped_overlay_store", default=None
)


@contextmanager
def overlay_store_scope(store: ProtocolOverlayStore) -> Iterator[None]:
    """Make ``store`` the declared store of this context, and put the previous one back after.

    The process's inputs are not changed and its own store is neither read nor written inside the scope.
    """
    previous = _SCOPED_STORE.set(store)
    try:
        yield
    finally:
        _SCOPED_STORE.reset(previous)


def scoped_overlay_store() -> ProtocolOverlayStore | None:
    """The store the current context declared for itself, or ``None``."""
    return _SCOPED_STORE.get()


def resolve_declared_overlay_store(
    environ: Mapping[str, str],
    *,
    backends: Mapping[str, ProtocolStoreBackend] | None = None,
    bootstrap_overlay: bool = True,
) -> ProtocolOverlayStore | None:
    """The store the declared source names, or None when the process declares none.

    A store declared by :func:`overlay_store_scope` wins over the process's inputs.

    ``bootstrap_overlay=False`` (the customer-path read, OMN-27465) names the store from the process's own inputs alone and
    never opens an overlay root to find the bootstrap file.
    """
    scoped = scoped_overlay_store()
    if scoped is not None:
        return scoped
    inputs = dict(environ)
    if bootstrap_overlay and not inputs.get(KIND_INPUT, "").strip():
        inputs = {**_declared_bootstrap_inputs(environ), **environ}
    if not inputs.get(KIND_INPUT, "").strip():
        return None
    return build_overlay_store(
        inputs,
        backends=backends,
        fetch_secrets=environ_secrets(environ),
    )


@dataclass(frozen=True)
class LaneStore:
    """The store and the name a refusal gives it."""

    store: BusSnapshotOverlayStore
    name: str


def resolve_lane_overlay_store(
    environ: Mapping[str, str], *, files: bool = False, own_reader: bool = False
) -> LaneStore | None:
    """The lane's snapshot store, or ``None`` when a store is declared or no searched root names the loader's overlay.

    ``files=False`` searches the roots the process declares. ``files=True`` searches every root ``onex settings get``
    searches, the host's store root and overlay clones among them, which a lab host that declares no root needs
    (OMN-18925). ``own_reader=True`` builds a reader that nothing else holds, so its first read listens (OMN-28660).
    """
    if environ.get(KIND_INPUT, "").strip():
        return None
    # Imported here: the loader's runtime reads its settings through the modules that import this one.
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        LOADER_NODE,
    )

    try:
        # store=None: this overlay names the store's own bus, so it is read before the store.
        overlay = load_structured_overlay(
            LOADER_NODE,
            ModelOverlayStoreLoadOverlay,
            environ,
            store=None,
            files=files,
        )
    except NodeOverlayNotFoundError:
        return None
    from omnimarket.handlers.overlay_store.bus_opener import workspace_root

    build = _store_at.__wrapped__ if own_reader else _store_at
    return build(
        overlay.bus, overlay.bus_lane, overlay.kafka_bootstrap, workspace_root(environ)
    )


def resolve_declared_or_lane_store(
    overlay_id: str, environ: Mapping[str, str] | None = None
) -> tuple[ProtocolOverlayStore | None, bool]:
    """The store the process declares, else the lane's snapshot store, and whether it is the lane's (OMN-28167).

    The lane's store is searched where ``onex settings get`` searches. A declared source, or a pointer to the lane's
    store, that cannot be used is a store that did not answer. ``(None, False)`` when the process names neither.
    """
    env = os.environ if environ is None else environ
    declared = customer_path_settings.declared_store_from_inputs(overlay_id, env)
    if declared is not None:
        return declared, False
    try:
        lane = resolve_lane_overlay_store(env, files=True)
    except Exception as exc:  # a pointer to the store that cannot be used is a store that did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{overlay_id}: the settings store did not answer; its bus could not be named ({type(exc).__name__})",
            overlay_id=overlay_id,
        ) from None
    return (None, False) if lane is None else (lane.store, True)


def resolve_process_overlay_store(
    environ: Mapping[str, str] | None = None, *, own_reader: bool = False
) -> tuple[ProtocolOverlayStore | None, Mapping[str, str]]:
    """The declared store, else the lane's snapshot store, and the bootstrap inputs that named it (OMN-19513).

    ``environ`` defaults to the process environment. The store is None when the process declares neither.
    """
    env = os.environ if environ is None else environ
    store = resolve_declared_overlay_store(env)
    if store is None:
        lane = resolve_lane_overlay_store(env, own_reader=own_reader)
        store = None if lane is None else lane.store
    return store, env


@cache
def _store_at(
    bus: Literal["kafka", "inmemory"],
    bus_lane: str | None,
    kafka_bootstrap: str | None,
    root: Path | None,
) -> LaneStore:
    """One store per declared bus per process, so one in-process run reads the topic once."""
    # Imported here: the bus opener's package imports modules that read this one.
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
    )
    from omnimarket.handlers.overlay_store.store_bus_snapshot import (
        BusSnapshotOverlayStore,
    )
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        _contract,
    )

    contract = _contract()
    config = contract["config"]
    topic = contract["snapshot_read"]["topic"]

    def open_bus() -> Any:
        return open_lane_bus(
            bus=bus,
            lane=None if kafka_bootstrap or bus == "inmemory" else bus_lane,
            kafka_bootstrap=kafka_bootstrap,
            root=root,
        )

    return LaneStore(
        store=BusSnapshotOverlayStore(
            open_bus=open_bus,
            topic=topic,
            group_prefix=config["group_prefix"],
            window_s=float(config["read_window_s"]),
            idle_stop_s=float(config["read_idle_stop_s"]),
            max_window_s=float(config["read_max_window_s"]),
            tail_max_age_s=float(config["read_tail_max_age_s"]),
        ),
        name=f"snapshot topic {topic} on lane {bus_lane or bus}",
    )


__all__ = [
    "LaneStore",
    "overlay_store_scope",
    "resolve_declared_overlay_store",
    "resolve_lane_overlay_store",
    "scoped_overlay_store",
]
