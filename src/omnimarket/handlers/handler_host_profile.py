# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Node handler: derive a host's clones, venvs, prepush rows and liveness rows from its one profile."""

import yaml

from omnimarket.models.model_host_profile import (
    ModelDerivedClone,
    ModelDerivedPrepushRow,
    ModelDerivedVenv,
    ModelHostProfile,
    ModelHostProfileDerived,
    ModelHostProfileDeriveRequest,
    ModelProfilePrepush,
    ModelProfilePrepushTable,
    ModelProfileUnit,
)

VENV_DIRNAME = ".venv"

# OMN-21718: the ticks that read the PR watcher's state file are gated on the watcher serve unit (ExecCondition in
# the registry units), so a host that carries the serve unit must carry them. The labels are the registry units
# job-log-filler-systemd, review-gate-context-probe-systemd, landing-join-j8-systemd and landing-ready-limit-systemd
# (OMN-27100); a test keeps this list equal to the registry units that name the serve unit or start only where the host
# writes the state file.
WATCHER_SERVE_UNIT = "onex-pr-watcher-serve.service"
WATCHER_READER_TWIN_LABELS = (
    "onex-job-log-filler",
    "onex-review-gate-context-probe",
    "onex-landing-join-j8",
    "onex-landing-ready-limit",
)

# The unit that keeps the first-path watcher state file current on a host that does not run the watcher (a registry unit,
# kind watcher_state_sync, 60 s timer). The host drift check holds the file to WATCHER_STATE_MAX_AGE_S.
WATCHER_STATE_SYNC_LABEL = "onex-pr-watcher-state-sync"
WATCHER_STATE_SYNC_SUBJECT = "pr-watcher-state-sync"
WATCHER_STATE_FIRST_PATH = ".claude_scratch/pr-watcher/state.json"
WATCHER_STATE_MAX_AGE_S = 180


def carries_state_sync(profile: ModelHostProfile) -> bool:
    """A host that names a watcher serve host and does not carry the serve unit copies the state from it."""
    return (
        profile.watcher_serve_host is not None
        and WATCHER_SERVE_UNIT not in profile.systemd_units
        and not any(
            u.native_id == WATCHER_SERVE_UNIT
            for u in (profile.liveness.units if profile.liveness else ())
        )
    )


def parse_host_profile(text: str, host: str) -> ModelHostProfile:
    """Parse one host's profile out of a profiles YAML text keyed by host name."""
    data = yaml.safe_load(text)
    hosts = data["hosts"]
    if host not in hosts:
        raise KeyError(f"host {host!r} has no profile; declared: {sorted(hosts)}")
    shared = {k: data[k] for k in ("watcher_serve_host",) if k in data}
    return ModelHostProfile.model_validate({"host": host, **shared, **hosts[host]})


def prepush_row(
    host: str, prepush: ModelProfilePrepush, table: ModelProfilePrepushTable
) -> str:
    """One tab-separated pre-push host table row, in the existing table's column order."""
    cells = [
        host,
        prepush.role,
        prepush.hostname,
        prepush.ssh_target,
        str(prepush.cores),
        prepush.uv_abs_path,
        prepush.uv_min_version,
        prepush.workroot,
        prepush.slot_mode,
        str(table.slots),
        prepush.repos_denied,
        prepush.mode,
        *table.extra_columns,
        table.note,
    ]
    return "\t".join(cells)


def liveness_row(host: str, unit: ModelProfileUnit) -> dict[str, object]:
    """One automation-liveness overlay process entry, in the overlay's shape."""
    row: dict[str, object] = {
        "process_id": f"{host}/{unit.name}",
        "owner_repo": unit.owner_repo,
        "host": host,
        "trigger": {"kind": unit.trigger_kind, "native_id": unit.native_id},
        "expected_interval_seconds": unit.expected_interval_seconds,
    }
    if unit.max_runtime_seconds is not None:
        row["max_runtime_seconds"] = unit.max_runtime_seconds
    if unit.max_silence_seconds is not None:
        row["max_silence_seconds"] = unit.max_silence_seconds
    evidence: dict[str, str] = {
        "source": unit.evidence.source,
        "locator": unit.evidence.locator,
    }
    if unit.evidence.completion_record:
        evidence["completion_record"] = unit.evidence.completion_record
    row.update(
        {
            "alarm_deadline_seconds": unit.alarm_deadline_seconds,
            "emitter": "observer",
            "run_record": unit.run_record,
            "evidence": evidence,
            "real_work": unit.real_work,
            "demand": "none",
            "positive_control": {
                "kind": "class_drill",
                "ref": f"class-drill/{unit.trigger_kind}",
            },
            "state": unit.state,
        }
    )
    return row


def liveness_rows_text(profile: ModelHostProfile) -> str:
    """The text a host's liveness rows target holds."""
    rows = (
        [liveness_row(profile.host, u) for u in profile.liveness.units]
        if profile.liveness
        else []
    )
    return yaml.safe_dump(rows, sort_keys=False)


def prepush_target_files(profile: ModelHostProfile) -> dict[str, str]:
    """Resolved target path -> row line, for every pre-push table the host has a row in."""
    if profile.prepush is None:
        return {}
    base = profile.resolve(profile.prepush.rows_target).rstrip("/")
    return {
        f"{base}/{t.file}": prepush_row(profile.host, profile.prepush, t)
        for t in profile.prepush.tables
    }


def declared_units(profile: ModelHostProfile) -> tuple[str, ...]:
    """Every systemd unit the profile declares, sorted; a serve host also declares the watcher reader twins."""
    units = profile.liveness.units if profile.liveness else ()
    found = {u.native_id for u in units if u.trigger_kind.startswith("systemd")}
    declared = found | set(profile.systemd_units)
    if WATCHER_SERVE_UNIT in declared:
        declared |= {
            f"{label}.{kind}"
            for label in WATCHER_READER_TWIN_LABELS
            for kind in ("service", "timer")
        }
    if carries_state_sync(profile):
        declared |= {
            f"{WATCHER_STATE_SYNC_LABEL}.{kind}" for kind in ("service", "timer")
        }
    return tuple(sorted(declared))


class HandlerHostProfileCompute:
    def handle(self, request: ModelHostProfileDeriveRequest) -> ModelHostProfileDerived:
        profile = request.profile
        clones = tuple(
            ModelDerivedClone(repo=c.repo, ref=c.ref, path=profile.resolve(c.path))
            for c in profile.clones
        )
        clone_rows = tuple(
            ModelDerivedClone(repo=c.repo, ref=c.ref, path=c.path)
            for c in profile.clones
            if c.lab_run_row
        )
        venvs = tuple(
            ModelDerivedVenv(
                clone_path=profile.resolve(c.path),
                venv_path=f"{profile.resolve(c.path).rstrip('/')}/{VENV_DIRNAME}",
                python=profile.python,
            )
            for c in profile.clones
            if c.venv
        )
        prepush = profile.prepush
        prepush_rows = (
            tuple(
                ModelDerivedPrepushRow(
                    file=t.file,
                    target=f"{profile.resolve(prepush.rows_target).rstrip('/')}/{t.file}",
                    line=prepush_row(profile.host, prepush, t),
                )
                for t in prepush.tables
            )
            if prepush
            else ()
        )
        units = profile.liveness.units if profile.liveness else ()
        return ModelHostProfileDerived(
            host=profile.host,
            clone_rows=clone_rows,
            clones=clones,
            venvs=venvs,
            prepush_rows=prepush_rows,
            prepush_workroot=profile.prepush.workroot if profile.prepush else None,
            liveness_rows=tuple(liveness_row(profile.host, u) for u in units),
            liveness_rows_target=(
                profile.resolve(profile.liveness.rows_target)
                if profile.liveness
                else None
            ),
            liveness_rows_text=liveness_rows_text(profile),
            liveness_native_ids=tuple(u.native_id for u in units),
            systemd_units=declared_units(profile),
        )
