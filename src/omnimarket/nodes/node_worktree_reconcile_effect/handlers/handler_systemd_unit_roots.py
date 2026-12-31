# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read what the installed systemd units run from (OMN-22736).

``systemctl list-unit-files`` names every service the user manager and the system manager know,
``systemctl cat`` prints each definition with its drop-ins, and the environment files a unit names
are read as well. Nothing here guesses: a manager that cannot be asked, a command that fails or a
required environment file that cannot be read raises :class:`UnitSnapshotError`, and the facts probe
turns that into a probe error, which keeps every tree. Four exceptions: a file the run user
cannot open falls back to the paths the host overlay declared it holds; a regular file of zero
bytes that cannot be opened names no path; a transient unit that is not running, runs from no
worktree and names a required environment file that is gone is skipped with a typed reason
(:class:`ModelSkippedUnit`) and the scan goes on (OMN-24901); and a system unit on the stored list
is passed over by name for a file the run user may not read, while the paths its definition names
still count (OMN-28167). No file mode is changed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.rules_unit_roots import (
    UnitRoots,
    environment_files,
    split_systemctl_cat,
    under_worktrees,
    unit_paths,
)
from omnimarket.models.model_skipped_unit import ModelSkippedUnit
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_units import (
    SCOPES,
    EnvironmentFileMissingError,
    EnvironmentFileUnreadableError,
    Runner,
    UnitSnapshotError,
    _read_environment_file,
    run_command,
)
from omnimarket.nodes.node_worktree_reconcile_effect.models.model_systemd_unit_roots import (
    ModelSystemdUnitRootsRequest,
)
from omnimarket.nodes.node_worktree_reconcile_effect.models.model_unreadable_unit_list import (
    ModelUnreadableUnitList,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_PACKAGE = "omnimarket.nodes.node_worktree_reconcile_effect"
#: The state ``systemctl list-unit-files`` prints for a unit created through the manager's API.
_TRANSIENT = "transient"
#: ActiveState values of a unit that is not running and is not about to run.
_NOT_RUNNING = frozenset({"failed", "inactive"})


def load_stored_unit_list(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> frozenset[str]:
    """The system units the settings store lists; none when it holds no record.

    A declared store, else the lane's, is asked. One that does not answer raises.
    """
    overlay_id = str(
        packaged_contract_value(_PACKAGE, "unreadable_unit_list_setting", "overlay_id")
    )
    if store is None:
        from omnimarket.handlers.overlay_store import declared_source

        store, _ = declared_source.resolve_declared_or_lane_store(overlay_id, environ)
    record = load_store_setting(
        overlay_id,
        ModelUnreadableUnitList,
        environ,
        store=store,
        default=ModelUnreadableUnitList(),
    )
    return frozenset(record.units_with_unreadable_environment)


class SystemdUnitRootReader:
    """The absolute paths every installed service names, with one unit that names each."""

    def __init__(
        self,
        *,
        run: Runner = run_command,
        scopes: Sequence[str] = SCOPES,
        declared_environment_files: Mapping[str, Sequence[str]] | None = None,
        read_file: Callable[[str], str] | None = None,
        unit_list: Callable[[], frozenset[str]] | None = None,
    ) -> None:
        self._run = run
        self._scopes = tuple(scopes)
        self._declared = declared_environment_files
        self._read_file = read_file
        self._unit_list = unit_list
        self._listed: tuple[frozenset[str], str] | None = None

    @classmethod
    def for_host(cls, declared: Mapping[str, Sequence[str]]) -> SystemdUnitRootReader:
        """The reader a host run uses: its declared files and the stored unit list."""
        return cls(declared_environment_files=declared, unit_list=load_stored_unit_list)

    def _listed_units(self) -> tuple[frozenset[str], str]:
        """The stored list and, when it could not be read, the exception class; read once."""
        if self._listed is None:
            self._listed = (frozenset(), "")
            if self._unit_list is not None:
                try:
                    self._listed = (self._unit_list(), "")
                except Exception as exc:  # an unread list passes over nothing
                    self._listed = (frozenset(), type(exc).__name__)
        return self._listed

    def _pass_over(
        self,
        scope: str,
        unit: str,
        refused: EnvironmentFileUnreadableError,
        skipped: list[ModelSkippedUnit],
    ) -> None:
        """Record a listed system unit's unreadable file as passed over, else refuse."""
        if scope != "--system":
            raise refused
        listed, unread = self._listed_units()
        if unread:
            raise UnitSnapshotError(f"{refused}; unit list unread: {unread}") from None
        if unit not in listed:
            raise refused
        record = ModelSkippedUnit(
            unit=unit,
            reason="environment_file_unreadable_listed_unit",
            path=refused.path,
        )
        if record not in skipped:
            skipped.append(record)

    def _systemctl(self, scope: str, verb: str, what: str, *args: str) -> str:
        done = self._run(["systemctl", scope, verb, *args])
        if done.returncode:
            raise UnitSnapshotError(
                f"systemctl {scope} {what} exited {done.returncode}"
            )
        return done.stdout

    def _skippable(
        self, scope: str, unit: str, state: str, paths: set[str], missing: str
    ) -> bool:
        """True for a transient unit that is not running and names no worktree.

        An installed unit, an active or starting unit and a unit that runs from (or whose missing
        file lies in) a worktree are never skipped: they are the cases the snapshot must refuse.
        """
        if state != _TRANSIENT or any(under_worktrees(p) for p in (*paths, missing)):
            return False
        shown = self._systemctl(
            scope,
            "show",
            f"show {unit}",
            unit,
            "--property=ActiveState",
            "--value",
        )
        return shown.strip() in _NOT_RUNNING

    def read(self) -> UnitRoots:
        return self.handle(ModelSystemdUnitRootsRequest(scopes=self._scopes))

    def handle(self, request: ModelSystemdUnitRootsRequest) -> UnitRoots:
        per_unit: dict[str, set[str]] = {}
        skipped: list[ModelSkippedUnit] = []
        for scope in request.scopes:
            listing = self._systemctl(
                scope,
                "list-unit-files",
                "list-unit-files",
                "--type=service",
                "--no-legend",
                "--plain",
            )
            states = {
                row[0]: "".join(row[1:2])
                for line in listing.splitlines()
                if (row := line.split())
            }
            if not states:
                continue
            cat = self._systemctl(scope, "cat", "cat", *states)
            units = split_systemctl_cat(cat)
            if not units:
                raise UnitSnapshotError(f"systemctl {scope} cat printed no unit")
            for name, text in units.items():
                found = set(unit_paths(text))
                try:
                    for file, optional in environment_files(text):
                        try:
                            found |= _read_environment_file(
                                file, optional, self._declared, self._read_file
                            )
                        except EnvironmentFileUnreadableError as unreadable:
                            self._pass_over(scope, name, unreadable, skipped)
                except EnvironmentFileMissingError as gone:
                    if not self._skippable(
                        scope, name, states.get(name, ""), found, gone.path
                    ):
                        raise
                    skipped.append(
                        ModelSkippedUnit(
                            unit=name,
                            reason="environment_file_missing",
                            path=gone.path,
                        )
                    )
                    continue
                per_unit.setdefault(name, set()).update(found)
        return UnitRoots.from_paths(per_unit, skipped)
