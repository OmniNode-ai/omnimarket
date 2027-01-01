# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host configuration of the alarm tick: paths and executables (OMN-19998)."""

import json
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.alarm_post_policy import ModelAlarmPostPolicy
from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)

from ..host_table import (
    HostTableError,
    add_host_names,
    own_host_id,
    read_host_aliases,
    read_stored_host_names,
)
from .model_closer_liveness_options import ModelCloserLivenessOptions
from .model_delivery_results_options import ModelDeliveryResultsOptions
from .model_drainer_watch_options import ModelDrainerWatchOptions
from .model_quiet_host_repair import ModelHostDrainerCommand
from .model_settings_wait_options import ModelSettingsWaitOptions

# The open ticket that owns the thing each alarm class watches (OMN-27751). A class with no entry
# names no ticket and its rows say so; none falls back to an umbrella. Throughput-results,
# quiet-host, tick-liveness and placement-share are not decided here.
ALARM_CLASS_TICKETS: dict[str, str] = {
    "controller-merges": "OMN-26950",  # sibling on the same count: OMN-27710
    "drainer-dead": "OMN-23976",
    "daily-backup": "OMN-26619",
    "decision-pin": "OMN-28075",
    "failed-delivery": "OMN-26619",
    "failed-units": "OMN-28152",
    "settings-store-wait": "OMN-24052",
}
# The open ticket that owns each launchd job, by label: the rows loader and answerer timeout.
JOB_TICKETS: dict[str, str] = {
    "ai.omninode.landing-tick-orchestrator": "OMN-26609",
}


def _state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


# The calendar-fired jobs of launchd/morning-workflows and their fire spacing in seconds.
CALENDAR_JOB_INTERVALS: dict[str, int] = {
    "ai.omninode.hourly-tick": 3600,
    "ai.omninode.merged-worktree-reaper": 3600,
    "ai.omninode.morning-ground-state": 86400,
    "ai.omninode.morning-friction-sweep": 86400,
}


# Where the marketplace install keeps the omni plugin, relative to the home directory (OMN-23280).
PLUGIN_UNDER_HOME = Path(".claude/plugins/marketplaces/omninode-internal/plugins/omni")
_RUNNER_UNDER_PLUGIN = Path("skills/remote-lane/scripts/onex_remote_lane.py")


FAILED_UNITS_COMMAND: tuple[str, ...] = (
    "systemctl",
    "--user",
    "list-units",
    "--state=failed",
    "--type=service",
    "--plain",
    "--no-legend",
    "onex-*",
)

UNIT_STATE_COMMAND: tuple[str, ...] = (
    "systemctl",
    "--user",
    "show",
    "--property=Id,ActiveState,Result",
)


class ModelDecisionPinDeclaration(BaseModel):
    """The node contract's ``decision_pin`` section (OMN-28075)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    installed_file: str
    ref: str
    also_pinned: tuple[str, ...]

    @classmethod
    def packaged(cls) -> "ModelDecisionPinDeclaration":
        return cls.model_validate(
            load_packaged_contract_section(
                "node_silent_failure_alarm_effect", "decision_pin"
            )
        )


class ModelSilentFailureAlarmOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_root: Path
    # queue-status keeps its trend here, outside every repository.
    trend_file: Path = Field(
        default_factory=lambda: _state_home() / "omni/queue-status/last.json"
    )
    # The PR watcher's state, whose merge records give the merges of the last hour (OMN-19998).
    # None means the registry's own copy, {registry_root}/.claude_scratch/pr-watcher/state.json.
    watcher_state: Path | None = None
    # The results bounds: merges per hour while non-draft PRs are open (the throughput tick's own
    # --min-merges-per-hour) and lanes placed on a pool host per hour. Zero turns a measure off.
    min_merges_per_hour: int = Field(ge=0)
    min_lanes_placed_per_hour: int = Field(ge=0)
    # How long a lane the lab fill handed to a detached send job may read ``pending`` with no CLAIM
    # row before the placement alarm counts it unplaced: the fill's own send cap (sendCapS 900 s).
    lane_send_cap_minutes: int = Field(ge=1)
    # Minutes the landing controller may merge nothing, by its own decisions.jsonl, while it holds
    # merge decisions deferred (OMN-26950). Zero turns the measure off.
    controller_merge_window: int = Field(ge=0)
    controller_state_dir: Path = Field(
        default_factory=lambda: Path.home() / ".local/state/omni/landing"
    )
    # The alert channel the sibling alarms use: a sourced library and the env file holding its
    # credentials. None means the registry's own alert-channel library.
    alert_lib: Path | None = None
    alert_env_file: Path = Field(
        default_factory=lambda: Path.home() / ".omnibase" / ".env"
    )
    # The channel's post policy (OMN-24562) is a runtime setting read from the settings store at each send;
    # ``post_policy`` here is only the bootstrap default, used while the store holds none or does not answer.
    # ``post_policy_state_file`` is the JSON file the gate keeps its open episodes in (state, not a setting).
    # No state file posts every alert as before.
    post_policy: ModelAlarmPostPolicy | None = None
    post_policy_state_file: Path | None = None
    # The command that lists this host's failed service units, one unit name first on each line (OMN-26619).
    # None is off; ``from_environment`` fills the systemd command on a host that has systemctl.
    failed_units_command: tuple[str, ...] | None = None
    # Reads ``Id``, ``ActiveState`` and ``Result`` of the named units, so a unit that is only running again is not taken as
    # recovered (OMN-28112). The unit names are appended. None takes a unit absent from the failed list as recovered.
    unit_state_command: tuple[str, ...] | None = None
    # Raise the daily ledger backup from its check's newest ledger row (OMN-26619); ``from_environment`` turns it on.
    watch_daily_backup: bool = False
    # The installed commit pin of the landing decision, read against the merged changes of the nodes it pins (OMN-28075).
    # None is off; ``from_environment`` fills it on the host whose landing controller install holds the file.
    decision_pin_file: Path | None = None
    # The command that reads the hook-event table: it prints ``<hostname>|<UTC stamp>``, one line
    # for each host, the stamp being that host's newest hook event (OMN-19998). None means this
    # host has none configured, which the tick reports and never treats as a pass.
    hook_events_command: tuple[str, ...] | None = None
    hook_events_timeout_seconds: int = Field(gt=0)
    # The declaration the hook-event database is read from at each tick, for a command that holds the
    # declared-psql marker (OMN-19513), so a database move needs no reinstall.
    hook_events_database_file: Path | None = None
    # Where the hook-emit drainer is watched and reinstalled (OMN-19998). None means this caller
    # configured none, which the tick reports as UNCONFIGURED and never treats as a pass.
    drainer: ModelDrainerWatchOptions | None = None
    # Alias/host and remote execution bindings come from deployment data, never from a request.
    # A host id maps to the event label (or labels) its hook events carry. Name a ``host_table``
    # instead of listing them: the aliases are then derived from that table at load time, so the
    # two cannot disagree (OMN-22755). Naming both is refused.
    host_aliases: dict[str, str | tuple[str, ...]] = Field(default_factory=dict)
    host_table: Path | None = None
    # Why ``host_table`` could not be read ('' when it was, or none is named); set by the
    # validator below. Hook events are then unattributable, which the tick reports as UNKNOWN.
    host_table_error: str = ""
    # True reads the lab host table (the one lab host list, however the deployment names it) and leaves
    # out of the quiet-host reading each host it declares unavailable: such a host takes no lane, so a
    # ledger row that names it is not lane work that lost its hook events (OMN-22778). False, the default,
    # skips no host. A table that cannot be read is reported and skips nothing.
    skip_unavailable_hosts: bool = False
    # Which lab host this tick runs on, and which one host sends the lab-wide alarms (quiet-host and
    # throughput-results read the whole lab, so every host decides the same alarm; OMN-24562). Both come
    # from the host's overlay, never from code. With a sender declared, a host whose ``host_id`` is not it
    # decides those alarms and records and sends nothing; host-local alarms are unchanged. None for the
    # sender means every host sends, which is the single-host deployment.
    host_id: str | None = None
    lab_wide_sender_host: str | None = None
    host_drainers: dict[str, ModelHostDrainerCommand] = Field(default_factory=dict)
    capture_repair_state_file: Path = Field(
        default_factory=lambda: (
            _state_home() / "omni/silent-failure-alarm/capture-repairs.json"
        )
    )
    capture_repair_cooldown_minutes: int = Field(gt=0)
    capture_max_repairs: int = Field(gt=0)
    repair_disabled_hosts: tuple[str, ...] = ()
    launchctl: str = "launchctl"
    uid: int = Field(default_factory=os.getuid)
    job_state_file: Path = Field(
        default_factory=lambda: (
            _state_home() / "omni/silent-failure-alarm/job-exits.json"
        )
    )
    # What was recorded and not yet delivered, and the receipt of each delivery (OMN-19998). The
    # ledger row records an alarm; this file records whether the channel took it.
    delivery_state_file: Path = Field(
        default_factory=lambda: (
            _state_home() / "omni/silent-failure-alarm/deliveries.json"
        )
    )
    dispatch_command: tuple[str, ...] | None = None
    dispatch_model: str = "sonnet"
    brief_dir: Path = Field(
        default_factory=lambda: _state_home() / "omni/silent-failure-alarm/briefs"
    )
    # The omni plugin root that holds the lane-brief skill (OMN-18603); unset reads OMNI_PLUGIN_ROOT.
    lane_brief_root: Path | None = None
    # Lane starts attempted in one run: the rest of the open episodes wait for the next run (OMN-18603).
    dispatch_max_per_run: int = Field(gt=0)
    dispatch_unconfigured_state_file: Path = Field(
        default_factory=lambda: (
            _state_home() / "omni/silent-failure-alarm/dispatch-unconfigured.json"
        )
    )
    job_lanes: dict[str, str] = Field(default_factory=dict)
    alarm_class_tickets: dict[str, str] = Field(
        default_factory=lambda: dict(ALARM_CLASS_TICKETS)
    )
    job_tickets: dict[str, str] = Field(default_factory=lambda: dict(JOB_TICKETS))
    # One failed exit opens an episode (OMN-19998): a daily job at three runs in a row stayed
    # unseen for three days. The cooldown and the per-tick cap keep that from flooding the lab.
    job_exit_threshold: int = Field(gt=0)
    job_cooldown_minutes: int = Field(ge=0)
    job_max_opened: int = Field(gt=0)
    # Seconds between fires for calendar jobs, which launchd prints no run interval for. An
    # interval job's own "run interval" line is read from launchctl print; a key here overrides it.
    job_intervals: dict[str, int] = Field(
        default_factory=lambda: dict(CALENDAR_JOB_INTERVALS)
    )
    # Exit codes a job declares as its own finding, by label (OMN-19998): a floor job exiting 1 for
    # floors under is working, so its episode briefs a lane to act on the finding, not the job.
    job_finding_exits: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    # The job-exit reraise bound and the install-failure alarm settings (OMN-21663).
    job_reraise_after_minutes: int = Field(ge=0)
    install_failures_file: Path | None = None
    install_failure_threshold: int = Field(gt=0)
    install_failure_window_minutes: int = Field(gt=0)
    install_failure_reraise_minutes: int = Field(ge=0)
    install_failure_state_file: Path = Field(
        default_factory=lambda: (
            _state_home() / "omni/silent-failure-alarm/install-failure.json"
        )
    )
    # The ticket closer's staleness check (OMN-20718). None means this caller configured none,
    # which the tick reports as UNCONFIGURED and never treats as a pass.
    closer: ModelCloserLivenessOptions | None = None
    # The settings store's writer this host watches (OMN-24052). None means this caller configured none, which the
    # tick reports as UNCONFIGURED and never treats as a pass.
    settings_wait: ModelSettingsWaitOptions | None = None
    # The bus the lab alarm delivery publishes its results on (OMN-26619). None means this caller configured none,
    # which the tick reports as UNCONFIGURED and never treats as a pass.
    delivery_results: ModelDeliveryResultsOptions | None = None
    bash: str = "bash"
    python: str = Field(default_factory=lambda: sys.executable)

    @model_validator(mode="before")
    @classmethod
    def contract_option_defaults(cls, data: object) -> object:
        """A bound the configuration does not name is the node contract's ``option_defaults``."""
        return lay_contract_section_under(
            "node_silent_failure_alarm_effect", "option_defaults", data
        )

    @model_validator(mode="before")
    @classmethod
    def derive_host_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not data.get("host_table"):
            return data
        if data.get("host_aliases"):
            raise ValueError("name host_table or host_aliases, not both")
        try:
            aliases: dict[str, str | tuple[str, ...]] = dict(
                read_host_aliases(Path(data["host_table"]))
            )
            error = ""
        except HostTableError as exc:
            aliases, error = {}, str(exc)
        return {**data, "host_aliases": aliases, "host_table_error": error}

    @model_validator(mode="after")
    def declared_hosts(self) -> "ModelSilentFailureAlarmOptions":
        missing = set(self.host_drainers) - set(self.host_aliases)
        if missing:
            raise ValueError(
                f"drainer targets need declared host aliases: {sorted(missing)}"
            )
        if self.drainer is not None and self.drainer.host in self.host_drainers:
            raise ValueError("local drainer host must not also have a remote command")
        if self.lab_wide_sender_host is not None and not self.host_id:
            raise ValueError("lab_wide_sender_host needs this host's host_id")
        return self

    @classmethod
    def from_environment(cls) -> "ModelSilentFailureAlarmOptions":
        """Load the options, then fill the dispatch command an older install left unset (OMN-23280).

        A host unit rendered before the runner became the installer's default has no ``dispatch_command``;
        nothing re-renders it, but the alarm runs this code. The default applies only when the runner file
        exists, so an absent runner stays unset and the daily dispatch-unconfigured row still fires. A
        value the configuration names is never replaced.
        """
        options = cls._with_stored_host_names(cls._load_environment())
        # A configuration with no host id names this machine by the pool id its short hostname answers to, else by
        # that short name, so it is never an anonymous sender of lab-wide alarms (OMN-27751). The drainer this host
        # watches is its own, so its row carries that id and never a host the configuration names (OMN-27826).
        host_id = own_host_id(
            options.host_id, socket.gethostname(), options.host_aliases
        )
        options = options.model_copy(update={"host_id": host_id})
        # The two host conditions are on wherever the alarm runs from its environment (OMN-26619): a host
        # configuration rendered before them names neither, and nothing re-renders it.
        if "watch_daily_backup" not in options.model_fields_set:
            options = options.model_copy(update={"watch_daily_backup": True})
        if (
            "failed_units_command" not in options.model_fields_set
            and shutil.which("systemctl") is not None
        ):
            options = options.model_copy(
                update={
                    "failed_units_command": FAILED_UNITS_COMMAND,
                    "unit_state_command": UNIT_STATE_COMMAND,
                }
            )
        pin_file = Path(
            ModelDecisionPinDeclaration.packaged().installed_file
        ).expanduser()
        if "decision_pin_file" not in options.model_fields_set and pin_file.is_file():
            options = options.model_copy(update={"decision_pin_file": pin_file})
        if options.drainer is not None:
            options = options.model_copy(
                update={"drainer": options.drainer.model_copy(update={"host": host_id})}
            )
        runner = Path.home() / PLUGIN_UNDER_HOME / _RUNNER_UNDER_PLUGIN
        if options.dispatch_command is None and runner.is_file():
            return options.model_copy(
                update={"dispatch_command": (options.python, str(runner), "run")}
            )
        return options

    @classmethod
    def _with_stored_host_names(
        cls, options: "ModelSilentFailureAlarmOptions"
    ) -> "ModelSilentFailureAlarmOptions":
        """Add the machine names the settings store declares to those of the host table (OMN-19513).

        Only a configuration that names a host table asks, and only one that was read. A store that does not
        answer, or a name two hosts claim, leaves the hook events unattributable and says why.
        """
        if options.host_table is None or options.host_table_error:
            return options
        names, error = read_stored_host_names()
        if not error:
            try:
                aliases = add_host_names(options.host_aliases, names)
                return options.model_copy(update={"host_aliases": aliases})
            except HostTableError as exc:
                error = str(exc)
        return options.model_copy(
            update={"host_table_error": f"settings store lab_hosts: {error}"}
        )

    @classmethod
    def _load_environment(cls) -> "ModelSilentFailureAlarmOptions":
        config = os.environ.get("ONEX_SILENT_FAILURE_ALARM_CONFIG")
        if config:
            path = Path(config)
            document = json.loads(path.read_text())
            if isinstance(document, dict):
                # A configuration written before the ledger moved to the bus still names a ledger file and its
                # appender; neither is used, so they are dropped here rather than refused.
                document.pop("ledger", None)
                document.pop("ledger_lock", None)
            table = document.get("host_table") if isinstance(document, dict) else None
            if table and not Path(table).is_absolute():
                # A relative table path is read from the configuration file's own directory.
                document["host_table"] = str(path.resolve().parent / table)
            return cls.model_validate(document)
        root = os.environ.get("OMNI_HOME")
        if not root:
            raise ValueError(
                "OMNI_HOME or ONEX_SILENT_FAILURE_ALARM_CONFIG is required"
            )
        # The bounds are passed by mapping, so the call names only what the environment gives.
        bounds = lay_contract_section_under(
            "node_silent_failure_alarm_effect", "option_defaults", {}
        )
        return cls(
            **cast("dict[str, Any]", bounds),
            registry_root=Path(root),
            install_failures_file=Path(
                os.environ.get("ONEX_INSTALL_FAILURES_FILE")
                or _state_home() / "omni/landing/install-failures.jsonl"
            ),
        )
