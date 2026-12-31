# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Age out lane scratch/results, evict runner work and prune uv caches on a host.

Every host, path and number the node acts on is a field of the overlay model. The contract declares
only the bounds an overlay may not exceed. A pass refuses before it reads or removes anything when a
declaration is unsafe; otherwise it runs the requested classes and reports what it removed, kept
and freed.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import fnmatch
import json
import os
import re
import stat
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_host_retention_effect.container.container_host_retention import (
    HOST_RETENTION_SERVICES,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_cold_store import (
    ColdStoreIO,
    cold_store_refusals,
    run_cold_store,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    _Pass,
    describe_error,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ArchivePort,
    HostRetentionPorts,
    LaneLedgerState,
    LaneReceiptsPort,
    NotFinishedError,
    PreCommitStorePort,
    RemovalDeniedError,
    UvCacheInUseError,
    read_references_portable,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_superseded import (
    FolderChecks,
    run_superseded,
    superseded_refusals,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_trim import (
    trim_runs,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_uv_cache_cap import (
    evict_for_free_disk,
    evict_oldest,
    evict_over_cap,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelAgeClass,
    ModelClassTotals,
    ModelDiskReading,
    ModelHostRetention,
    ModelHostRetentionOverlay,
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
    ModelLedgerLoader,
    ModelRetentionBounds,
    ModelRetentionItem,
    ModelRunnerGroup,
    ModelRunnerMount,
    ModelTerminalGuard,
    ModelTrimRule,
    ModelUvBucketBound,
    ModelUvCache,
    ModelUvCacheCap,
    ModelUvFreeDiskRule,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    ModelHostRetentionSettingsRequest,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    RefusalError as RefusalError,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
    SETTINGS_PROTOCOL,
    ProtocolHostRetentionSettings,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    load_file_policy,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
    ScanBudgetSpentError,
    _held_names,
    _remove,
    _scan,
    tree_bytes,
)

NODE_NAME = "node_host_retention_effect"
if TYPE_CHECKING:
    from types import SimpleNamespace

    from omnibase_core.container import ModelONEXContainer

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"

_RUNNER_ID = re.compile(r"[A-Za-z0-9_-]+")
RUNNER_WORK = "runner_work"
PRE_COMMIT_INDEX = "db.db"
_monotonic = time.monotonic
_sleep = time.sleep
UV_CACHE = "uv_cache"


def load_contract(contract_path: Path = CONTRACT_PATH) -> dict[str, Any]:
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise RefusalError(f"{contract_path}: the contract must be a mapping")
    return document


def load_bounds(contract_path: Path = CONTRACT_PATH) -> ModelRetentionBounds:
    return ModelRetentionBounds.model_validate(
        load_contract(contract_path)["retention_bounds"]
    )


def host_row(overlay: ModelHostRetentionOverlay, host_name: str) -> ModelHostRetention:
    names = [row.name for row in overlay.hosts]
    if len(set(names)) != len(names):
        raise RefusalError("a host is declared more than once in the overlay")
    for row in overlay.hosts:
        if row.name == host_name:
            return row
    raise RefusalError(
        f"{host_name}: not in the {NODE_NAME} overlay, so no retention is declared for it"
    )


def _check_declared_path(path: str, leaf_names: tuple[str, ...], what: str) -> Path:
    declared = Path(path)
    if not declared.is_absolute() or os.path.normpath(path) != path or path == "/":
        raise RefusalError(f"{what} {path!r} must be an absolute, normalised path")
    if declared.name not in leaf_names:
        raise RefusalError(
            f"{what} {path!r} is named {declared.name!r}; the contract allows only "
            f"{', '.join(leaf_names)}"
        )
    if declared.is_symlink() or os.path.realpath(path) != path:
        raise RefusalError(f"{what} {path!r} is a symlink or sits under one")
    return declared


def _terminal_refusals(
    age: ModelAgeClass, terminal: ModelTerminalGuard, bounds: ModelRetentionBounds
) -> list[str]:
    """Every refusal text for the terminal guard of one age class (empty when valid)."""
    refusals: list[str] = []
    loader = terminal.loader
    allowed = bounds.terminal_loader
    floor = (
        bounds.min_terminal_keep_days
        if bounds.min_terminal_keep_days is not None
        else bounds.min_keep_days
    )
    if terminal.terminal_keep_days < floor:
        refusals.append(
            f"{age.name}: terminal_keep_days {terminal.terminal_keep_days} is below the "
            f"contract minimum {floor}"
        )
    for suffix, days in terminal.terminal_keep_days_by_suffix.items():
        if days < floor:
            refusals.append(
                f"{age.name}: terminal_keep_days_by_suffix {suffix!r} {days} is below the "
                f"contract minimum {floor}"
            )
    if allowed is None:
        refusals.append(f"{age.name}: the contract allows no terminal ledger loader")
        return refusals
    if tuple(loader.argv[-2:]) != ("-m", allowed.module):
        refusals.append(
            f"{age.name}: the terminal loader command must end with -m {allowed.module}"
        )
    if loader.window_hours > allowed.max_window_hours:
        refusals.append(
            f"{age.name}: terminal loader window_hours {loader.window_hours} is above the "
            f"contract maximum {allowed.max_window_hours}"
        )
    longest = max(
        (terminal.terminal_keep_days, *terminal.terminal_keep_days_by_suffix.values())
    )
    if loader.window_hours <= longest * 24:
        refusals.append(
            f"{age.name}: terminal loader window_hours {loader.window_hours} cannot hold a "
            f"TERMINAL {longest} days old"
        )
    return refusals


def _trim_refusals(
    age: ModelAgeClass, trim: ModelTrimRule, bounds: ModelRetentionBounds
) -> list[str]:
    """Every refusal text for the trim rule of one age class (empty when valid)."""
    if bounds.min_trim_keep_days is None or bounds.terminal_loader is None:
        return [f"{age.name}: the contract allows no trim"]
    refusals: list[str] = []
    if age.keep_days < bounds.min_trim_keep_days:
        refusals.append(
            f"{age.name}: keep_days {age.keep_days} is below the trim minimum {bounds.min_trim_keep_days}"
        )
    extra = sorted(set(trim.context_drop_names) - set(bounds.trim_context_drop_names))
    if extra:
        refusals.append(
            f"{age.name}: the contract does not allow a trim to drop {', '.join(extra)}"
        )
    allowed = bounds.terminal_loader
    if tuple(trim.loader.argv[-2:]) != ("-m", allowed.module):
        refusals.append(
            f"{age.name}: the trim loader command must end with -m {allowed.module}"
        )
    if trim.loader.window_hours > allowed.max_window_hours:
        refusals.append(
            f"{age.name}: trim loader window_hours {trim.loader.window_hours} is above the "
            f"contract maximum {allowed.max_window_hours}"
        )
    return refusals


def consent_archive_roots() -> dict[str, str]:
    """The real path of every folder node_retention_cleanup's policy archives, with its entry as the label.

    The operator's archive consent holds while an entry is disabled (this node owns the folder then), so
    every entry whose action is archive counts, enabled or not.
    """
    labels: dict[str, list[str]] = {}
    for entry in load_file_policy().entries:
        if entry.action == "archive":
            path = os.path.realpath(os.path.expandvars(os.path.expanduser(entry.path)))
            labels.setdefault(path, []).append(
                f"{entry.name} ({entry.consent_ref or 'archive rule'})"
            )
    return {path: ", ".join(names) for path, names in labels.items()}


def _outside_lane_run_roots(
    row: ModelHostRetention, age: ModelAgeClass, lane_run_roots_only: bool
) -> bool:
    """True when the pass is restricted to lane run roots and this lane_results class is not on one."""
    return (
        lane_run_roots_only
        and age.kind == "lane_results"
        and age.root not in row.lane_run_roots
    )


def _not_named(age: ModelAgeClass, age_class_names: Collection[str]) -> bool:
    """True when the pass names age classes and this one is not among them."""
    return bool(age_class_names) and age.name not in age_class_names


def validate_declarations(
    row: ModelHostRetention,
    bounds: ModelRetentionBounds,
    consent_roots: Mapping[str, str] | None = None,
    classes: Collection[str] = (),
    lane_run_roots_only: bool = False,
    age_class_names: Collection[str] = (),
) -> list[str]:
    """Every refusal text for a host row (empty when valid).

    ``consent_roots`` defaults to the folders node_retention_cleanup's policy archives: a lane_results
    class on one of them that does not archive is refused.

    ``classes`` is the classes the pass is asked to run (empty: every class). A declaration is checked for each
    class that runs and for no other: a pass that only trims the uv cache never touches the runner roots, and a
    declaration it never reads cannot make a removal unsafe. Every check of a class that runs applies in full.
    ``lane_run_roots_only`` leaves out the lane_results classes that are not on a declared lane run root.
    """

    def runs(kind: str) -> bool:
        return not classes or kind in classes

    refusals: list[str] = row.consent_refusals(
        consent_archive_roots() if consent_roots is None else consent_roots,
        classes,
    )
    for age in row.age_classes:
        if (
            not runs(age.kind)
            or _outside_lane_run_roots(row, age, lane_run_roots_only)
            or _not_named(age, age_class_names)
        ):
            continue
        try:
            _check_declared_path(
                age.root, bounds.root_leaf_names[age.kind], "age class root"
            )
        except RefusalError as exc:
            refusals.append(str(exc))
        if age.keep_days < bounds.min_keep_days:
            refusals.append(
                f"{age.name}: keep_days {age.keep_days} is below the contract minimum "
                f"{bounds.min_keep_days}"
            )
        terminal = age.terminal
        if terminal is not None:
            refusals.extend(_terminal_refusals(age, terminal, bounds))
        if age.trim is not None:
            refusals.extend(_trim_refusals(age, age.trim, bounds))
        if (
            age.kind == "pre_commit_store"
            and age.index_db is not None
            and Path(age.index_db).parent != Path(age.root)
        ):
            refusals.append(
                f"{age.name}: index_db {age.index_db!r} must sit directly inside the root"
            )
    for group in row.runner_groups if runs("runner_work") else ():
        for runner_id in group.ids:
            if not _RUNNER_ID.fullmatch(runner_id):
                refusals.append(f"runner id {runner_id!r} must match [A-Za-z0-9_-]+")
        for mount in group.mounts:
            for runner_id in group.ids:
                host_root = mount.host_root_template.format(id=runner_id)
                try:
                    _check_declared_path(
                        host_root,
                        bounds.root_leaf_names["runner_mount"],
                        "runner host root",
                    )
                except RefusalError as exc:
                    refusals.append(str(exc))
            container_root = mount.container_root
            parts = container_root.split("/")
            if (
                container_root.startswith("/")
                or ".." in parts
                or os.path.normpath(container_root) != container_root
                or not any(
                    container_root == allowed
                    or container_root.startswith(allowed + "/")
                    for allowed in bounds.allowed_container_roots
                )
            ):
                refusals.append(
                    f"container root {container_root!r} is not under an allowed container root"
                )
    for cache in row.uv_caches if runs("uv_cache") else ():
        try:
            _check_declared_path(
                cache.path, bounds.root_leaf_names["uv_cache"], "uv cache path"
            )
        except RefusalError as exc:
            refusals.append(str(exc))
        if cache.timeout_seconds > bounds.uv_cache_max_timeout_seconds:
            refusals.append(
                f"uv cache {cache.path}: timeout_seconds {cache.timeout_seconds:g} is above the "
                f"contract maximum {bounds.uv_cache_max_timeout_seconds:g}"
            )
        for label, rule in (("cap", cache.cap), ("free_disk", cache.free_disk)):
            if rule is None:
                continue
            for bucket in rule.buckets:
                if bucket not in bounds.uv_evictable_buckets:
                    refusals.append(
                        f"uv cache {cache.path}: {label} bucket {bucket!r} is not named by "
                        f"the contract, which allows only "
                        f"{', '.join(sorted(bounds.uv_evictable_buckets)) or 'none'}"
                    )
            if rule.keep_days < bounds.min_keep_days:
                refusals.append(
                    f"uv cache {cache.path}: {label} keep_days {rule.keep_days} is below the "
                    f"contract minimum {bounds.min_keep_days}"
                )
            urgent = getattr(rule, "urgent_keep_days", None)
            if urgent is not None and urgent < bounds.min_keep_days:
                refusals.append(
                    f"uv cache {cache.path}: {label} urgent_keep_days {urgent} is below the "
                    f"contract minimum {bounds.min_keep_days}"
                )
    if row.cold_store is not None and runs("cold_store"):
        refusals.extend(cold_store_refusals(row.cold_store, bounds.cold_store))
    if runs("superseded_cache"):
        refusals.extend(superseded_refusals(row, bounds))
    return refusals


_GIB = 2**30
_DAY = 86400
# The most one entry's tree walk may take: one huge or slow tree is kept and named, and the class goes on to the entries
# after it (a recorded 502 s walk of one lane run root spent the class budget and removed 0 entries).
_ENTRY_SCAN_SECONDS = 60.0


def _held_by_mount(entry: Path, sources: set[str]) -> bool:
    """A running container bind-mounts the entry or something inside it."""
    text = str(entry)
    return any(source == text or source.startswith(text + "/") for source in sources)


_LANE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _finished(
    age: ModelAgeClass,
    entry_name: str,
    states: dict[str, LaneLedgerState],
    receipts: LaneReceiptsPort,
    now: float,
) -> tuple[str, str | None]:
    """Why the terminal guard keeps the entry, or the evidence that said its lane finished.

    Exactly one of the pair is set: a keep reason, or a finished_by (``ledger`` for a lane TERMINAL
    old enough in the ledger window, ``receipt_final`` or ``receipt_dead`` for a lane judged by its
    own receipt files). A lane the window holds no TERMINAL for is judged by its receipts when the
    guard declares them, and kept as ``finished_unknown`` when they cannot say.
    """
    terminal = age.terminal
    assert terminal is not None  # only a class with a terminal guard calls _finished
    match = re.compile(terminal.lane_pattern).fullmatch(entry_name)
    if match is None:
        return "", "lane_unnamed"
    lane = match.group("lane")
    state = states.get(lane)
    if state is not None:
        if state.claim is not None and (
            state.terminal is None or state.claim > state.terminal
        ):
            return "", "lane_open"
        if state.terminal is not None:
            keep_days = terminal.terminal_keep_days
            for suffix, days in terminal.terminal_keep_days_by_suffix.items():
                if entry_name.endswith(suffix):
                    keep_days = days
            if state.terminal > now - keep_days * _DAY:
                return "", "terminal_too_new"
            return "ledger", None
    run = match.groupdict().get("run") or ""
    for token in [lane, run] if run else [lane]:
        if not _LANE_TOKEN.fullmatch(token) or ".." in token:
            return "", "finished_unknown"
    reading = receipts.read(
        terminal.receipt.root, terminal.receipt.glob.format(lane=lane, run=run)
    )
    if reading.files == 0 or reading.unreadable > 0:
        return "", "finished_unknown"
    if reading.not_final == 0:
        return "receipt_final", None
    dead = terminal.receipt.dead_after_days
    if dead is not None and reading.newest_mtime < now - dead * _DAY:
        return "receipt_dead", None
    return "", "receipt_not_final"


def _gone(entry: Path) -> bool:
    """True when nothing is left of an entry: its owner removed it while the pass worked on it, which is no failure."""
    return not os.path.lexists(entry)


def _lost_inside(entry: Path, exc: OSError) -> bool:
    """A file of the entry vanished under the pass; the entry itself is still there."""
    return (
        isinstance(exc, FileNotFoundError)
        and exc.filename is not None
        and not _gone(entry)
        and (
            not os.path.isabs(str(exc.filename))
            or str(exc.filename).startswith(f"{entry}{os.sep}")
        )
    )


def _size_within_budget(path: Path, *, out: _Pass) -> int | None:
    """The bytes under ``path``, or None when they were not read inside the entry's scan budget."""
    try:
        return tree_bytes(path, out.entry_spent(_ENTRY_SCAN_SECONDS))
    except ScanBudgetSpentError:
        return None


def _remove_entry(entry: Path, uid: int) -> None:
    """``_remove``, again when another program removed a file of the entry first (OMN-28189); the third loss is raised."""
    for _ in range(2):
        try:
            _remove(entry, uid)
            return
        except FileNotFoundError:
            if _gone(entry):
                raise
    _remove(entry, uid)


@contextlib.contextmanager
def _held_folder(root: Path, dry_run: bool) -> Iterator[bool]:
    """Hold ``root`` for one pass: false when another pass of this host holds it (OMN-28183).

    Two units both own the run folders of a host's second data volume and both start on the full hour; each lost files
    the other had just removed. The lock is on the folder itself, so passes that name the class differently still meet,
    and it ends with the process. A dry run removes nothing and holds nothing.
    """
    if dry_run or not root.is_dir():
        yield True
        return
    handle = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(handle)


def _age_class(
    age: ModelAgeClass,
    bounds: ModelRetentionBounds,
    *,
    now: float,
    uid: int,
    dry_run: bool,
    refs: ProcessReferences,
    live: set[str],
    mounts: set[str],
    unit_refs: ProcessReferences,
    store: PreCommitStorePort,
    states: dict[str, LaneLedgerState] | None,
    receipts: LaneReceiptsPort,
    archive: ArchivePort,
    host: str,
    out: _Pass,
) -> None:
    root = Path(age.root)
    out.begin(age.name)
    if not root.is_dir():
        out.absent.append(age.root)
        return
    cutoff = now - age.keep_days * _DAY
    held = _held_names(root, refs)
    unit_held = _held_names(root, unit_refs)
    device = root.lstat().st_dev
    protected = [re.compile(pattern) for pattern in age.protected_name_patterns]
    archive_root = archive.root(host) if (age.archive or age.evidence_globs) else None
    archive_unavailable_reported = False
    unarchived_count = 0
    unarchived_bytes = 0
    # One lstat per entry first (OMN-27984): visiting in name order spent the whole class budget on new entries
    # before the first old one. An entry changed after the cutoff is too_new without the per-entry scan, unless the
    # class removes a finished lane's entry whatever its age; the rest are visited oldest first.
    ages_out_by_finish = age.terminal is not None and age.terminal.finished_ignores_age
    candidates: list[tuple[float, str, Path, os.stat_result]] = []
    for entry in root.iterdir():
        try:
            info = entry.lstat()
        except OSError:
            continue
        changed = max(info.st_mtime, info.st_ctime)
        if changed >= cutoff and not ages_out_by_finish:
            out.keep(age.name, str(entry), "too_new")
            continue
        candidates.append((changed, entry.name, entry, info))
    candidates.sort(key=lambda item: (item[0], item[1]))
    for position, (_, _, entry, info) in enumerate(candidates):
        if out.spent():
            out.errors.append(f"{age.name}: time budget spent")
            out.budget_spent(age.name, len(candidates) - position)
            break
        path = str(entry)
        reason: str | None = None
        finished_by = ""
        if info.st_uid != uid:
            reason = "foreign_owner"
        elif (
            (
                age.kind == "pre_commit_store"
                and (entry.is_symlink() or not entry.is_dir())
            )
            or any(p.fullmatch(entry.name) for p in protected)
            or (entry.name in bounds.protected_leaf_names_always)
        ):
            reason = "protected"
        elif entry.name in held:
            reason = "held_by_process"
        elif entry.name in unit_held:
            reason = "referenced_by_unit"
        elif _held_by_mount(entry, mounts):
            reason = "mounted_by_container"
        elif any(lane in entry.name for lane in live):
            reason = "live_lane"
        else:
            if age.terminal is not None:
                finished_by, reason = _finished(
                    age, entry.name, states or {}, receipts, now
                )
            if reason is None and not (
                finished_by
                and age.terminal is not None
                and age.terminal.finished_ignores_age
            ):
                try:
                    scan = _scan(
                        entry,
                        device,
                        cutoff,
                        spent=out.entry_spent(_ENTRY_SCAN_SECONDS),
                    )
                except ScanBudgetSpentError:
                    out.keep(age.name, path, "scan_budget")
                    out.errors.append(
                        f"{path}: scan did not finish in {_ENTRY_SCAN_SECONDS:.0f} s; entry kept"
                    )
                    continue
                if scan.special:
                    reason = "special_file"
                elif scan.newest >= cutoff:
                    reason = "too_new"
        if reason is None and age.archive and not archive.archivable(entry):
            reason = "not_archivable"
        if reason is not None:
            out.keep(age.name, path, reason)
            continue
        dest: Path | None = None
        evidence_dir: Path | None = None
        if age.archive or age.evidence_globs:
            if archive_root is None:
                # One error per class, not per entry. The dry run says a real run would remove
                # nothing; the real run counts what it kept after the entry loop.
                if dry_run and not archive_unavailable_reported:
                    out.errors.append(
                        f"{age.name}: archive root unavailable: a real run would "
                        "remove nothing"
                    )
                    archive_unavailable_reported = True
                if not dry_run:
                    out.keep(age.name, path, "archive_unavailable")
                    unarchived_count += 1
                    try:
                        unarchived_bytes += tree_bytes(
                            entry, out.entry_spent(_ENTRY_SCAN_SECONDS)
                        )
                    except ScanBudgetSpentError:
                        out.errors.append(
                            f"{path}: size read did not finish in {_ENTRY_SCAN_SECONDS:.0f} s"
                        )
                    continue
            elif age.archive:
                suffix = ".tar.gz" if entry.is_dir() else ".gz"
                stamp = datetime.fromtimestamp(scan.newest, UTC).strftime(
                    "%Y%m%dT%H%M%SZ"
                )
                dest = archive_root / host / age.name / f"{entry.name}.{stamp}{suffix}"
            else:
                evidence_dir = archive_root / host / age.name / f"{entry.name}.evidence"
        try:
            size = tree_bytes(entry, out.entry_spent(_ENTRY_SCAN_SECONDS))
        except ScanBudgetSpentError:
            out.keep(age.name, path, "scan_budget")
            out.errors.append(
                f"{path}: size read did not finish in {_ENTRY_SCAN_SECONDS:.0f} s; entry kept"
            )
            continue
        out.propose(
            ModelRetentionItem(
                class_name=age.name,
                path=path,
                bytes=size,
                action="remove",
                finished_by=finished_by,
                archived_to=str(dest) if dest is not None else "",
            )
        )
        if dry_run:
            continue
        if age.kind == "pre_commit_store" and age.index_db is not None:
            try:
                result = store.forget(age.index_db, path)
            except OSError as exc:
                out.errors.append(f"{entry}: {describe_error(exc)}")
                continue
            if result == "locked":
                out.keep(age.name, path, "store_locked")
                continue
        if evidence_dir is not None:
            try:
                archive.save_evidence(
                    entry, evidence_dir, age.evidence_globs, age.evidence_max_bytes
                )
            except OSError as exc:
                if _gone(entry):
                    out.keep(age.name, path, "already_gone")
                    continue
                if _lost_inside(entry, exc):
                    out.keep(age.name, path, "changed_under_pass")
                    continue
                out.errors.append(f"{entry}: evidence {describe_error(exc)}")
                continue
        if age.archive and dest is not None:
            try:
                archive.archive(entry, dest)
                if not archive.synced(dest):
                    out.keep(age.name, path, "pending_sync")
                    continue
                archive.verify(entry, dest)
            except OSError as exc:
                if _gone(entry):
                    out.keep(age.name, path, "already_gone")
                    continue
                if _lost_inside(entry, exc):
                    out.keep(age.name, path, "changed_under_pass")
                    continue
                out.errors.append(f"{entry}: archive {describe_error(exc)}")
                continue
            out.archived_one(age.name)
        try:
            _remove_entry(entry, uid)
        except OSError as exc:
            if _gone(entry):
                out.keep(age.name, path, "already_gone")
                continue
            out.errors.append(f"{entry}: {describe_error(exc)}")
            continue
        out.done(age.name, size, path)
    if unarchived_count:
        # One error per class, not per entry: the real run kept these and removed nothing, so the pass must not read ok.
        out.errors.append(
            f"{age.name}: archive root unavailable: kept {unarchived_count} entries "
            f"({unarchived_bytes} bytes), removed nothing"
        )


@dataclass(frozen=True)
class _RunnerExcess:
    """What one mounted folder of a busy runner holds over its limit, measured while the job runs."""

    mount: ModelRunnerMount
    host_root: Path
    entries: tuple[tuple[str, int], ...]

    @property
    def aside(self) -> str:
        """The folder the excess is renamed into: in the same mount, and one no job reads or resets.

        The before-job hook of the runner image resets the work folder but keeps `_tool`, so an entry set aside there is
        never deleted on a job's time.
        """
        inner = "_tool/.evicted" if self.host_root.name == "work" else ".evicted"
        return f"{self.mount.container_root}/{inner}"


def _bytes_up_to(path: Path, cap: int, seconds: float) -> int:
    """Allocated bytes under ``path``, read only until they pass ``cap``; an entry not sized in ``seconds`` counts as past it.

    A cache over its limit goes whole, so its full size is never needed. On a slow, busy disk the full walk of one
    runner's 25 GiB cache took over 26 minutes and left the other classes of the pass no time.
    """
    deadline = _monotonic() + seconds
    seen: set[tuple[int, int]] = set()
    total = 0
    stack = [path]
    while stack:
        if total > cap:
            return total
        if _monotonic() > deadline:
            return max(total, cap + 1)
        current = stack.pop()
        try:
            info = current.lstat()
        except OSError:
            continue
        if (info.st_dev, info.st_ino) not in seen:
            seen.add((info.st_dev, info.st_ino))
            total += info.st_blocks * 512
        if stat.S_ISDIR(info.st_mode):
            with contextlib.suppress(OSError):
                stack.extend(current.iterdir())
    return total


def _disposable_entries(
    mount: ModelRunnerMount,
    host_root: Path,
    bounds: ModelRetentionBounds,
    out: _Pass,
    size_of: Callable[[Path], int] = tree_bytes,
) -> list[tuple[Path, int]]:
    """The folder's direct entries a pass may take, with their sizes, the largest first."""
    found: list[tuple[Path, int]] = []
    for entry in sorted(host_root.iterdir(), key=lambda item: item.name):
        if entry.name in mount.protected_names or (
            entry.name in bounds.protected_leaf_names_always
        ):
            out.keep(RUNNER_WORK, str(entry), "protected")
        elif any(fnmatch.fnmatch(entry.name, pat) for pat in mount.disposable_patterns):
            found.append((entry, size_of(entry)))
    return sorted(found, key=lambda item: (-item[1], item[0].name))


def _leave_denied(denied: RemovalDeniedError, out: _Pass) -> None:
    """Name what another user holds and leave it: the runner's own user cannot remove it, and nothing here runs as root."""
    for path in denied.paths:
        out.keep(RUNNER_WORK, path, "not_removable")


def _clear_leftovers(
    group: ModelRunnerGroup,
    runner_id: str,
    bounds: ModelRetentionBounds,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """Remove what an earlier pass set aside and did not finish removing; no job reads it, so it goes while one runs."""
    container = group.container_template.format(id=runner_id)
    for mount in group.mounts:
        host_root = Path(mount.host_root_template.format(id=runner_id))
        aside = _RunnerExcess(mount, host_root, ()).aside
        if not (host_root / aside.removeprefix(f"{mount.container_root}/")).is_dir():
            continue
        try:
            ports.runner_remove.remove(
                container,
                group.container_user,
                aside,
                bounds.runner_aside_remove_seconds,
            )
        except RemovalDeniedError as exc:
            _leave_denied(exc, out)
        except OSError as exc:
            out.errors.append(f"{host_root}: {describe_error(exc)}")


def _measure_excess(
    group: ModelRunnerGroup,
    runner_id: str,
    bounds: ModelRetentionBounds,
    out: _Pass,
) -> list[_RunnerExcess]:
    found: list[_RunnerExcess] = []
    for mount in group.mounts:
        host_root = Path(mount.host_root_template.format(id=runner_id))
        if not host_root.is_dir():
            out.absent.append(str(host_root))
            continue
        limit = int(mount.keep_gib * _GIB)
        candidates = _disposable_entries(
            mount,
            host_root,
            bounds,
            out,
            partial(
                _bytes_up_to, cap=limit, seconds=bounds.runner_entry_measure_seconds
            ),
        )
        remaining = sum(size for _, size in candidates)
        entries: list[tuple[str, int]] = []
        for entry, size in candidates:
            if remaining <= mount.keep_gib * _GIB:
                break
            entries.append((entry.name, size))
            remaining -= size
        if entries:
            found.append(_RunnerExcess(mount, host_root, tuple(entries)))
    return found


def _propose_excess(container: str, excess: _RunnerExcess, out: _Pass) -> None:
    for name, size in excess.entries:
        out.propose(
            ModelRetentionItem(
                class_name=RUNNER_WORK,
                path=str(excess.host_root / name),
                bytes=size,
                action="evict",
                reason=f"{container}:{excess.mount.container_root}/{name}",
            )
        )


def _set_aside_in_the_gap(
    container: str,
    user: str,
    excess: list[_RunnerExcess],
    ports: HostRetentionPorts,
    out: _Pass,
) -> list[_RunnerExcess]:
    """Rename the excess of every folder out of the way while no job runs; what could be moved is returned for removal."""
    moved: list[_RunnerExcess] = []
    for one in excess:
        names = [name for name, _ in one.entries]
        if (one.host_root / PRE_COMMIT_INDEX).is_file():
            # pre-commit trusts its index: a row that names a folder that is gone fails the next hook run.
            names = [*dict.fromkeys([*names, PRE_COMMIT_INDEX])]
        try:
            ports.runner_remove.set_aside(
                container, user, one.mount.container_root, names, one.aside
            )
        except OSError as exc:
            out.errors.append(f"{one.host_root}: {describe_error(exc)}")
            continue
        moved.append(one)
    return moved


def _remove_set_aside(
    container: str,
    user: str,
    moved: list[_RunnerExcess],
    bounds: ModelRetentionBounds,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """The slow part. No job reads what was set aside, so it runs whatever the runner does."""
    for one in moved:
        try:
            ports.runner_remove.remove(
                container, user, one.aside, bounds.runner_aside_remove_seconds
            )
        except NotFinishedError:
            # The removal goes on in the container, and the next pass removes what is left of it.
            out.keep(RUNNER_WORK, str(one.host_root), "still_removing")
            continue
        except RemovalDeniedError as exc:
            _leave_denied(exc, out)
            continue
        except OSError as exc:
            out.errors.append(f"{one.host_root}: {describe_error(exc)}")
            continue
        for name, size in one.entries:
            out.done(RUNNER_WORK, size, str(one.host_root / name))
        _propose_excess(container, one, out)


def _wait_for_gaps(
    group: ModelRunnerGroup,
    pending: dict[str, list[_RunnerExcess]],
    bounds: ModelRetentionBounds,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """Look at each busy runner in turn and set its excess aside the moment its job has ended; remove it after the wait.

    A removal takes minutes. Done inside the loop it hid the gaps of the other runners: 3 of 11 were cleaned in 15 minutes.
    """
    moved: dict[str, list[_RunnerExcess]] = {}
    deadline = _monotonic() + bounds.runner_gap_wait_seconds
    while pending and _monotonic() < deadline and not out.spent():
        for container in list(pending):
            if ports.runner_state.between_jobs(
                container, bounds.runner_job_setup_seconds
            ):
                moved[container] = _set_aside_in_the_gap(
                    container,
                    group.container_user,
                    pending.pop(container),
                    ports,
                    out,
                )
        if pending:
            _sleep(bounds.runner_gap_poll_seconds)
    for container in pending:
        out.keep(RUNNER_WORK, container, "runner_busy")
    for container, excess in moved.items():
        _remove_set_aside(container, group.container_user, excess, bounds, ports, out)


def _runner_mount(
    group: ModelRunnerGroup,
    mount: ModelRunnerMount,
    runner_id: str,
    bounds: ModelRetentionBounds,
    *,
    dry_run: bool,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    container = group.container_template.format(id=runner_id)
    host_root = Path(mount.host_root_template.format(id=runner_id))
    if not host_root.is_dir():
        out.absent.append(str(host_root))
        return
    candidates = _disposable_entries(mount, host_root, bounds, out)
    budget = mount.keep_gib * _GIB
    remaining = sum(size for _, size in candidates)
    evicting = True
    for entry, size in candidates:
        if remaining <= budget or not evicting:
            out.keep(RUNNER_WORK, str(entry), "under_budget")
            continue
        container_path = str(PurePosixPath(mount.container_root) / entry.name)
        if not dry_run:
            # The state is read again before each removal: a job may have started since the last read.
            if ports.runner_state.is_idle(container) is not True:
                out.keep(RUNNER_WORK, container, "runner_busy")
                evicting = False
                continue
            try:
                ports.runner_remove.remove(
                    container, group.container_user, container_path
                )
            except RemovalDeniedError as exc:
                _leave_denied(exc, out)
                continue
            except OSError as exc:
                out.errors.append(f"{entry}: {describe_error(exc)}")
                continue
            if os.path.lexists(entry):
                out.errors.append(f"{entry}: still present")
                continue
            out.done(RUNNER_WORK, size)
        out.propose(
            ModelRetentionItem(
                class_name=RUNNER_WORK,
                path=str(entry),
                bytes=size,
                action="evict",
                reason=f"{container}:{container_path}",
            )
        )
        remaining -= size


def _runner_group(
    group: ModelRunnerGroup,
    bounds: ModelRetentionBounds,
    *,
    dry_run: bool,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    out.begin(RUNNER_WORK)
    pending: dict[str, list[_RunnerExcess]] = {}
    # Measuring a runner takes minutes; half of the class budget stays for the wait. A runner that is not reached is measured by a
    # later pass, which reaches it sooner: a runner held to its limit measures fast.
    whole = out.remaining(2 * bounds.runner_gap_wait_seconds)
    for runner_id in group.ids:
        container = group.container_template.format(id=runner_id)
        idle = ports.runner_state.is_idle(container)
        if idle is None:
            out.keep(RUNNER_WORK, container, "runner_state_unknown")
        elif idle is False:
            if not dry_run:
                _clear_leftovers(group, runner_id, bounds, ports, out)
            measure = whole > 0 and out.remaining(whole) > whole / 2
            excess = _measure_excess(group, runner_id, bounds, out) if measure else []
            if not excess or dry_run:
                out.keep(RUNNER_WORK, container, "runner_busy")
                for one in excess:
                    _propose_excess(container, one, out)
            else:
                pending[container] = excess
        else:
            for mount in group.mounts:
                _runner_mount(
                    group,
                    mount,
                    runner_id,
                    bounds,
                    dry_run=dry_run,
                    ports=ports,
                    out=out,
                )
    _wait_for_gaps(group, pending, bounds, ports, out)


def _present_buckets[Rule: (ModelUvCacheCap, ModelUvFreeDiskRule)](
    cache_path: str, rule: Rule, out: _Pass
) -> Rule:
    """``rule`` over the bucket folders that exist; a missing one has no entry and is reported absent.

    Only a folder that does not exist is left out: one that cannot be read stays in the rule, so the scan records its error.
    """
    present: list[str] = []
    for bucket in rule.buckets:
        bucket_dir = str(Path(cache_path) / bucket)
        try:
            os.lstat(bucket_dir)
        except FileNotFoundError:
            out.absent.append(bucket_dir)
            continue
        except OSError:
            pass
        present.append(bucket)
    return rule.model_copy(update={"buckets": tuple(present)})


def _scannable(cache: ModelUvCache, out: _Pass) -> ModelUvCache:
    """``cache`` with its cap rule over the bucket folders that exist at the time of the scan."""
    if cache.cap is None:
        return cache
    cap = _present_buckets(cache.path, cache.cap, out)
    return cache.model_copy(update={"cap": cap})


def _uv_cache_free_disk(
    cache: ModelUvCache,
    rule: ModelUvFreeDiskRule,
    *,
    now: float,
    dry_run: bool,
    buckets: dict[str, ModelUvBucketBound],
    refs: ProcessReferences | None,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """The free-disk and age rule: one disk read, and the cache is walked only when the disk is low (never sized, never pruned)."""
    try:
        free = ports.disk.reading(cache.path).free_bytes
    except OSError as exc:
        out.os_error(UV_CACHE, cache.path, exc)
        return
    if free >= rule.min_free_gib * _GIB:
        out.keep(UV_CACHE, cache.path, "free_disk_ok")
        return
    out.under_bar = out.under_bar or not dry_run
    evict_for_free_disk(
        cache,
        _present_buckets(cache.path, rule, out),
        free_bytes=free,
        now=now,
        dry_run=dry_run,
        buckets=buckets,
        refs=refs,
        ports=ports,
        out=out,
    )


def _store_record_read(path: Path, *, now: float, max_age: float) -> dict[str, Any]:
    """The record an earlier pass left beside the cache; empty when absent, unreadable or too old."""
    try:
        record = json.loads(path.read_text("utf-8"))
        fresh = now - float(record["saved_at"]) <= max_age
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return cast("dict[str, Any]", record) if fresh else {}


def _store_record_write(path: Path, record: dict[str, Any] | None, out: _Pass) -> None:
    """Replace the record in one rename, or remove it when nothing is left."""
    try:
        if record is None:
            path.unlink(missing_ok=True)
            return
        held = path.with_name(path.name + ".tmp")
        held.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        held.replace(path)
    except OSError as exc:
        out.os_error(UV_CACHE, str(path), exc)


def _store_step_failed(
    cache_path: str,
    step: str,
    exc: OSError,
    *,
    record_path: Path,
    previous: dict[str, Any],
    now: float,
    out: _Pass,
) -> None:
    """A size walk or prune cut off by the pass budget is left for the next pass; any other failure stays one.

    A size walk cut off twice in a row never fits the budget, so the second pass fails.
    """
    if not out.spent():
        out.os_error(UV_CACHE, cache_path, exc)
        return
    if step == "size_walk" and previous.get("left") == "size_walk":
        out.os_error(
            UV_CACHE,
            cache_path,
            OSError(
                errno.ETIMEDOUT,
                "no progress in two passes: the size walk does not fit the time budget",
                cache_path,
            ),
        )
        return
    out.keep(UV_CACHE, cache_path, "scan_budget_spent")
    _store_record_write(record_path, {"left": step, "saved_at": now}, out)


def _store_evict(
    cache: ModelUvCache,
    *,
    bytes_needed: int,
    first: Collection[str],
    measured_at: float,
    record_path: Path,
    now: float,
    buckets: dict[str, ModelUvBucketBound],
    refs: ProcessReferences | None,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """Evict ``bytes_needed`` under the cap rule, the buckets named in ``first`` before the others, and record what is left."""
    scannable = _scannable(cache, out)
    cap = scannable.cap
    if cap is None or bytes_needed <= 0:
        _store_record_write(record_path, None, out)
        return
    ordered = cap.model_copy(
        update={"buckets": tuple(sorted(cap.buckets, key=lambda b: b not in first))}
    )
    failed_before = out.uv_failed
    errors_at, details_at, kept_at = (
        len(out.errors),
        len(out.error_details),
        len(out.kept),
    )
    freed = evict_oldest(
        scannable,
        ordered,
        bytes_needed=bytes_needed,
        dry_reason="",
        real_reason=f"uv cache is {bytes_needed} bytes over its cap_gib {cap.cap_gib}",
        now=now,
        dry_run=False,
        buckets=buckets,
        refs=refs,
        ports=ports,
        out=out,
    )
    cut = [
        d.path
        for d in out.error_details[details_at:]
        if d.error_type == "ScanDeadlineError"
    ]
    left = cut + [k.path for k in out.kept[kept_at:] if k.reason == "scan_budget_spent"]
    if freed > 0 and cut:
        # The pass did its part, so a bucket the budget cut off is work left, not an error.
        spent_lines = tuple(f"{path}: ScanDeadlineError" for path in cut)
        out.errors[errors_at:] = [
            line for line in out.errors[errors_at:] if not line.startswith(spent_lines)
        ]
        out.error_details[details_at:] = [
            d
            for d in out.error_details[details_at:]
            if d.error_type != "ScanDeadlineError"
        ]
        out.uv_failed = failed_before or any(
            d.class_name == UV_CACHE for d in out.error_details[details_at:]
        )
        for path in cut:
            out.keep(UV_CACHE, path, "scan_budget_spent")
    record = None
    if left and freed < bytes_needed:
        record = {
            "left": "evict",
            "bytes_left": bytes_needed - freed,
            "buckets_left": [str(Path(path).relative_to(cache.path)) for path in left],
            "freed_bytes": out.freed.get(UV_CACHE, 0),
            "removed": out.removed.get(UV_CACHE, 0),
            "saved_at": measured_at,
        }
    _store_record_write(record_path, record, out)


def _uv_cache(
    cache: ModelUvCache,
    *,
    now: float,
    dry_run: bool,
    buckets: dict[str, ModelUvBucketBound],
    refs: ProcessReferences | None,
    ports: HostRetentionPorts,
    out: _Pass,
    progress_suffix: str,
    resume_max_age_seconds: float,
) -> None:
    out.begin(UV_CACHE)
    if not Path(cache.path).is_dir():
        out.absent.append(cache.path)
        return
    if cache.free_disk is not None:
        _uv_cache_free_disk(
            cache,
            cache.free_disk,
            now=now,
            dry_run=dry_run,
            buckets=buckets,
            refs=refs,
            ports=ports,
            out=out,
        )
        return
    min_gib = cache.min_gib
    if min_gib is None:  # the model admits exactly one of min_gib and free_disk
        out.errors.append(f"{cache.path}: no uv cache rule declared")
        return
    # Beside the cache, never inside it: ``uv cache prune`` removes files it does not know.
    record_path = Path(cache.path + progress_suffix)
    previous = (
        {}
        if dry_run
        else _store_record_read(record_path, now=now, max_age=resume_max_age_seconds)
    )
    evict = partial(
        _store_evict,
        cache,
        record_path=record_path,
        now=now,
        buckets=buckets,
        refs=refs,
        ports=ports,
        out=out,
    )
    failed = partial(
        _store_step_failed,
        cache.path,
        record_path=record_path,
        previous=previous,
        now=now,
        out=out,
    )
    if previous.get("left") == "evict" and cache.cap is not None:
        # The last pass measured the store and ran out of time while evicting: go on from there, without measuring again.
        evict(
            bytes_needed=int(previous.get("bytes_left", 0)),
            first=previous.get("buckets_left", []),
            measured_at=float(previous["saved_at"]),
        )
        return
    try:
        size = ports.uv_cache.size_bytes(
            cache.uv_binary, cache.path, out.remaining(cache.timeout_seconds)
        )
    except OSError as exc:
        failed("size_walk", exc)
        return
    if size < min_gib * _GIB:
        # Below min_gib the cache is also under cap_gib (the model validates cap_gib >= min_gib),
        # so the cap pass has nothing to do here either.
        out.keep(UV_CACHE, cache.path, "below_min")
        if not dry_run:
            _store_record_write(record_path, None, out)
        return
    out.propose(
        ModelRetentionItem(
            class_name=UV_CACHE,
            path=cache.path,
            bytes=size,
            action="uv_prune",
            reason="uv cache prune; the bytes it frees are measured by the real run",
        )
    )
    if dry_run:
        # The prune never ran, so the cap pass measures with the size read before it.
        evict_over_cap(
            _scannable(cache, out),
            size_after=size,
            now=now,
            dry_run=True,
            buckets=buckets,
            refs=refs,
            ports=ports,
            out=out,
        )
        return
    after = size
    try:
        ports.uv_cache.prune(
            cache.uv_binary,
            cache.path,
            cache.ci_prune,
            out.remaining(cache.timeout_seconds),
        )
        after = ports.uv_cache.size_bytes(
            cache.uv_binary, cache.path, out.remaining(cache.timeout_seconds)
        )
    except UvCacheInUseError:
        # Another uv process holds the cache lock (OMN-26097): the prune did not run, which is not a failed pass. The cap
        # pass below still evicts whole entries no process references, measured from the size read before the prune.
        out.keep(UV_CACHE, cache.path, "store_locked")
    except OSError as exc:
        if out.spent():
            failed("prune", exc)
            return
        # The cap has its own guards and does not depend on the prune: it measures from the size read before the prune.
        out.os_error(UV_CACHE, cache.path, exc)
    else:
        out.done(UV_CACHE, max(0, size - after))
    over = 0 if cache.cap is None else after - int(cache.cap.cap_gib * _GIB)
    evict(bytes_needed=over, first=(), measured_at=now)


def _folder_checks(
    refs: ProcessReferences, unit_refs: ProcessReferences, uid: int
) -> FolderChecks:
    """The reads and the removal of a superseded folder: the same ones the age classes use."""
    return FolderChecks(
        held=lambda folder: folder.name in _held_names(folder.parent, refs),
        named_by_unit=lambda folder: (
            folder.name in _held_names(folder.parent, unit_refs)
        ),
        special=lambda folder: (
            _scan(folder, folder.parent.lstat().st_dev, float("inf")).special
        ),
        size=tree_bytes,
        remove=partial(_remove, uid=uid),
    )


def _disk_readings(
    paths: Iterable[str], ports: HostRetentionPorts
) -> tuple[ModelDiskReading, ...]:
    """One reading per filesystem among the existing declared paths."""
    seen: dict[int, ModelDiskReading] = {}
    for path in sorted(paths):
        try:
            device = os.stat(path).st_dev
            if device not in seen:
                seen[device] = ports.disk.reading(path)
        except OSError:
            continue
    return tuple(seen.values())


class HandlerHostRetention:
    """``handle(request) -> result``: read the overlay row of the host and run one pass."""

    def __init__(
        self,
        container: ModelONEXContainer | SimpleNamespace = HOST_RETENTION_SERVICES,
        *,
        now: Callable[[], float] = time.time,
        references: Callable[[], ProcessReferences | None] = read_references_portable,
        ports: HostRetentionPorts | None = None,
        uid: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        cold_store_io: ColdStoreIO | None = None,
    ) -> None:
        self._container = container
        self.cold_store_io = cold_store_io
        self.clock = clock
        self.on_removed: Callable[[str, str, int], None] | None = None
        self.now = now
        self.references = references
        self.ports = ports
        self.uid = uid if uid is not None else os.getuid()

    @property
    def _settings(self) -> ProtocolHostRetentionSettings:
        settings: ProtocolHostRetentionSettings = self._container.get_service(
            SETTINGS_PROTOCOL
        )
        return settings

    def _declared_paths(self, row: ModelHostRetention) -> list[str]:
        request = ModelHostRetentionSettingsRequest(declared_paths_of=row)
        return list(self._settings.handle(request).declared_paths)

    def _held_now(self, root: Path) -> set[str] | None:
        """The names under ``root`` a live process names at this moment, or None when the table is unreadable."""
        refs = self.references()
        return None if refs is None else _held_names(root, refs)

    def _refused(
        self, request: ModelHostRetentionRequest, *texts: str
    ) -> ModelHostRetentionResult:
        return ModelHostRetentionResult(
            host=request.host_name,
            dry_run=request.dry_run,
            status="refused",
            refusals=tuple(texts),
        )

    def handle(self, request: ModelHostRetentionRequest) -> ModelHostRetentionResult:
        try:
            bounds = load_bounds()
            read = self._settings.handle(
                ModelHostRetentionSettingsRequest(overlay_file=request.overlay_file)
            )
            row = host_row(
                cast(ModelHostRetentionOverlay, read.overlay), request.host_name
            )
            refusals = validate_declarations(
                row,
                bounds,
                classes=request.classes,
                lane_run_roots_only=request.lane_run_roots_only,
                age_class_names=request.age_class_names,
            )
        except (RefusalError, ValidationError, NodeOverlayError) as exc:
            return self._refused(request, str(exc)[:300])
        if refusals:
            return self._refused(request, *refusals)
        ports = self.ports or HostRetentionPorts.default(row.docker_timeout_seconds)
        wanted = set(request.classes)

        def runs(kind: str) -> bool:
            return not wanted or kind in wanted

        out = _Pass(on_removed=self.on_removed, clock=self.clock)
        total_deadline: float | None = None
        if request.class_budget_seconds > 0:
            total_deadline = self.clock() + request.class_budget_seconds
            out.deadline = total_deadline
        before = _disk_readings(self._declared_paths(row), ports)
        now = self.now()
        unreadable = 0
        age_classes = [
            age
            for age in row.age_classes
            if runs(age.kind)
            and not _outside_lane_run_roots(row, age, request.lane_run_roots_only)
            and not _not_named(age, request.age_class_names)
        ]
        # The uv cache cap pass guards its evictions with the same process references the age
        # classes read, so it is read once for both (and not at all when neither needs it).
        wants_uv_cap = runs("uv_cache") and any(
            cache.cap is not None or cache.free_disk is not None
            for cache in row.uv_caches
        )
        wants_superseded = runs("superseded_cache") and bool(row.superseded_caches)
        refs = (
            self.references()
            if (age_classes or wants_uv_cap or wants_superseded)
            else None
        )
        if age_classes:
            live = ports.lane_liveness.live_lanes(row.lane_run_roots, row.receipt_roots)
            mounts = (
                ports.container_mounts.mount_sources()
                if row.docker_mount_guard
                else set()
            )
            # A guard that cannot be read refuses the age classes: nothing is removed on a guess.
            units = ports.unit_files.unit_texts(row.unit_roots)
            for text, unread in (
                ("process table unreadable", refs is None),
                ("unit files unreadable", units is None),
                ("lane run roots and receipts unreadable", live is None),
                ("container mounts unreadable", mounts is None),
            ):
                if unread:
                    out.errors.append(text)
            if (
                refs is not None
                and live is not None
                and mounts is not None
                and units is not None
            ):
                unreadable = len(refs.unreadable)
                closures: dict[
                    ModelLedgerLoader, dict[str, LaneLedgerState] | None
                ] = {}
                for position, age in enumerate(age_classes):
                    if total_deadline is not None:
                        # Each age class gets an equal share of what is left of the kind's budget (OMN-26097):
                        # a slow first class cannot starve the classes after it, and an unused share carries on.
                        now_s = self.clock()
                        left = max(0.0, total_deadline - now_s)
                        out.deadline = now_s + left / (len(age_classes) - position)
                    terminal = age.terminal or age.trim
                    states: dict[str, LaneLedgerState] | None = None
                    if terminal is not None:
                        # One loader run per distinct loader; a class whose lane states are None
                        # removes and lists nothing of its class, it records the error instead.
                        loader = terminal.loader
                        if loader not in closures:
                            closures[loader] = ports.lane_closure.lane_states(loader)
                        states = closures[loader]
                        if states is None:
                            out.begin(age.name)
                            out.errors.append(f"{age.name}: ledger unreadable")
                            continue
                    with _held_folder(Path(age.root), request.dry_run) as held:
                        if not held:
                            out.begin(age.name)
                            out.keep(age.name, age.root, "class_held_elsewhere")
                            continue
                        if age.trim is not None:
                            trim_root = Path(age.root)
                            trim_runs(
                                age,
                                age.trim,
                                now=now,
                                uid=self.uid,
                                dry_run=request.dry_run,
                                held=_held_names(Path(age.root), refs)
                                | _held_names(
                                    Path(age.root), ProcessReferences(blobs=units)
                                ),
                                held_now=partial(self._held_now, trim_root),
                                live=live,
                                mounts=mounts,
                                states=states or {},
                                out=out,
                                git_seconds=bounds.trim_git_timeout_seconds,
                                size_of=partial(_size_within_budget, out=out),
                                remove=_remove_entry,
                            )
                            continue
                        _age_class(
                            age,
                            bounds,
                            now=now,
                            uid=self.uid,
                            dry_run=request.dry_run,
                            refs=refs,
                            live=live,
                            mounts=mounts,
                            unit_refs=ProcessReferences(blobs=units),
                            store=ports.pre_commit_store,
                            states=states,
                            receipts=ports.lane_receipts,
                            archive=ports.archive,
                            host=request.host_name,
                            out=out,
                        )
        out.deadline = total_deadline
        if runs("runner_work"):
            for group in row.runner_groups:
                _runner_group(
                    group,
                    bounds,
                    dry_run=request.dry_run,
                    ports=ports,
                    out=out,
                )
        if runs("uv_cache"):
            # The store pass always has a budget under the unit limit, also when the caller names none (OMN-28167).
            deadline = self.clock() + bounds.uv_cache_pass_budget_seconds
            out.deadline = (
                deadline if total_deadline is None else min(deadline, total_deadline)
            )
            try:
                for cache in row.uv_caches:
                    _uv_cache(
                        cache,
                        now=now,
                        dry_run=request.dry_run,
                        buckets=bounds.uv_evictable_buckets,
                        refs=refs,
                        ports=ports,
                        out=out,
                        progress_suffix=bounds.uv_cache_progress_suffix,
                        resume_max_age_seconds=bounds.uv_cache_resume_max_age_seconds,
                    )
            finally:
                out.deadline = total_deadline
        if wants_superseded:
            units_text = ports.unit_files.unit_texts(row.unit_roots)
            run_superseded(
                row,
                uid=self.uid,
                dry_run=request.dry_run,
                checks=None
                if refs is None or units_text is None
                else _folder_checks(
                    refs, ProcessReferences(blobs=units_text), self.uid
                ),
                unread=tuple(
                    text
                    for text, missing in (
                        ("process table unreadable", refs is None),
                        ("unit files unreadable", units_text is None),
                    )
                    if missing
                ),
                port=ports.superseded,
                out=out,
            )
        if (
            runs("cold_store")
            and row.cold_store is not None
            and bounds.cold_store is not None
        ):
            run_cold_store(
                row.cold_store,
                bounds.cold_store,
                host=request.host_name,
                now=now,
                uid=self.uid,
                dry_run=request.dry_run,
                out=out,
                io=self.cold_store_io,
            )
        totals = tuple(
            ModelClassTotals(
                class_name=name,
                would_remove_count=sum(i.class_name == name for i in out.items),
                would_remove_bytes=0
                if name == UV_CACHE
                else sum(i.bytes for i in out.items if i.class_name == name),
                removed_count=out.removed.get(name, 0),
                freed_bytes=out.freed.get(name, 0),
                kept_count=sum(k.class_name == name for k in out.kept),
                kept_by_reason=out.kept_by_reason(name),
                unknown_count=sum(
                    k.class_name == name
                    and k.reason in ("finished_unknown", "not_archivable")
                    for k in out.kept
                ),
                archived_count=out.archived.get(name, 0),
            )
            for name in out.ran
        )
        # A tick with an uv cache OSError, or a real run that found a free-disk cache under its placement bar and freed 0 bytes there,
        # failed: it is never read as ok (h105, 2026-11-30: exit 3, 0 bytes freed, class status ok, nothing alarmed).
        failed = out.uv_failed or (out.under_bar and out.freed.get(UV_CACHE, 0) == 0)
        # OMN-25931: a real run that kept over-age entries because it had no archive root is not ok either.
        unarchived = any(k.reason == "archive_unavailable" for k in out.kept)
        stalled = () if request.dry_run or out.items else out.stalled_classes()
        if stalled and not failed:
            # A class whose budget ended with nothing removed and entries kept is a typed refusal that names the
            # reason counts (OMN-27984), not a bare non-zero exit.
            return ModelHostRetentionResult(
                host=request.host_name,
                dry_run=request.dry_run,
                status="refused",
                refusals=tuple(out.stalled_text(name) for name in stalled),
                kept=tuple(out.kept),
                totals=totals,
                disk_before=before,
                disk_after=_disk_readings(self._declared_paths(row), ports),
                errors=tuple(out.errors),
                absent=tuple(dict.fromkeys(out.absent)),
                error_details=tuple(out.error_details),
                unreadable_process_count=unreadable,
            )
        return ModelHostRetentionResult(
            host=request.host_name,
            dry_run=request.dry_run,
            status="failed" if failed or unarchived else "ok",
            items=tuple(sorted(out.items, key=lambda i: (i.class_name, i.path))),
            kept=tuple(out.kept),
            totals=totals,
            total_bytes=sum(i.bytes for i in out.items if i.class_name != UV_CACHE),
            disk_before=before,
            disk_after=()
            if request.dry_run
            else _disk_readings(self._declared_paths(row), ports),
            errors=tuple(out.errors),
            absent=tuple(dict.fromkeys(out.absent)),
            error_details=tuple(out.error_details),
            unreadable_process_count=unreadable,
        )
