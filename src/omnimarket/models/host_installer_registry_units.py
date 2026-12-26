# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for the registry module tick unit installer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelRegistryUnitsRequest(BaseModel):
    """Install, render or inspect one registry_module_tick unit.

    ``project_path`` is the unit's project path override: a checkout of the unit's registry project (a branch
    worktree) that the rendered unit runs in place of the canonical clone ``registry_root/<registry_project>``.
    ``expected_revision`` is the commit that checkout must be at. ``path_overrides`` replaces the value of the
    environment variables the unit contract lists as path-overridable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    # A held unit is one an operator stopped on purpose (OMN-27660): an install writes its files and reloads the manager
    # but never enables or restarts its timer while the timer is stopped, so a drift run leaves the hold in place.
    held: bool = False
    # A hand-installed systemd user unit this install replaces (its name without a suffix): the install disables its timer
    # and keeps its files, records the name, and an uninstall or a rollback of this install enables it again.
    retire_unit: str = Field(default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$")
    # When a branch install of this unit stops being protected from the host reconcile (ISO 8601, UTC); empty
    # records no branch install. The reconcile reads it back from the install record.
    branch_install_expires_at: str = ""
    mode: Literal[
        "dry-run", "install", "status", "kickstart", "uninstall", "rollback"
    ] = "dry-run"
    home: str
    registry_root: str
    workspace_config_root: str = ""
    plans_path: str = ""
    marketplace_root: str = ""
    # A copied unit takes scripts and matching packages from this one plugin root.
    source_root: str = ""
    ledger_path: str = ""
    project_path: str = ""
    # A pushed branch of the unit's registry project: the installer makes its own standalone checkout of it under
    # .onex_state/branch-installs and installs the unit from that (OMN-22171). Exclusive with project_path.
    branch: str = Field(
        default="",
        pattern=r"^(?:[A-Za-z0-9_][A-Za-z0-9_-]*(?:[./][A-Za-z0-9_-]+)*)?$",
    )
    expected_revision: str = ""
    path_overrides: dict[str, str] = Field(default_factory=dict)
    # Persisted in units that declare this input; launchd does not inherit the
    # installing shell's environment. An empty value defers to that shell.
    runtime_ssh_host: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.@-]*)?$"
    )
    # The Phoenix base URL a unit that declares this input persists for its tick (the factory floor reads its trace
    # count and newest span age there). Persisted for the same reason as runtime_ssh_host; empty defers to the shell.
    phoenix_url: str = Field(default="", pattern=r"^(?:https?://[^\s/]+(?:/\S*)?)?$")
    # The checkout whose interpreter and ledger appender the alarm unit runs (its launchd PATH has none), and the host
    # table file the alarm reads each host's event names from. Persisted in the unit's install record, so a reinstall
    # with neither reproduces the configuration. Empty defers to the installing shell, then to the last install.
    appender_root: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    host_table_path: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    # The psql invocation (command and connection arguments, no query) on the runtime host that opens the database the alarm
    # reads hook events from. Host data, persisted in the alarm unit's install record; empty defers to the installing shell's
    # ONEX_ALARM_HOOK_EVENTS_PSQL, then to the last install. A single line.
    hook_events_psql: str = Field(default="", pattern=r"^[^\r\n]*$")
    # The name the ledger knows the installing host by, persisted in a unit that declares this input (the factory floor
    # publisher's join J5 step and its ledger reads name it). Empty defers to the installing shell's ONEX_LEDGER_HOST_NAME.
    ledger_host_name: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$"
    )
    # The loopback upstream a tailnet_serve_fronts unit front names by `target_input` (the principal issuer's local URL is host data,
    # never a contract literal). A front whose input is absent applies nothing.
    serve_upstreams: dict[str, str] = Field(default_factory=dict)
    # The host that serves the PR watcher: the source a watcher_state_sync unit copies the first-path state file from.
    # Empty defers to the installing shell's ONEX_PR_WATCHER_SERVE_HOST; a state-sync install with none is refused.
    watcher_serve_host: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.@-]*)?$"
    )
    # The lab host-table row name of the dev host, persisted in the R8 and R9 scenario units (OMN-25878): their scheduled tick
    # waits for that host's /ready before it runs and exits 65 when the name is unset. Empty defers to the installing shell's
    # ONEX_DEV_READINESS_HOST.
    dev_readiness_host: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$"
    )
    # The port dev answers /ready on, persisted beside dev_readiness_host (OMN-27963): no contract types it, and the tick
    # exits 65 when it is unset. Empty defers to the installing shell's ONEX_DEV_READINESS_PORT.
    dev_readiness_port: str = Field(default="", pattern=r"^(?:[1-9][0-9]{0,4})?$")
    # The lab_hosts row this install is for; names the declared overlays clone. Empty defers to
    # ledger_host_name, then to the installing shell's ONEX_LEDGER_HOST_NAME.
    host_name: str = Field(default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$")
    # The folder the host retention unit's archive entries copy into (ONEX_RETENTION_ARCHIVE_ROOT, OMN-26097). Optional: with none,
    # an archive entry removes nothing and is kept as archive_unavailable. An install refuses a value that is not an existing directory.
    retention_archive_root: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    # The secret store folder the Linear snapshot unit reads LINEAR_API_KEY from (OMN-22361). A setting of the installing shell
    # (ONEX_LINEAR_SNAPSHOT_STORE_FOLDER), never spelled in the contract; the unit refuses an install that names none.
    snapshot_store_folder: str = Field(
        default="", pattern=r"^(?:/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)?$"
    )
    # The remote-lane runner script the alarm starts for each episode it opens. Optional: a configuration that has no
    # value for it carries no dispatch_command, and the alarm sends no lane (it says so in its row).
    remote_lane_runner: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    # The lab host that sends the lab-wide silent-failure alarms (quiet-host, throughput-results), declared by the host's
    # overlay (OMN-24562). The other hosts decide those alarms and send nothing. Empty defers to the installing shell's
    # ONEX_ALARM_LAB_WIDE_SENDER_HOST, then to the last install; with none, every host sends.
    alarm_lab_wide_sender_host: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$"
    )
    # The lab copy of the landing controller's state, '<ssh host>:<directory>', persisted in a unit that declares this
    # input (the landing state mirror pulls from it). Empty defers to the installing shell's ONEX_LANDING_STATE_SOURCE.
    landing_state_source: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.@-]*:[^\s]+)?$"
    )
    # The path of the operator's bootstrap env file the lab-state alarm reads two named keys from (the Slack bot token
    # and the alert channel id) when the unit's environment does not hold them. Only the path is persisted, never a value.
    alert_env_file: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    # The ledger read command a unit that declares this input persists in place of the read command its contract renders
    # (OMN-23606): an absolute executable followed by plain words, no shell metacharacters. The factory floor's 14-day
    # window read took 23.5 s through the rendered command and 15.9 s through the internal ledger source on the launching
    # Mac (load 12 to 16), which put its 30 s step over the limit. Empty defers to the installing shell, then to the
    # contract's rendered command.
    ledger_read_command: str = Field(
        default="", pattern=r"^(?:/[^\s;&|`$<>()'\"\\]+(?: [^\s;&|`$<>()'\"\\]+)*)?$"
    )
    # The address of the Valkey the board's source read cache keeps its answers in (OMN-24050). Empty defers to the installing shell;
    # unset in both, the cache is off and each step reads its sources as it did. No password is a request input: a rendered unit is
    # printed by a dry run, so a secret never goes into it.
    source_cache_valkey_host: str = Field(
        default="", pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_.-]*)?$"
    )
    source_cache_valkey_port: str = Field(default="", pattern=r"^(?:[0-9]{1,5})?$")
    # The reference of the Valkey password the board's source read cache uses (OMN-24112): a store path
    # (secret://onex/<folder>/<KEY>) naming where the password is kept, never the password. A dry run prints the
    # rendered unit, so a value must never be a request input. Empty defers to the installing shell; unset in both,
    # the cache connects with no password.
    source_cache_valkey_password_ref: str = Field(
        default="",
        pattern=r"^(?:secret://onex/(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)*[A-Za-z0-9][A-Za-z0-9_.-]*)?$",
    )
    # The database address the capture silence watch reads (OMN-24325): a postgresql URL with a user, a host, a port and a database and
    # no password (the pattern refuses one), because a dry run prints the rendered unit. Empty defers to the installing shell.
    capture_watch_db_url: str = Field(
        default="",
        pattern=r"^(?:postgresql://[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:[0-9]{1,5}/[A-Za-z0-9_]+)?$",
    )
    # The reference of that login's password (OMN-24325): a store path, never the password; the watch resolves it at run time through
    # the secret_store block of its overlay. Same shape as source_cache_valkey_password_ref. Empty defers to the installing shell.
    capture_watch_db_password_ref: str = Field(
        default="",
        pattern=r"^(?:secret://onex/(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)*[A-Za-z0-9][A-Za-z0-9_.-]*)?$",
    )
    # The host file of the agent wake unit (OMN-28238): the agent hosts, how each is reached and what it runs.
    agent_hosts_file: str = Field(default="", pattern=r"^(?:/[^\s]+)?$")
    # Set only with mode "dry-run": the verb the dry run was asked about; the handler returns its plan and touches nothing.
    plan_verb: Literal["kickstart", "uninstall", "rollback"] | None = None

    @model_validator(mode="after")
    def _refuse_two_projects(self) -> ModelRegistryUnitsRequest:
        if self.branch and self.project_path:
            raise ValueError("branch and project_path are exclusive; name one")
        return self

    @model_validator(mode="after")
    def _refuse_plan_verb_outside_dry_run(self) -> ModelRegistryUnitsRequest:
        if self.plan_verb is not None and self.mode != "dry-run":
            raise ValueError(
                f"plan_verb {self.plan_verb!r} is only valid with mode 'dry-run', not {self.mode!r}"
            )
        return self


class ModelRegistryUnitsResult(BaseModel):
    """``status`` is ``success`` or ``failure``; ``rendered`` is the plist text a dry-run or install produced;
    ``project`` and ``revision`` are the project the unit runs and the commit it is at; ``project_is_canonical`` says
    whether that project is the canonical registry clone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    mode: str
    status: str
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    rendered: str = ""
    project: str = ""
    revision: str = ""
    bundle_sha256: str = ""
    project_is_canonical: bool = True
    record: str = ""
    # The configuration document a unit that declares one is installed with, and where it is written.
    config: str = ""
    config_path: str = ""


class ModelCopiedUnitPayload(BaseModel):
    """Source-relative payload and runtime arguments from a unit's overlay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    copied_files: tuple[str, ...]
    copied_trees: tuple[str, ...]
    arguments: tuple[str, ...] = ()
