# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Transport-aware delegation dispatch-port selection.

The ports package — not the domain handler — owns the knowledge of which
transport a runtime bus represents. The handler asks this factory for a port
given the bus it was injected with; the factory returns the dispatch port whose
execution model matches that bus.

Two execution models exist (OMN-13601):

* In-memory single-process runtime (``onex delegate --bus inmemory``): the
  orchestrator is the only node booted; there is no co-deployed downstream
  delegation consumer of the runtime command topic. Publishing a runtime command
  and awaiting a terminal event would time out at the orchestrator's wait ceiling
  with no evidence row. The local in-process port instead resolves routing, runs
  the canonical LLM effect, applies the quality gate, and writes the sqlite
  evidence row — all in-process — so the bus-less CLI path is end-to-end
  functional.

* External broker runtime (deployed lanes): the full multi-node runtime,
  including the downstream delegation consumer, is co-deployed. The orchestrator
  publishes the runtime command and awaits the correlated terminal over the bus.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    ProtocolDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    ProtocolDelegationIdempotencyPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    ProtocolDelegationEventBus,
    RuntimeDelegationDispatchPort,
)


def _path_on_disk(folder: Path) -> Path | None:
    """``folder`` by its path on the disk itself, or None when it cannot be told.

    macOS shows the home folders at two paths, and only the system knows the
    longer one, which goes through the volume that holds them.
    """
    if sys.platform != "darwin":
        return folder
    import fcntl  # Windows has none

    with contextlib.suppress(OSError):
        opened = os.open(folder, os.O_RDONLY)
        try:
            # F_GETPATH_NOFIRMLINK in macOS's fcntl.h; Python does not name it.
            said = fcntl.fcntl(opened, 102, bytes(1024))
        finally:
            os.close(opened)
        return Path(os.fsdecode(said.rstrip(b"\0")))
    return None


def _holds(folder: Path, home: Path) -> bool:
    """Whether ``home`` is ``folder``, or is reached from it by its own last names.

    Comparing parents misses the macOS data volume, which holds the home folders but
    is not one of their parents (OMN-28180)."""
    names = home.parts[1:]
    for start in range(len(names) + 1):
        with contextlib.suppress(OSError):
            if folder.joinpath(*names[start:]).samefile(home):
                return True
    return False


def _file_tools_root() -> Path | None:
    """The folder the model may read, or None in the home folder or one above it.

    A terminal opens in the home folder, and a model must not be offered all of it
    (OMN-28180). Both ``~`` and the account's own home count, for ``HOME``
    can name another folder. ``samefile`` sees through links and letter case. With no
    home that can be opened, nothing is offered; an empty ``HOME`` reads as ``/``.
    """
    here = Path.cwd()
    named: list[Path] = []
    with contextlib.suppress(RuntimeError):
        named.append(Path("~").expanduser())
    # Windows has no pwd module, and a container user may have no account entry.
    with contextlib.suppress(ImportError, KeyError):
        import pwd

        named.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    # os.path.isdir, for Path.is_dir raises on a folder this user may not open.
    homes = [home.resolve() for home in named if os.path.isdir(home)]
    homes = [home for home in homes if home != Path("/")]
    again = [path for home in homes if (path := _path_on_disk(home))]
    # With a home whose other path is not known, any folder may be above it.
    if not homes or len(again) < len(homes):
        return None
    return None if any(_holds(here, home) for home in homes + again) else here


def select_delegation_dispatch_port(
    event_bus: ProtocolDelegationEventBus | None,
) -> ProtocolDelegationDispatchPort:
    """Return the dispatch port whose execution model matches ``event_bus``.

    * ``None`` or an in-memory bus → :class:`LocalDelegationDispatchPort`
      (in-process effect + quality gate + config-resolved evidence row).
    * Any other (external broker) bus → :class:`RuntimeDelegationDispatchPort`
      (publish runtime command, await terminal over the bus).

    OMN-14015: this factory is the composition root for the local port, so it
    resolves the evidence DB target from config here (via
    ``resolve_local_delegation_evidence_db`` — the projection runtime binding
    overlay, defaulting to the local SQLite target) and injects it through the
    port's ``evidence_db`` seam, rather than letting the port fall back to a
    baked-in default. This is what lets the bus-less CLI target the platform
    Postgres substrate purely by overlay.
    """
    if event_bus is None or isinstance(event_bus, EventBusInmemory):
        # Imported lazily so compile-only / payload-building paths and unit tests
        # do not require the local effect + projection stack.
        from omnimarket.models.delegation.wire import allow_lane_overlay_files
        from omnimarket.nodes.node_delegate_skill_orchestrator.ports.evidence_db_resolution import (
            resolve_local_delegation_evidence_db,
        )
        from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
            LocalDelegationDispatchPort,
        )
        from omnimarket.routing import dod_overlay

        # OMN-19215: this is the lane's `onex delegate` caller, not the customer
        # runtime. A lane process declares no settings store, so its packaged
        # local rungs take their window from the overlay files it names.
        allow_lane_overlay_files()

        # OMN-19528: the OMN-14001 overlay seam now reads the per-(task type,
        # model) DoD pass rate, the same signal the deployed-lane routing
        # consumer reads, instead of ``context_roi_scores``, and (OMN-19797)
        # learns from a class only while its eval false-pass line is MET.
        # No DSN, no reader:
        # the port's default reader returns None and routing stays static.
        dod_reader = dod_overlay.resolve_dod_outcome_reader()
        return LocalDelegationDispatchPort(
            evidence_db=resolve_local_delegation_evidence_db(),
            # OMN-19998: the in-process CLI and setup screen run from the user's
            # folder; the model may read it, read-only, and nothing outside it.
            file_tools_root=_file_tools_root(),
            roi_overlay_reader=(
                dod_overlay.dod_roi_overlay_reader(
                    dod_reader, dod_overlay.resolve_eval_line_reader()
                )
                if dod_reader is not None
                else None
            ),
        )
    return RuntimeDelegationDispatchPort(event_bus=event_bus)


def select_delegation_idempotency_port() -> ProtocolDelegationIdempotencyPort:
    """Return the durable claim port (OMN-18887).

    Resolved through the SAME evidence-DB seam the local dispatch port uses,
    so the claim lands on whichever target the projection binding overlay
    selects -- local SQLite by default, the Postgres substrate when one is
    configured -- and AC4's durability does not depend on which.

    There is deliberately no bus-conditional branch here. A redelivery is a
    transport event, but the exposure it creates is a PROVIDER CALL, and that
    is issued on every path: the bus consumer, the bus-less CLI, and the two
    other handler construction sites. A port that was a no-op off the bus
    would leave the CLI able to double-bill, which is the same defect wearing
    a different hat.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
        resolve_delegation_claim_store,
    )

    return resolve_delegation_claim_store()


__all__ = [
    "select_delegation_dispatch_port",
    "select_delegation_idempotency_port",
]
