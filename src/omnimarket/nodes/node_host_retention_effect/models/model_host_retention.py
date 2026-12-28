# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared policy of the host retention node, and the report of one pass.

Every host, path and number the node acts on is a field of the overlay model below. The contract
declares only the bounds an overlay may not exceed (which leaf names a root may have, which
container prefixes are allowed) and the schedule.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


# A path an overlay writes as ``~/...`` or ``$OMNI_HOME/...`` is expanded where the pass runs, so no overlay names a home path;
# a variable that is not set stays as written, the path is then not absolute, and the pass refuses it.
HostPath = Annotated[
    str,
    BeforeValidator(
        lambda v: os.path.expandvars(os.path.expanduser(v)) if isinstance(v, str) else v
    ),
    StringConstraints(strip_whitespace=True, min_length=1),
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelLedgerLoader(_Frozen):
    """The command that reads the rows of the rolling work ledger for the terminal guard.

    ``argv`` starts the one ledger rows loader the contract names, its module given with ``-m`` as the
    last two elements (a ``~`` or ``$OMNI_HOME`` expands where it runs); the pass appends ``--reader``
    and ``--window-hours``. The loader reads the bus-fed projection and prints the rows of the window,
    so the node opens no ledger file itself. ``timeout_seconds`` is the most one call may take.
    """

    argv: Annotated[tuple[HostPath, ...], Field(min_length=1)]
    reader: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    window_hours: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0)


class ModelReceiptEvidence(_Frozen):
    """Where the lane's own receipt files live, and when they say the lane died.

    ``glob`` is a glob relative to ``root`` and may hold the placeholders ``{lane}`` and ``{run}``. A
    receipt whose JSON ``final`` is true says the run finished; a receipt that is not final and
    untouched for ``dead_after_days`` says the lane died.
    """

    root: HostPath
    glob: NonEmptyStr
    dead_after_days: float | None = Field(default=None, gt=0)


class ModelTerminalGuard(_Frozen):
    """Hold a lane_results entry until its lane is TERMINAL on the rolling work ledger.

    ``loader`` reads the ledger rows of the last ``window_hours``. ``terminal_keep_days`` is how many days
    old the lane's newest TERMINAL must be for the entry to go; a lane whose TERMINAL falls outside the
    loader's window is kept. ``lane_pattern`` is a full-match regular expression of an entry name with a
    named group ``lane``; an entry the pattern does not match names no lane and is kept. ``receipt`` is
    required: a lane the ledger window does not hold is judged by its receipts.
    """

    loader: ModelLedgerLoader
    terminal_keep_days: float = Field(gt=0)
    # A longer window for an entry whose name ends in a listed suffix (a run folder's context folder holds its logs).
    terminal_keep_days_by_suffix: dict[NonEmptyStr, float] = Field(default_factory=dict)
    # True: an entry whose lane is finished by the ledger or its receipts goes without the age class's keep_days check, so a run folder
    # may go within hours of its TERMINAL. Not with archive (the archive name carries the entry's newest change time).
    finished_ignores_age: bool = False
    lane_pattern: NonEmptyStr
    receipt: ModelReceiptEvidence

    @model_validator(mode="after")
    def lane_pattern_names_lane(self) -> Self:
        try:
            pattern = re.compile(self.lane_pattern)
        except re.error as exc:
            raise ValueError(
                f"lane_pattern {self.lane_pattern!r} is not a valid regex: {exc}"
            ) from exc
        if "lane" not in pattern.groupindex:
            raise ValueError(
                f"lane_pattern {self.lane_pattern!r} must have a group named 'lane'"
            )
        if "{run}" in self.receipt.glob and "run" not in pattern.groupindex:
            raise ValueError(
                f"lane_pattern {self.lane_pattern!r} must have a group named 'run' "
                f"when the receipt glob {self.receipt.glob!r} holds {{run}}"
            )
        return self


class ModelTrimRule(_Frozen):
    """What a finished lane run loses, its folders staying (OMN-26044, RULING 2026-12-16T17:13:06Z point 5).

    A run is ``<run>`` (its git copy) and ``<run><context_suffix>`` (its output, exit code and prompt). The context folder is
    finished when it holds ``prompt_file`` and one of ``finished_markers``. Only ``context_drop_names`` leave the context folder;
    the git copy loses everything but ``copy_keep_names``. ``loader`` reads the ledger rows, so a lane with a CLAIM newer than
    its TERMINAL is kept. At most ``max_runs_per_pass`` runs are trimmed by one pass.
    """

    consent: NonEmptyStr
    context_suffix: NonEmptyStr
    prompt_file: NonEmptyStr
    finished_markers: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    context_drop_names: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    copy_keep_names: tuple[NonEmptyStr, ...] = ()
    max_runs_per_pass: int = Field(ge=1)
    lane_pattern: NonEmptyStr
    loader: ModelLedgerLoader

    @model_validator(mode="after")
    def lane_pattern_names_lane(self) -> Self:
        try:
            pattern = re.compile(self.lane_pattern)
        except re.error as exc:
            raise ValueError(
                f"lane_pattern {self.lane_pattern!r} is not a valid regex: {exc}"
            ) from exc
        if "lane" not in pattern.groupindex:
            raise ValueError(
                f"lane_pattern {self.lane_pattern!r} must have a group named 'lane'"
            )
        return self


class ModelAgeClass(_Frozen):
    """One directory whose direct entries age out after ``keep_days``.

    ``protected_name_patterns`` are full-match regular expressions of entry names that are never
    removed. ``archive`` holds only for ``lane_results``: an entry that ages out is archived before
    it goes.
    """

    name: NonEmptyStr
    kind: Literal["lane_scratch", "lane_results", "pre_commit_store"]
    root: HostPath
    keep_days: float = Field(gt=0)
    protected_name_patterns: tuple[NonEmptyStr, ...] = ()
    index_db: HostPath | None = None
    terminal: ModelTerminalGuard | None = None
    archive: bool = False
    plain_delete_consent: NonEmptyStr | None = (
        None  # the operator consent row that names this root's run folders removable
    )
    # Files of a run folder (globs relative to it) copied under the archive root before a plain delete removes it, each read back
    # by checksum, at most evidence_max_bytes in all; a secret-named file and a symlink are never copied (OMN-27964).
    evidence_globs: tuple[NonEmptyStr, ...] = ()
    evidence_max_bytes: int = Field(default=5_000_000, gt=0)
    # Trim finished lane runs in place instead of removing the entry (OMN-26044).
    trim: ModelTrimRule | None = None

    @model_validator(mode="after")
    def trim_stands_alone(self) -> Self:
        if self.trim is None:
            return self
        if self.kind != "lane_results":
            raise ValueError("trim is only for lane_results")
        if self.archive or self.plain_delete_consent or self.terminal is not None:
            raise ValueError(
                "trim is exclusive with archive, plain_delete_consent and terminal: it never removes an entry"
            )
        return self

    @model_validator(mode="after")
    def patterns_compile(self) -> Self:
        for pattern in self.protected_name_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(
                    f"protected_name_patterns entry {pattern!r} is not a valid regex: {exc}"
                ) from exc
        return self

    @model_validator(mode="after")
    def index_db_rule(self) -> Self:
        if self.kind == "pre_commit_store":
            if self.index_db is None:
                raise ValueError("pre_commit_store requires index_db")
        elif self.index_db is not None:
            raise ValueError("index_db is only for pre_commit_store")
        return self

    @model_validator(mode="after")
    def terminal_rule(self) -> Self:
        if self.terminal is not None and self.kind != "lane_results":
            raise ValueError("terminal is only for lane_results")
        if self.archive and self.kind != "lane_results":
            raise ValueError("archive is only for lane_results")
        if (
            self.archive
            and self.terminal is not None
            and self.terminal.finished_ignores_age
        ):
            raise ValueError("finished_ignores_age is not for an archive class")
        if self.evidence_globs and self.plain_delete_consent is None:
            raise ValueError(
                "evidence_globs need plain_delete_consent: an archive class already holds the whole entry"
            )
        for glob in self.evidence_globs:
            if glob.startswith("/") or ".." in glob.split("/"):
                raise ValueError(
                    f"evidence_globs entry {glob!r} must be relative to the run folder and hold no '..'"
                )
        if self.plain_delete_consent is not None:
            if self.kind != "lane_results":
                raise ValueError("plain_delete_consent is only for lane_results")
            if self.archive:
                raise ValueError(
                    "plain_delete_consent and archive are exclusive: a class either archives or deletes plain"
                )
            if self.keep_days < 1:
                raise ValueError(
                    "plain_delete_consent needs keep_days of at least 1 (a run folder under 24 h old is kept)"
                )
        if (
            self.terminal is not None
            and self.terminal.receipt.dead_after_days is not None
            and self.terminal.receipt.dead_after_days <= self.keep_days
        ):
            raise ValueError(
                f"receipt dead_after_days {self.terminal.receipt.dead_after_days} must "
                f"be greater than keep_days {self.keep_days}"
            )
        return self


class ModelRunnerMount(_Frozen):
    """One runner mount: a host directory paired with a container path.

    ``disposable_patterns`` are fnmatch patterns on direct child names that may be evicted;
    ``keep_gib`` is the budget the mount holds at most.
    """

    host_root_template: HostPath
    container_root: (
        NonEmptyStr  # relative to the container user's home, e.g. `.cache/pip`
    )
    disposable_patterns: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    protected_names: tuple[NonEmptyStr, ...] = ()
    keep_gib: float = Field(ge=0)

    @model_validator(mode="after")
    def template_has_id(self) -> Self:
        if "{id}" not in self.host_root_template:
            raise ValueError("host_root_template must contain the literal {id}")
        return self


class ModelRunnerGroup(_Frozen):
    """A set of runner ids sharing one container template and mounts."""

    ids: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    container_template: NonEmptyStr
    container_user: NonEmptyStr  # the user the runner runs as: the removal runs as it, never as root
    mounts: Annotated[tuple[ModelRunnerMount, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def template_has_id(self) -> Self:
        if "{id}" not in self.container_template:
            raise ValueError("container_template must contain the literal {id}")
        return self


class _UvEvictionBuckets(_Frozen):
    """The folders of a uv cache a pass may evict whole entries from, and how old an entry must be.

    ``buckets`` are paths relative to the cache whose depth the contract declares. An entry changed inside
    ``keep_days`` is never evicted.
    """

    buckets: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    keep_days: float = Field(gt=0)

    @model_validator(mode="after")
    def buckets_are_relative_paths(self) -> Self:
        for bucket in self.buckets:
            parts = bucket.split("/")
            if any(part in ("", ".", "..") for part in parts):
                raise ValueError(
                    f"bucket {bucket!r} must be a relative path of plain folder names"
                )
        if len(set(self.buckets)) != len(self.buckets):
            raise ValueError("a bucket is declared more than once")
        return self


class ModelUvCacheCap(_UvEvictionBuckets):
    """The size cap of a uv cache.

    When the cache still holds more than ``cap_gib`` after the prune, the whole entries of each bucket
    (a path relative to the cache, whose depth the contract declares) are evicted oldest first until the
    cache is at or under the cap. An entry changed inside ``keep_days`` is never evicted.
    """

    cap_gib: float = Field(gt=0)


class ModelUvFreeDiskRule(_UvEvictionBuckets):
    """The free-disk and age rule of a uv cache: no size is ever measured.

    The pass reads the free space of the filesystem the cache sits on (one cheap call). At or above
    ``min_free_gib`` it does nothing. Below it, whole entries of each bucket are evicted oldest first,
    only those untouched for ``keep_days``, until the entries' own bytes bring the free space to ``target_free_gib``.
    The walk of the buckets happens only below ``min_free_gib``, never on a healthy host.
    """

    min_free_gib: float = Field(gt=0)
    target_free_gib: float = Field(gt=0)
    #: When the ``keep_days`` pass leaves the disk under ``target_free_gib`` (every entry is younger than ``keep_days``, as lane git
    #: checkouts are), a second pass takes entries untouched for this many days, oldest first, with the same keep guards.
    urgent_keep_days: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def urgent_inside_keep_days(self) -> Self:
        if (
            self.urgent_keep_days is not None
            and self.urgent_keep_days >= self.keep_days
        ):
            raise ValueError(
                f"urgent_keep_days {self.urgent_keep_days} must be below keep_days {self.keep_days}"
            )
        return self

    @model_validator(mode="after")
    def target_not_below_min(self) -> Self:
        if self.target_free_gib < self.min_free_gib:
            raise ValueError(
                f"target_free_gib {self.target_free_gib} must be at least "
                f"min_free_gib {self.min_free_gib}"
            )
        return self


class ModelUvArchiveEntry(_Frozen):
    """One whole entry of a uv cache bucket: ``name`` is its path relative to the bucket."""

    name: str
    bytes: int = Field(ge=0)
    newest_mtime: float
    linked: bool
    special: bool = False


class ModelUvCache(_Frozen):
    """One uv cache directory, held under control by exactly one of two rules.

    ``min_gib``: measure the cache (``uv cache size`` walks every file) and ``uv cache prune`` it once it holds ``min_gib``,
    with an optional size ``cap``. ``free_disk``: read the free space of the cache's filesystem and evict old entries only
    when it is low; the cache is never measured and ``uv_binary`` is not run.
    """

    path: HostPath
    uv_binary: NonEmptyStr
    min_gib: float | None = Field(default=None, ge=0)
    ci_prune: bool = False
    timeout_seconds: float = Field(
        gt=0, allow_inf_nan=False
    )  # `uv cache size` walks every file of the cache and can take minutes; also the bucket scan's deadline
    cap: ModelUvCacheCap | None = None
    free_disk: ModelUvFreeDiskRule | None = None

    @model_validator(mode="after")
    def one_rule(self) -> Self:
        if (self.min_gib is None) == (self.free_disk is None):
            raise ValueError("declare exactly one of min_gib and free_disk")
        if self.free_disk is not None and self.cap is not None:
            raise ValueError("a free_disk rule takes no cap")
        if (
            self.cap is not None
            and self.min_gib is not None
            and self.cap.cap_gib < self.min_gib
        ):
            raise ValueError(
                f"cap_gib {self.cap.cap_gib} must be at least min_gib {self.min_gib}"
            )
        return self


class ModelColdStoreSource(_Frozen):
    """One cold store source: the files a glob names that nothing has changed for ``min_age_days``.

    ``glob`` is an absolute glob (``**`` recurses) that matches files; a directory, a symlink and anything the contract
    protects is never matched. ``exclude`` are absolute globs of paths this source never moves (the live ledger file, for one).
    """

    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
    glob: HostPath
    min_age_days: float = Field(gt=0)
    exclude: tuple[HostPath, ...] = ()


class ModelColdStore(_Frozen):
    """The cold store of a host: files older than a bound are moved to an external volume.

    The order of one file is copy, sha256 read back on the target, one manifest line (source path, size, sha256,
    ``archived_at``), then delete the source. ``archive_target`` is the volume path; unset, or a path that does not exist
    yet, means a dry run: every source reports the count and bytes it would move and nothing is written or removed.
    """

    archive_target: HostPath | None = None
    sources: Annotated[tuple[ModelColdStoreSource, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def source_names_unique(self) -> Self:
        names = [source.name for source in self.sources]
        if len(set(names)) != len(names):
            raise ValueError("a cold store source name is declared more than once")
        return self


class ModelSupersededCache(_Frozen):
    """A folder a cache layout no longer uses, which the pass lists and, once nothing mounts or holds it, removes.

    ``path`` names one folder; with ``ids`` it holds ``{id}`` and names one folder per id (one per runner). ``remove`` false
    (the default) only lists, so a new row is read before anything goes. A folder another user owns is emptied only by a
    container of ``remover_image`` running as that owner; without it the folder is listed as not removable.
    """

    name: NonEmptyStr
    path: HostPath
    ids: tuple[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$")], ...] = ()
    remove: bool = False
    remover_image: NonEmptyStr | None = None
    remove_timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def ids_match_template(self) -> Self:
        if ("{id}" in self.path) != bool(self.ids):
            raise ValueError("declare ids exactly when the path holds {id}")
        return self


class ModelHostRetention(_Frozen):
    """All deployment facts the node needs on one host."""

    name: NonEmptyStr
    docker_timeout_seconds: float = Field(
        gt=0
    )  # the most one docker call may take before the state reads as unknown
    lane_run_roots: tuple[HostPath, ...] = ()
    receipt_roots: tuple[HostPath, ...] = ()
    unit_roots: tuple[
        HostPath, ...
    ] = ()  # systemd unit directories: an entry a unit file names is never removed
    age_classes: tuple[ModelAgeClass, ...] = ()
    runner_groups: tuple[ModelRunnerGroup, ...] = ()
    # Each direct child folder of a root is one runner folder; report only.
    runner_roots: tuple[HostPath, ...] = ()
    uv_caches: tuple[ModelUvCache, ...] = ()
    docker_mount_guard: bool = (
        True  # keep any entry a running container bind-mounts (or holds a mount inside)
    )
    cold_store: ModelColdStore | None = None
    superseded_caches: tuple[ModelSupersededCache, ...] = ()

    def consent_refusals(
        self, consent_roots: Mapping[str, str], classes: Collection[str] = ()
    ) -> list[str]:
        """Refusal texts for a lane_results class rooted at a root the operator's archive consent names.

        ``consent_roots`` maps an absolute real path to the label of the policy entry that names it. A class
        whose real root is one of them and whose ``archive`` is false would delete what the consent says is
        archived, so it is refused unless the class declares ``plain_delete_consent`` (the operator's consent that names the run
        folders of ended lanes removable); the pass still keeps a folder a live process holds and one newer than ``keep_days``.
        ``classes`` is the classes the pass runs (empty: every class); a lane_results
        class the pass does not run is not judged.
        """
        refusals: list[str] = []
        if classes and "lane_results" not in classes:
            return refusals
        for age in self.age_classes:
            label = consent_roots.get(os.path.realpath(age.root))
            if (
                age.kind == "lane_results"
                and label is not None
                and not age.archive
                and age.plain_delete_consent is None
            ):
                refusals.append(
                    f"{age.name}: root {age.root} is archived under node_retention_cleanup's "
                    f"policy entry {label}; set archive: true, a plain delete is refused"
                )
        return refusals

    @model_validator(mode="after")
    def at_least_one_class(self) -> Self:
        if (
            not self.age_classes
            and not self.runner_groups
            and not self.runner_roots
            and not self.uv_caches
            and self.cold_store is None
            and not self.superseded_caches
        ):
            raise ValueError(
                "at least one of age_classes, runner_groups, runner_roots, uv_caches, cold_store, superseded_caches must be non-empty"
            )
        return self


class ModelHostRetentionOverlay(_Frozen):
    """The hosts that declare host retention."""

    hosts: Annotated[tuple[ModelHostRetention, ...], Field(min_length=1)]


class ModelUvBucketBound(_Frozen):
    """A folder of a uv cache whose entries a cap may evict, as the contract declares it.

    ``depth`` is how many levels under the folder a whole entry sits. ``keep_linked`` keeps an entry in which any file has
    more than one hard link: in ``archive-v0`` that is a virtual environment sharing the unpacked wheel, but a git checkout is
    hard-linked to uv's own git database (never to a virtual environment), so there the link says nothing and is not a guard.
    ``marker_suffix`` is the suffix of the zero-byte marker file uv writes beside each entry of the bucket (uv 0.13 writes a
    ``<revision>.ok`` beside every git checkout): a marker belongs to its checkout, so the scan skips one whose checkout
    folder is present and a removal unlinks the marker before the folder.
    """

    depth: int = Field(ge=1, le=3)
    keep_linked: bool
    marker_suffix: str | None = Field(
        default=None, min_length=1, pattern=r"^[A-Za-z0-9._-]+$"
    )


class ModelTerminalLoaderBound(_Frozen):
    """The ledger rows loader a terminal guard may run: its module, and the longest window it answers."""

    module: NonEmptyStr
    max_window_hours: int = Field(ge=1)


class ModelColdStoreBound(_Frozen):
    """What a cold store source may not reach, owned by the contract.

    ``min_age_days`` is the youngest a source bound may be. A matched path with a component equal to a
    ``protected_names`` entry, or whose file name matches a ``protected_file_globs`` entry (fnmatch, case-insensitive), is never moved.
    """

    min_age_days: float = Field(gt=0)
    protected_names: tuple[NonEmptyStr, ...] = ()
    protected_file_globs: tuple[NonEmptyStr, ...] = ()


class ModelRetentionBounds(_Frozen):
    """What an overlay may not exceed, owned by the contract."""

    min_keep_days: float = Field(gt=0)
    # The youngest a terminal guard may declare its window: an ended lane's run folder may go within hours of its TERMINAL,
    # while the age classes keep min_keep_days. Unset: the terminal window is bound by min_keep_days too.
    min_terminal_keep_days: float | None = Field(default=None, gt=0)
    # A trim rule's youngest run and the only names it may drop from a context folder. Unset: no overlay may declare a trim.
    min_trim_keep_days: float | None = Field(default=None, gt=0)
    trim_context_drop_names: tuple[NonEmptyStr, ...] = ()
    trim_git_timeout_seconds: float = Field(gt=0)
    root_leaf_names: Annotated[
        dict[
            Literal[
                "lane_scratch",
                "lane_results",
                "runner_mount",
                "uv_cache",
                "pre_commit_store",
                "superseded_cache",
            ],
            tuple[NonEmptyStr, ...],
        ],
        Field(min_length=1),
    ]
    allowed_container_roots: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    protected_leaf_names_always: tuple[NonEmptyStr, ...] = ()
    terminal_loader: ModelTerminalLoaderBound | None = (
        None  # the one ledger rows loader a terminal guard may run
    )
    uv_cache_max_timeout_seconds: float = Field(
        gt=0, allow_inf_nan=False
    )  # the most a uv cache row's timeout_seconds may declare: `uv cache size` is never run without a bound
    # How long a pass waits for busy runners to end a job, and how often it looks. Zero: it does not wait.
    runner_gap_wait_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    runner_gap_poll_seconds: float = Field(default=1, gt=0, allow_inf_nan=False)
    # A job this young is still in the runner's own set-up and touches none of the folders. Zero: only no job at all counts.
    runner_job_setup_seconds: int = Field(default=0, ge=0)
    # The most the sizing of one entry of a busy runner's folder may take; one not sized by then counts as over the limit.
    runner_entry_measure_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    # The most one removal of set-aside entries may take; no job waits for it. Unset: the row's docker timeout.
    runner_aside_remove_seconds: float | None = Field(
        default=None, gt=0, allow_inf_nan=False
    )
    # The most the report of unmounted runner folders may spend of the runner_work budget.
    runner_report_seconds: float = Field(gt=0, allow_inf_nan=False)
    cold_store: ModelColdStoreBound | None = None
    uv_evictable_buckets: dict[NonEmptyStr, ModelUvBucketBound] = Field(
        default_factory=dict
    )  # bucket path relative to a uv cache -> how its whole entries are found and guarded


class ModelHostRetentionRequest(_Frozen):
    """Run one pass for ``host_name``.

    ``overlay_file`` pins the overlay document; when empty the node reads the environment
    variable and then the default overlay path. ``dry_run`` reads and reports and removes
    nothing. ``classes`` restricts which classes run; empty runs all. ``age_class_names`` keeps only the age classes of those names (empty: every age class). ``lane_run_roots_only`` keeps, among the
    lane_results classes, only those whose root is one of the row's declared lane run roots (the ended lanes' run
    folders); every other class kind is unaffected. ``class_budget_seconds`` is the most one pass may
    spend (0 is no limit): an age class stops between entries once it is spent and says so in ``errors``,
    and a uv cache call gets no more than what is left.
    """

    host_name: NonEmptyStr
    overlay_file: str = ""
    dry_run: bool = False
    classes: tuple[
        Literal[
            "lane_scratch",
            "lane_results",
            "runner_work",
            "uv_cache",
            "pre_commit_store",
            "cold_store",
            "superseded_cache",
        ],
        ...,
    ] = ()
    lane_run_roots_only: bool = False
    age_class_names: tuple[NonEmptyStr, ...] = ()
    class_budget_seconds: float = Field(default=0, ge=0)


class ModelRetentionItem(_Frozen):
    """One entry the pass would remove or evict.

    ``finished_by`` names the evidence that said the lane's run finished; ``archived_to`` is where a
    removed entry's archive sits.
    """

    class_name: NonEmptyStr
    path: NonEmptyStr
    bytes: int = Field(default=0, ge=0)
    action: Literal["remove", "evict", "uv_prune", "archive_move", "list", "trim"]
    reason: str = ""
    finished_by: Literal["", "ledger", "receipt_final", "receipt_dead", "marker"] = ""
    archived_to: str = ""


class ModelUnmountedRunnerFolder(_Frozen):
    """One folder under a declared runner root that no container mounts. A report only."""

    path: NonEmptyStr
    bytes: int | None = Field(default=None, ge=0)  # None: not sized
    last_write: str = ""  # UTC; empty: not read


class ModelRetentionKept(_Frozen):
    """One entry the pass kept, with the reason."""

    class_name: str
    path: str
    reason: Literal[
        "too_new",
        "held_by_process",
        "live_lane",
        "mounted_by_container",
        "referenced_by_unit",
        "runner_busy",
        "runner_state_unknown",
        "foreign_owner",
        "special_file",
        "linked_by_venv",
        "protected",
        "under_budget",
        "below_min",
        "free_disk_ok",
        "store_locked",
        "terminal_too_new",
        "lane_unnamed",
        "lane_open",
        "finished_unknown",
        "receipt_not_final",
        "not_archivable",
        "archive_unavailable",
        "scan_budget",
        "pending_sync",
        "excluded",
        "verify_failed",
        "changed_during_copy",
        "already_gone",
        "class_held_elsewhere",
        "still_removing",
        "not_removable",
        "scan_budget_spent",
        "changed_under_pass",
        "not_finished",
        "not_a_lane_run",
        "uncommitted_changes",
        "unpushed_commit",
        "nested_git",
        "linked_worktrees",
        "git_unreadable",
        "not_a_git_copy",
        "batch_limit",
    ]


class ModelDiskReading(_Frozen):
    """A disk usage reading for one path."""

    path: str
    used_bytes: int
    total_bytes: int
    used_percent: float
    free_bytes: int = Field(ge=0)  # what a non-root user can still write


class ModelClassTotals(_Frozen):
    """Per-class totals for one pass."""

    class_name: str
    would_remove_count: int = 0
    would_remove_bytes: int = 0
    removed_count: int = 0
    freed_bytes: int = 0
    kept_count: int = 0
    kept_by_reason: dict[str, int] = Field(default_factory=dict)
    unknown_count: int = 0
    archived_count: int = 0


class ModelRetentionError(_Frozen):
    """One OSError of a pass: the class, the path it hit, and the errno (None when the error carried none)."""

    class_name: str
    path: str
    errno: int | None = None
    errno_name: str = ""
    error_type: str = ""


class ModelHostRetentionResult(_Frozen):
    """What one pass over one host's declared directories did.

    ``items`` lists entries removed or evicted; ``kept`` lists entries held with a reason;
    ``totals`` aggregates per class. ``status`` is ``refused`` when the pass was refused.
    """

    host: str
    dry_run: bool
    status: Literal["ok", "refused", "failed"]
    refusals: tuple[str, ...] = ()
    items: tuple[ModelRetentionItem, ...] = ()
    kept: tuple[ModelRetentionKept, ...] = ()
    totals: tuple[ModelClassTotals, ...] = ()
    total_bytes: int = 0
    disk_before: tuple[ModelDiskReading, ...] = ()
    disk_after: tuple[ModelDiskReading, ...] = ()
    errors: tuple[str, ...] = ()
    #: Declared folders that do not exist on the host; they fail nothing.
    absent: tuple[str, ...] = ()
    error_details: tuple[ModelRetentionError, ...] = ()
    unreadable_process_count: int = 0
    unmounted_runner_folders: tuple[ModelUnmountedRunnerFolder, ...] = ()

    @model_validator(mode="after")
    def status_consistency(self) -> Self:
        if self.status == "refused":
            if not self.refusals:
                raise ValueError("status refused requires non-empty refusals")
            if self.items:
                raise ValueError("status refused requires empty items")
        else:
            if self.refusals:
                raise ValueError("a non-refused status requires empty refusals")
        return self
