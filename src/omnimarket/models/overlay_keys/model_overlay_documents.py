# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The documents of the six deployment overlays: ``repos``, ``lab_hosts``, ``hygiene_vocab``,
``remote_lane``, ``idle_slot_fill`` and ``throughput_tick``.

Each overlay is the YAML mapping ``<root>/<id>/overlay.yaml`` of its id's fields, read through
``load_structured_overlay``. Every field of a document is one overlay key, named
``<id>.<field>``; the package ships no value for any of them. Other overlays name a repository by
role (``plugin_source``, ``private_data``, ``deploy``, ``knowledge_base``) and the ``repos``
overlay resolves a role to a directory name.
"""

from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from omnimarket.models.lab_host_key import public_key_parts
from omnimarket.models.model_host_role import EnumHostRole

# A registry root as a probe script quotes it: no quote, backtick, space or ``$(``.
RegistryRoot = Annotated[
    str, StringConstraints(min_length=1, pattern=r"^[A-Za-z0-9_$/.~-]+$")
]
# One directory name beside or under the registry root.
DirName = Annotated[
    str, StringConstraints(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
]
# The name of an environment variable.
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


def _relative_path(value: str) -> str:
    if value.startswith("/") or ".." in value.split("/"):
        raise ValueError("must be a path inside the clone: relative, no '..' segment")
    return value


# A path inside a clone: relative, no ``..`` segment.
RelPath = Annotated[
    str,
    StringConstraints(min_length=1, pattern=r"^[A-Za-z0-9_./-]+$"),
    AfterValidator(_relative_path),
]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# The login, jump host and key file a lab host row may declare for its ssh destination (OMN-17427). The rules are the launcher's
# and the placement plugin's: none may read to ssh as an option or hold a space or shell syntax.
SshUser = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")]
SshJump = Annotated[
    str,
    StringConstraints(
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.@:\[\]-]*(,[A-Za-z0-9_][A-Za-z0-9_.@:\[\]-]*)*$"
    ),
]


def _identity_path(value: str) -> str:
    if ".." in value.split("/"):
        raise ValueError("must not hold a '..' segment")
    return value


SshIdentity = Annotated[
    str,
    StringConstraints(pattern=r"^(~/|/)[A-Za-z0-9_./+-]+$"),
    AfterValidator(_identity_path),
]


def _volumes_root(value: str) -> str:
    if not value.strip("/"):
        raise ValueError("must be a directory, not the filesystem root")
    return value


VolumesRoot = Annotated[
    str,
    StringConstraints(pattern=r"^/[A-Za-z0-9._/-]*$"),
    AfterValidator(_volumes_root),
]

# The address of a host's iLO management processor (OMN-22870): a bare IPv4, IPv6 or DNS name, as the iLO setup verb of
# ``node_ilo_redfish_effect`` takes it. No scheme, path, port, space or leading dash; the port and the pinned certificate live
# in that node's own overlay.
IloAddress = Annotated[
    str, StringConstraints(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9.:-]*$")
]


def _host_public_key(value: str) -> str:
    parts = value.split()
    if len(parts) != 2:
        raise ValueError(
            "a host key is exactly two whitespace-separated tokens: "
            "key type and base64 key, no comment"
        )
    public_key_parts(value)
    return value


HostPublicKey = Annotated[str, AfterValidator(_host_public_key)]


RepoRole = Literal["plugin_source", "private_data", "deploy", "knowledge_base"]


class _ModelOverlayBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelLabHostClone(_ModelOverlayBase):
    """A registry clone a pool host must carry."""

    repo: NonEmptyStr
    ref: NonEmptyStr
    path: NonEmptyStr


class ModelLabHostRow(_ModelOverlayBase):
    """One pool host row of the lab host table."""

    name: NonEmptyStr
    target: NonEmptyStr
    # The address of the host's iLO (HPE management processor), for the hosts that have one. The iLO setup
    # verb of node_ilo_redfish_effect reads it, so a host is set up from its table row (OMN-22870).
    ilo_address: IloAddress | None = None
    # Further ssh destinations of the same machine, tried after ``target`` in order: nonempty names,
    # none equal to ``target``, none repeated (the rule of the launcher's ``_fallback_targets``).
    fallback_targets: tuple[NonEmptyStr, ...] = ()
    # The public ssh host keys this machine's sshd presents, declared so another host
    # can write them to its known_hosts (never trust on first use).
    host_keys: tuple[HostPublicKey, ...] = ()
    # The names the machine's own hook events carry as their host (its native hostname), for a row whose ``target`` or
    # ``fallback_targets`` do not give it. The quiet-host alarm attributes a hook event to the row it names, so a host
    # whose native name is none of its destinations (an ssh alias, an address, a tailnet name) declares it here (OMN-22778).
    hostnames: tuple[NonEmptyStr, ...] = ()
    # The login every destination of the row is reached as, the jump host (ssh ``-J``) it is reached through, and the key file
    # offered to it (OMN-17427). Omitted: ssh's own defaults, as before. The probe and the launcher pass them; this model only
    # keeps a table that carries them from being refused whole.
    ssh_user: SshUser | None = None
    proxy_jump: SshJump | None = None
    ssh_identity: SshIdentity | None = None
    # The same three cells for the ``fallback_targets`` destinations, which a machine off the lab LAN
    # reaches by a different route than ``target``. Omitted: the row-level cell applies. Same rules as above.
    fallback_ssh_user: SshUser | None = None
    fallback_proxy_jump: SshJump | None = None
    fallback_ssh_identity: SshIdentity | None = None
    local: bool = False
    codex: bool = Field(default=False, strict=True)
    # The host is admitted as a Tart VM host of the clean-VM walk (OMN-23204): its admission receipt names the tart version,
    # the image digest and the probe results. Omitted means not admitted. Independent of ``roles``, whose declaration makes the
    # table require one desired-publisher.
    tart: bool = False
    available: bool = True
    # An out-of-placement row (``available: false``) the other lab hosts still reach over ssh (OMN-27502): an inference-only Mac takes
    # no lane, no probe and no unit, yet every lab host ssh's it by name. ``true`` keeps the installs of
    # node_lab_host_key_distribution_effect (the declared public keys in authorized_keys, the declared host keys in known_hosts and the
    # rendered ssh alias) reaching it; placement stays decided by ``available`` alone. Omitted: an unavailable row takes no ssh install, as before.
    ssh_reachable: bool = False
    roles: (
        tuple[Literal["lab-proof", "lab", "launcher", "desired-publisher"], ...] | None
    ) = None
    # What the host is for (OMN-24263): the role whose baseline the host drift check holds the host to, so every host of
    # a role carries the same processes and clones and a difference is a declared role difference. Not ``roles`` above, which
    # names the overlay store's publishers. Omitted: the host declares no role and the baseline step refuses it.
    host_role: EnumHostRole | None = None
    unavailable_reason: str | None = None
    # Model serving is independent of lane/unit placement. Omitted: inherit the validated
    # ``available`` value, preserving the existing policy for every row without this column.
    # Keep this after ``available``: Pydantic passes preceding validated fields to the factory.
    model_serving: bool = Field(default_factory=lambda data: data["available"])
    # A collaborator machine: it takes no lane bound to a lane the non-contributor rows bind, only
    # one bound to its own ``lane_binding``, and only while ``lane_ready`` says that lane can take a
    # lane (the remote-lane placement node judges it).
    contributor: bool = False
    # The lane a lane on this host is bound to. Omitted: ``ledger_bus_lane``, which is also where
    # the host writes the work ledger. A contributor row names its own lane here.
    lane_binding: str | None = None
    # Whether ``lane_binding`` can take a lane today. Fail closed: a contributor row is not ready
    # until a data change says it is, and ``lane_not_ready_reason`` is the sentence every refusal
    # prints until then.
    lane_ready: bool = False
    lane_not_ready_reason: str | None = None
    push: bool = True
    # Whether the other lab hosts must hold an ssh route to this host (the ``lab-ssh`` capability of node_host_capability_compute).
    # ``false`` marks a machine the lab does not own: its login and keys are its owner's, so no lab host is refused for lacking a route to it.
    lab_ssh_peer: bool = True
    # 0 places no lane or landing worker on the host (OMN-22015); a lab-run unit is judged by slots, not this cap.
    cap: int | None = Field(default=None, ge=0, strict=True)
    # The cores of the host (OMN-24489): when declared, a ``cap`` above it is refused, so a cap set through the store stays within the hardware.
    cores: int | None = Field(default=None, ge=1, strict=True)
    # The units the host's lab-work serve process runs at once (``serve --max-units``); omitted: the serve default.
    unit_slots: int | None = Field(default=None, ge=1, le=64, strict=True)
    reserve: int | None = Field(default=None, ge=0)
    unit_cores: float | None = Field(default=None, gt=0)
    penalty: float = Field(default=0.0, ge=0)
    max_cpu_c: float | None = Field(default=None, gt=0)
    model_port: int | None = Field(default=None, ge=1, le=65535)
    # Further ports of the same host's model servers, beside ``model_port`` (a host serving :8111 and :8112): each a valid port,
    # none equal to ``model_port``, none repeated. Needs ``model_port``; omitted: the host serves the one model.
    extra_model_ports: tuple[Annotated[int, Field(ge=1, le=65535)], ...] = ()
    cloud_consent: str | None = None
    tenant_id: str | None = None
    ledger_bus_lane: str | None = None
    ledger_bus_python: str | None = None
    # The ledger a lane on this host is configured with: absolute or ``$OMNI_HOME/`` form, filled on the host.
    ledger_path: (
        Annotated[
            str, StringConstraints(pattern=r"^(?:/|\$OMNI_HOME/)[A-Za-z0-9._/-]+$")
        ]
        | None
    ) = None
    # Where a Mac mounts its external volume (OMN-22688): an absolute directory, never the filesystem root.
    volumes_root: VolumesRoot | None = None
    parity_python: str | None = None
    parity_clones: tuple[NonEmptyStr, ...] = ()
    gh_absent: bool = False
    lab_work_root: str | None = None
    # Where the registry root's ``omni_worktrees`` resolves to, on the host's data drive (OMN-26371): an absolute directory named omni_worktrees.
    lab_worktree_root: (
        Annotated[
            str, StringConstraints(pattern=r"^/[A-Za-z0-9_./+-]+/omni_worktrees$")
        ]
        | None
    ) = None
    # Where a lane's temp directory (``TMPDIR``) and its tool caches (``XDG_CACHE_HOME``, with ``UV_CACHE_DIR`` under it)
    # sit, on the host's data drive (OMN-26371): an absolute directory, never the filesystem root. The serve unit installer
    # writes them into the serve environment and refuses one on a volume above the work-root bar.
    lab_tmp_root: (
        Annotated[str, StringConstraints(pattern=r"^/[A-Za-z0-9_./+-]+$")] | None
    ) = None
    lab_cache_root: (
        Annotated[str, StringConstraints(pattern=r"^/[A-Za-z0-9_./+-]+$")] | None
    ) = None
    # The size in GiB the host's system volume (the logical volume mounted at ``/``) is wanted at (OMN-28167). The host
    # installer's system-volume step grows the volume to it online and never shrinks one. Omitted: the step refuses.
    system_volume_gib: int | None = Field(default=None, ge=1, strict=True)
    # The minute of the hour at which the host's adopt-merged timer fires (OMN-25621). Omitted: the timer renderer refuses the host.
    adopt_merged_minute: int | None = Field(default=None, ge=0, le=59, strict=True)
    report_retention_days: int | None = Field(default=None, ge=1)
    # Variables set in the environment of a lane that runs on this host (OMN-19998), by environment variable name; the lane
    # launcher reads them from the host row, so a value is declared once per host and never in the lane's own command.
    lane_env: dict[
        Annotated[str, StringConstraints(pattern=r"^[A-Z_][A-Z0-9_]*$")], str
    ] = Field(default_factory=dict)
    clones: tuple[ModelLabHostClone, ...] = ()
    # What the host can take, read by lab work placement (OMN-17232) next to ``available``. Flat
    # columns, because the plugin's table reader is a flat ``key: value`` parser. An omitted column
    # means the default in the lab-work node contract's ``placement.host_defaults``.
    # ``avx2``: the host runs wheels built with AVX2 (an Ivy Bridge host does not).
    avx2: bool | None = None
    # ``docker``: the host takes Docker work. ``false`` on every macOS row (operator RULING
    # 2026-11-01T20:24:40Z): a host table row, because the advertised tool list is the same on every host.
    docker: bool | None = None
    # ``min_free_gb``: this host's own memory admission bar for a unit, replacing the caller's bar.
    min_free_gb: float | None = Field(default=None, ge=0)
    # ``min_free_disk_gb``: the GiB each volume a lane writes to must keep free before lane placement admits the host,
    # replacing the shared disk bar of the lane priority contract (OMN-28918). A build that does not declare this field
    # refuses the whole table, so a value is stored only after every reader of the table runs a build that declares it.
    min_free_disk_gb: float | None = Field(default=None, gt=0, strict=True)
    # ``job_kinds``: the work kinds (test, build, lint, code_draft, other) the host takes; omitted: all.
    job_kinds: tuple[NonEmptyStr, ...] | None = None
    # ``max_weight``: the heaviest unit weight the host takes (the contract's ``placement.weights``).
    max_weight: NonEmptyStr | None = None
    # ``speed``: a measured figure, relative to h101 on the same suite (1.0); ranks the host.
    speed: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _roles_are_compatible(self) -> "ModelLabHostRow":
        """Require distinct roles compatible with host availability and capacity."""
        roles = self.roles or ()
        if len(set(roles)) != len(roles):
            raise ValueError(f"lab host {self.name!r}: roles must not repeat")
        if not self.available and roles:
            raise ValueError(f"lab host {self.name!r}: unavailable host has roles")
        if "launcher" in roles:
            if self.cap != 0:
                raise ValueError(f"lab host {self.name!r}: launcher requires cap == 0")
            if "lab" in roles or "lab-proof" in roles:
                raise ValueError(
                    f"lab host {self.name!r}: launcher cannot carry lab or lab-proof roles"
                )
        return self

    @model_validator(mode="after")
    def _cap_is_within_cores(self) -> "ModelLabHostRow":
        """A cap is at most the cores the row declares."""
        if self.cap is not None and self.cores is not None and self.cap > self.cores:
            raise ValueError(
                f"lab host {self.name!r}: cap {self.cap} is above its {self.cores} cores"
            )
        return self

    @model_validator(mode="after")
    def _fallback_targets_are_distinct_from_target(self) -> "ModelLabHostRow":
        """No fallback name is the row's ``target`` or repeats another."""
        names = self.fallback_targets
        if self.target in names or len(set(names)) != len(names):
            raise ValueError(
                f"lab host {self.name!r}: fallback_targets repeats target or itself: {list(names)}"
            )
        return self

    @model_validator(mode="after")
    def _extra_model_ports_are_distinct(self) -> "ModelLabHostRow":
        """Extra serving ports need ``model_port`` and neither repeat it nor each other."""
        ports = self.extra_model_ports
        if ports and self.model_port is None:
            raise ValueError(
                f"lab host {self.name!r}: extra_model_ports needs model_port"
            )
        if self.model_port in ports or len(set(ports)) != len(ports):
            raise ValueError(
                f"lab host {self.name!r}: extra_model_ports repeats model_port or itself: {list(ports)}"
            )
        return self

    @model_validator(mode="after")
    def _host_keys_are_distinct(self) -> "ModelLabHostRow":
        """No public host key repeats within the row's ``host_keys``."""
        if len(set(self.host_keys)) != len(self.host_keys):
            raise ValueError(f"lab host {self.name!r}: host_keys repeats a public key")
        return self

    @property
    def takes_ssh_installs(self) -> bool:
        """Whether the ssh-side installs (declared keys, declared host keys, ssh aliases) reach the row: placed, or declared ``ssh_reachable``."""
        return self.available or self.ssh_reachable


class ModelUnitNeedsRule(_ModelOverlayBase):
    """A unit of ``repo`` (a repository name without its owner; ``kind`` narrows it) needs these host capabilities.

    The public lab-work placement contract carries the rules that name public repositories; a private
    repository's rule is data of the table, next to the host rows that declare the capability."""

    repo: NonEmptyStr
    kind: NonEmptyStr | None = None
    needs: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    reason: NonEmptyStr


class ModelLabHostsTable(_ModelOverlayBase):
    """The lab host table: the document a file named by ``ONEX_LAB_RUN_HOSTS`` holds."""

    hosts: Annotated[tuple[ModelLabHostRow, ...], Field(min_length=1)]
    # The declared bus lane the pool serves lab work on; carried by the table shape, not an overlay key.
    bus_lane: str | None = None
    # What units of named repositories need of a host (OMN-17232), matched against the host columns above;
    # carried by the table shape, not an overlay key.
    unit_needs: tuple[ModelUnitNeedsRule, ...] = ()
    # Repository name -> the tools a lane in it needs on its host (OMN-20266), matched against the tools a host's capacity
    # advertisement carries; a private repository's row lives here, in the settings store, never in a public file.
    repo_tools: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    # The overlay store projects the whole lab_hosts overlay into the file ONEX_LAB_RUN_HOSTS names, so a table file may hold
    # the registry roots too; the placement reads only the hosts from it, the roots key is read from the overlay (OMN-23036).
    registry_root_candidates: (
        Annotated[tuple[RegistryRoot, ...], Field(min_length=1)] | None
    ) = None
    # The Claude client version every lab host runs (OMN-28145); it decides which model the names sonnet and opus
    # resolve to. Unset leaves the host installer's contract default.
    claude_client_version: Annotated[
        str | None, StringConstraints(pattern=r"^\d+\.\d+\.\d+$")
    ] = None

    @model_validator(mode="after")
    def _roles_have_one_desired_publisher(self) -> "ModelLabHostsTable":
        """Require one desired-state publisher whenever the table declares roles."""
        if any(host.roles for host in self.hosts):
            count = sum(
                "desired-publisher" in (host.roles or ()) for host in self.hosts
            )
            if count != 1:
                raise ValueError(
                    f"desired-publisher role must appear on exactly one row; found {count}"
                )
        return self

    @model_validator(mode="after")
    def _contributor_lane_is_its_own(self) -> "ModelLabHostsTable":
        """A contributor row declares a lane of its own: none a non-contributor row binds."""
        house = {
            h.lane_binding or h.ledger_bus_lane
            for h in self.hosts
            if not h.contributor and (h.lane_binding or h.ledger_bus_lane)
        }
        for host in self.hosts:
            if not host.contributor:
                continue
            if host.lane_binding is None:
                raise ValueError(
                    f"contributor host {host.name} declares no lane_binding"
                )
            if host.lane_binding in house:
                raise ValueError(
                    f"contributor host {host.name} binds {host.lane_binding}, "
                    "the lane the non-contributor hosts bind"
                )
            if not host.lane_ready and not host.lane_not_ready_reason:
                raise ValueError(
                    f"contributor host {host.name} is not lane_ready and "
                    "declares no lane_not_ready_reason"
                )
        return self


class ModelLabHostsOverlay(ModelLabHostsTable):
    """Keys ``lab_hosts.hosts`` and ``lab_hosts.registry_root_candidates``."""

    # Registry roots tried in order on a probed host; ``$HOME`` expands there.
    registry_root_candidates: Annotated[tuple[RegistryRoot, ...], Field(min_length=1)]


class ModelReposOverlay(_ModelOverlayBase):
    """Keys ``repos.*``: the directory name of each repository role, and the variables that hold a clone path."""

    plugin_source: DirName
    private_data: DirName
    knowledge_base: DirName
    deploy: DirName
    # Variable names in the order a reader tries them; the first one set names the private data clone.
    private_data_home_envs: Annotated[tuple[EnvName, ...], Field(min_length=1)]
    knowledge_base_home_env: EnvName
    # Roles whose clone sits beside the registry root, not under it.
    beside_root: Annotated[
        tuple[Literal["private_data", "knowledge_base"], ...], Field(min_length=1)
    ]


class ModelHygieneVocabOverlay(_ModelOverlayBase):
    """Keys ``hygiene_vocab.*``: two vocabulary files inside the private data clone."""

    vocabulary_rel: RelPath
    lab_vocabulary_rel: RelPath


class ModelRemoteLaneOverlay(_ModelOverlayBase):
    """Keys ``remote_lane.*``."""

    runtime_config_rel: RelPath
    # Roles whose repository a cloud lane never takes.
    cloud_excluded_roles: Annotated[tuple[RepoRole, ...], Field(min_length=1)]


class ModelCloudBacklog(_ModelOverlayBase):
    """What a free cloud slot may take from the backlog; changing a list is a new operator ruling."""

    ruling: NonEmptyStr
    note: NonEmptyStr
    repos: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    excluded_repos: tuple[NonEmptyStr, ...]
    lab_markers: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    sprint_state_types: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    max_estimate: int = Field(ge=0)
    window_hours: int = Field(ge=1)


class ModelExperimentDesign(_ModelOverlayBase):
    """One idle-slot experiment."""

    id: NonEmptyStr
    title: NonEmptyStr
    repo: NonEmptyStr
    design: NonEmptyStr
    measure: NonEmptyStr


class ModelIdleSlotFillOverlay(_ModelOverlayBase):
    """Keys ``idle_slot_fill.*``."""

    process_fix_roles: Annotated[tuple[RepoRole, ...], Field(min_length=1)]
    mvp_repos: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    always_out_roles: Annotated[tuple[RepoRole, ...], Field(min_length=1)]
    cloud_backlog: ModelCloudBacklog
    experiment_designs: Annotated[
        tuple[ModelExperimentDesign, ...], Field(min_length=1)
    ]


class ModelThroughputTickOverlay(_ModelOverlayBase):
    """Keys ``throughput_tick.*``: the fix texts of the host-tick checks."""

    host_tick_fix: NonEmptyStr
    host_tick_owned_fix: NonEmptyStr
    host_ticks_fix: NonEmptyStr


# OMN-26903: the landing worker's clock. A landing fix worker waits for a host slot and its setup (bounded by ``wait_max_s``), then works for
# at least ``engine_min_s`` counted from the moment its engine starts, then has ``push_reserve_s`` to publish. The lease the controller grants at
# dispatch covers the three, and the controller re-stamps it when the worker's engine starts, never past ``lease_cap_s`` from the dispatch (the
# lane guard's hard cap is 3 hours). ``lane_mem_gib`` is the lane guard's memory cap for the worker (the guard's ceiling is 32 GiB) and
# ``push_timeout_s`` the bound on its push; the push reserve must cover the push timeout, so the lease sum stays consistent. No engine starts with under ``start_min_s``, the p90 of a successful fix. No value lives here: the reader
# (the landing worker's own limits reader) holds the measured defaults and takes the store's document over them, so a set names all eight.


class ModelLandingWorkerLimitsOverlay(BaseModel):
    """The landing worker's wait bound, engine minimum, push reserve, start minimum, lease cap, re-stamp margin and push timeout in seconds, and its lane memory cap in GiB."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_max_s: int = Field(gt=0)
    engine_min_s: int = Field(gt=0)
    push_reserve_s: int = Field(gt=0)
    start_min_s: int = Field(gt=0)
    lease_cap_s: int = Field(gt=0)
    restamp_margin_s: int = Field(gt=0)
    lane_mem_gib: int = Field(gt=0, le=32)
    push_timeout_s: int = Field(gt=0)

    @model_validator(mode="after")
    def _a_lease_that_fits_its_cap(self) -> Self:
        if self.push_reserve_s < self.push_timeout_s:
            raise ValueError("push_reserve_s is under push_timeout_s")
        if self.start_min_s > self.engine_min_s:
            raise ValueError("start_min_s passes engine_min_s")
        lease = self.wait_max_s + self.engine_min_s + self.push_reserve_s
        if lease > self.lease_cap_s:
            raise ValueError(
                f"the lease {lease} s (wait + engine + push reserve) passes lease_cap_s {self.lease_cap_s}"
            )
        return self
