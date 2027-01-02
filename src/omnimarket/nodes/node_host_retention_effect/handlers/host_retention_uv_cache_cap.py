# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The eviction passes for a uv cache: whole entries oldest-first, until the size cap or the free-disk target is met."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    _held_by_mount,
    _Pass,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    HostRetentionPorts,
    ScanDeadlineError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelRetentionItem,
    ModelUvBucketBound,
    ModelUvCache,
    ModelUvCacheCap,
    ModelUvFreeDiskRule,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
    _held_names,
)

# The declared class name of the uv cache (the handler owns it as UV_CACHE; importing it here would be circular).
CLASS_NAME = "uv_cache"


@dataclass(frozen=True)
class UvEvictionGuards:
    """Guards for uv cache eviction: process refs, unit refs, container mounts, live lanes, and unreadable sources."""

    refs: ProcessReferences
    unit_refs: ProcessReferences
    mounts: set[str]
    live: set[str]
    unread: tuple[str, ...]


_GIB = 2**30
_DAY = 86400.0
_MIN_BUDGET_S = 1.0  # a bucket is never given less than a second, so a spent class budget still records its error


def _is_held(
    bucket_dir: str,
    name: str,
    refs: ProcessReferences,
    seen: dict[str, set[str]],
) -> bool:
    """A live process names the entry: its working directory or a command, environment or open file holds it."""
    *parents, leaf = name.split("/")
    root = str(Path(bucket_dir, *parents))
    if root not in seen:
        seen[root] = _held_names(Path(root), refs)
    return leaf in seen[root]


def evict_oldest(
    cache: ModelUvCache,
    rule: ModelUvCacheCap | ModelUvFreeDiskRule,
    *,
    bytes_needed: int,
    dry_reason: str,
    real_reason: str,
    now: float,
    dry_run: bool,
    buckets: dict[str, ModelUvBucketBound],
    guards: UvEvictionGuards,
    ports: HostRetentionPorts,
    out: _Pass,
    taken: set[str] | None = None,
) -> int:
    """Evict whole entries of the rule's buckets oldest-first until ``bytes_needed`` of entry bytes are gone; return the bytes freed.

    ``buckets`` is the contract's evictable folders. An entry is kept (never removed) when, in a folder whose contract row says
    keep_linked, it is linked into a virtual environment, changed within keep_days, named by a live process, referenced by an
    installed unit, mounted by a container, or named by a live lane, or is a symlink or not a folder. A dry run lists the entries
    it would evict and removes nothing. When any guard is unreadable (``guards.unread`` is non-empty) the pass is skipped and an
    error is recorded. Each entry is removed as the walk reads it
    (never after sizing the whole bucket), so a walk cut short by one unreadable tree or its time budget keeps what it freed; the error is
    recorded with its errno and path and the other buckets still run, each on an equal share of the class budget. An entry whose
    removal fails is recorded with its errno and path and the next entry is tried.
    """
    if bytes_needed <= 0:
        return 0
    if guards.unread:
        out.errors.append(f"{', '.join(guards.unread)}; the uv cache pass is skipped")
        return 0
    taken = taken if taken is not None else set()
    cutoff = now - rule.keep_days * _DAY
    seen: dict[str, set[str]] = {}
    unit_seen: dict[str, set[str]] = {}
    freed = 0
    class_deadline = time.monotonic() + out.remaining(cache.timeout_seconds)
    remaining_buckets = len(rule.buckets)
    for bucket in rule.buckets:
        if freed >= bytes_needed:
            return freed
        bucket_dir = str(Path(cache.path) / bucket)
        keep_linked = buckets[bucket].keep_linked
        marker_suffix = buckets[bucket].marker_suffix
        # Each bucket gets an equal share of what is left of the class budget; one that ends early leaves its time to the next.
        budget = max(
            (class_deadline - time.monotonic()) / remaining_buckets, _MIN_BUDGET_S
        )
        remaining_buckets -= 1
        try:
            # The walk hands over one entry at a time, the oldest first, and each is removed before the next is read.
            for entry in ports.uv_archive.walk(
                bucket_dir, buckets[bucket].depth, budget, marker_suffix
            ):
                if freed >= bytes_needed:
                    return freed
                path = f"{bucket_dir}/{entry.name}"
                if path in taken:  # a pass before this one already took it
                    continue
                reason: str | None = None
                if entry.special:
                    reason = "special_file"
                elif keep_linked and entry.linked:
                    reason = "linked_by_venv"
                elif entry.newest_mtime >= cutoff:
                    reason = "too_new"
                elif _is_held(bucket_dir, entry.name, guards.refs, seen):
                    reason = "held_by_process"
                elif _is_held(bucket_dir, entry.name, guards.unit_refs, unit_seen):
                    reason = "referenced_by_unit"
                elif _held_by_mount(Path(path), guards.mounts):
                    reason = "mounted_by_container"
                elif any(lane in entry.name for lane in guards.live):
                    reason = "live_lane"
                if reason is not None:
                    out.keep(CLASS_NAME, path, reason)
                    continue
                out.propose(
                    ModelRetentionItem(
                        class_name=CLASS_NAME,
                        path=path,
                        bytes=entry.bytes,
                        action="evict",
                        reason=dry_reason if dry_run else real_reason,
                    )
                )
                if not dry_run:
                    try:
                        ports.uv_archive.remove(bucket_dir, entry.name, marker_suffix)
                    except OSError as exc:
                        out.os_error(CLASS_NAME, path, exc)
                        continue
                    out.done(CLASS_NAME, entry.bytes, path)
                taken.add(path)
                freed += entry.bytes
        except ScanDeadlineError as exc:
            # A spent budget on a pass that is removing entries is left for the next pass (OMN-28189); one that removed
            # nothing made no headway and stays an error.
            if taken:
                out.keep(CLASS_NAME, bucket_dir, "scan_budget_spent")
            else:
                out.os_error(CLASS_NAME, bucket_dir, exc)
        except OSError as exc:
            # An unreadable tree or this bucket's spent budget: record errno and path, keep what was freed, go on to the next bucket.
            out.os_error(CLASS_NAME, bucket_dir, exc)
    return freed


def evict_over_cap(
    cache: ModelUvCache,
    *,
    size_after: int,
    now: float,
    dry_run: bool,
    buckets: dict[str, ModelUvBucketBound],
    guards: UvEvictionGuards,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """Evict oldest entries until the measured total is at or under cap_gib (the size-measuring rule).

    A dry run lists the entries it would evict; there the running total is the size read before the prune, because the
    prune frees an unknown amount.
    """
    cap = cache.cap
    if cap is None:
        return
    excess = size_after - int(cap.cap_gib * _GIB)
    if excess <= 0:
        return
    evict_oldest(
        cache,
        cap,
        bytes_needed=excess,
        dry_reason=(
            "dry run: the running total is the size read before the prune; "
            "the prune frees an unknown amount"
        ),
        real_reason=f"uv cache at {size_after} bytes is over its cap_gib {cap.cap_gib}",
        now=now,
        dry_run=dry_run,
        buckets=buckets,
        guards=guards,
        ports=ports,
        out=out,
    )


def evict_for_free_disk(
    cache: ModelUvCache,
    rule: ModelUvFreeDiskRule,
    *,
    free_bytes: int,
    now: float,
    dry_run: bool,
    buckets: dict[str, ModelUvBucketBound],
    guards: UvEvictionGuards,
    ports: HostRetentionPorts,
    out: _Pass,
) -> None:
    """Free the disk the cache sits on to ``target_free_gib`` by evicting entries untouched for keep_days, oldest first."""
    wanted = int(rule.target_free_gib * _GIB) - free_bytes
    taken: set[str] = set()
    freed = evict_oldest(
        cache,
        rule,
        bytes_needed=wanted,
        dry_reason=(
            f"dry run: free disk {free_bytes} bytes is under min_free_gib {rule.min_free_gib}"
        ),
        real_reason=(
            f"free disk {free_bytes} bytes is under min_free_gib {rule.min_free_gib}"
        ),
        now=now,
        dry_run=dry_run,
        buckets=buckets,
        guards=guards,
        ports=ports,
        out=out,
        taken=taken,
    )
    if rule.urgent_keep_days is None or freed >= wanted:
        return
    # The keep_days pass left the disk under the target: take the entries older than urgent_keep_days, with the same keep guards.
    evict_oldest(
        cache,
        rule.model_copy(update={"keep_days": rule.urgent_keep_days}),
        bytes_needed=wanted - freed,
        dry_reason=(
            f"dry run: free disk {free_bytes} bytes is under min_free_gib {rule.min_free_gib}; "
            f"urgent_keep_days {rule.urgent_keep_days}"
        ),
        real_reason=(
            f"free disk {free_bytes} bytes is under min_free_gib {rule.min_free_gib} "
            f"after the keep_days pass; urgent_keep_days {rule.urgent_keep_days}"
        ),
        now=now,
        dry_run=dry_run,
        buckets=buckets,
        guards=guards,
        ports=ports,
        out=out,
        taken=taken,
    )
