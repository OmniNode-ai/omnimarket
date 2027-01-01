# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare a host's measured state to its profile; anything undeclared or missing is drift."""

from datetime import UTC, datetime, timedelta

from omnimarket.handlers.handler_host_profile import (
    WATCHER_STATE_MAX_AGE_S,
    WATCHER_STATE_SYNC_SUBJECT,
    HandlerHostProfileCompute,
    carries_state_sync,
    liveness_row,
    prepush_target_files,
)
from omnimarket.handlers.handler_host_shell import (
    UNIT_INVENTORY_UNAVAILABLE,
    HandlerHostShell,
)
from omnimarket.models.model_host_profile import (
    EnumDriftKind,
    ModelDriftFinding,
    ModelHostDriftCheckRequest,
    ModelHostDriftCheckResult,
    ModelHostProfileDeriveRequest,
)
from omnimarket.protocols.protocol_host_ports import ProtocolHostMeasurement

SESSION_MIN_AGE = timedelta(minutes=15)
SESSION_FIX = "restart the session or run /reload-plugins"
STAMP = "%Y-%m-%dT%H:%M:%SZ"


class HandlerHostDriftCheck:
    def __init__(self, measurement: ProtocolHostMeasurement | None = None) -> None:
        self._measurement = (
            measurement if measurement is not None else HandlerHostShell()
        )

    def handle(self, request: ModelHostDriftCheckRequest) -> ModelHostDriftCheckResult:
        profile = request.profile
        derived = HandlerHostProfileCompute().handle(
            ModelHostProfileDeriveRequest(profile=profile)
        )
        seen = self._measurement.measure(profile)
        findings = [
            ModelDriftFinding(kind=EnumDriftKind.MEASUREMENT_UNAVAILABLE, subject=error)
            for error in seen.errors
        ]
        if seen.host != profile.host:
            raise ValueError("measurement host does not match the requested profile")

        registry = profile.registry_root.rstrip("/")
        declared_names = {
            c.path.removeprefix(f"{registry}/")
            for c in derived.clones
            if c.path.startswith(f"{registry}/")
            and "/" not in c.path.removeprefix(f"{registry}/")
        }
        for name in sorted(set(seen.git_dirs_in_registry) - declared_names):
            findings.append(
                ModelDriftFinding(kind=EnumDriftKind.UNDECLARED_CLONE, subject=name)
            )
        for clone in derived.clones:
            if clone.path not in seen.present_clone_paths:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.MISSING_CLONE, subject=clone.path
                    )
                )
        for venv in derived.venvs:
            if venv.venv_path not in seen.present_venvs:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.MISSING_VENV, subject=venv.venv_path
                    )
                )
        if profile.watcher_venv is not None:
            watcher_venv = profile.resolve(profile.watcher_venv)
            declared_above = {v.venv_path for v in derived.venvs}
            if (
                watcher_venv not in seen.present_venvs
                and watcher_venv not in declared_above
            ):
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.MISSING_VENV, subject=watcher_venv
                    )
                )
        findings.extend(
            ModelDriftFinding(kind=EnumDriftKind.DAMAGED_PACKAGE, subject=line)
            for line in seen.damaged_packages
        )
        if derived.prepush_workroot is not None and not seen.workroot_present:
            findings.append(
                ModelDriftFinding(
                    kind=EnumDriftKind.MISSING_WORKROOT,
                    subject=derived.prepush_workroot,
                )
            )
        for target, line in prepush_target_files(profile).items():
            if line not in seen.prepush_rows.get(target, ()):
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.MISSING_PREPUSH_ROW, subject=target
                    )
                )
        for unit in profile.liveness.units if profile.liveness else ():
            if unit.native_id not in seen.liveness_native_ids:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.MISSING_LIVENESS_ROW,
                        subject=str(liveness_row(profile.host, unit)["process_id"]),
                    )
                )
        overlay = profile.overlay_clone
        if overlay is not None:
            if not seen.overlay_clone_measured:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.OVERLAY_CLONE_UNMEASURED,
                        subject=overlay.path,
                    )
                )
            if seen.overlay_clone_behind:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.OVERLAY_CLONE_BEHIND,
                        subject=f"{overlay.path}:{seen.overlay_clone_behind}",
                    )
                )
            if seen.overlay_clone_dirty:
                findings.append(
                    ModelDriftFinding(
                        kind=EnumDriftKind.OVERLAY_CLONE_DIRTY, subject=overlay.path
                    )
                )
        changed = seen.plugin_hooks_changed_at
        if changed is not None:
            now = request.now if request.now is not None else datetime.now(UTC)
            # A session takes its hook set at start: one older than the bound that began before
            # the tree's hooks changed never loads them (OMN-23275).
            for session in sorted(seen.claude_sessions, key=lambda x: x.pid):
                if (
                    now - session.started_at > SESSION_MIN_AGE
                    and session.started_at < changed
                ):
                    findings.append(
                        ModelDriftFinding(
                            kind=EnumDriftKind.SESSION_HOOKS_STALE,
                            subject=(
                                f"{session.pid} started {session.started_at.strftime(STAMP)}, "
                                f"plugin tree changed {changed.strftime(STAMP)}: {SESSION_FIX}"
                            ),
                        )
                    )
        if carries_state_sync(profile) and (
            seen.watcher_state_age_seconds is None
            or seen.watcher_state_age_seconds > WATCHER_STATE_MAX_AGE_S
        ):
            findings.append(
                ModelDriftFinding(
                    kind=EnumDriftKind.STALE_WATCHER_STATE,
                    subject=WATCHER_STATE_SYNC_SUBJECT,
                )
            )
        for limit in profile.limit_units:
            live = seen.live_limits.get(limit.unit, {})
            for name, value in sorted(seen.declared_limits.get(limit.unit, {}).items()):
                if live.get(name) != value:
                    findings.append(
                        ModelDriftFinding(
                            kind=EnumDriftKind.UNIT_LIMIT_DIFFERS,
                            subject=f"{limit.unit} {name}: live {live.get(name, 'unread')}, declared {value}",
                        )
                    )
        declared_units = set(derived.systemd_units)
        if not any(error.endswith(UNIT_INVENTORY_UNAVAILABLE) for error in seen.errors):
            for name in derived.systemd_units:
                if name not in seen.units:
                    findings.append(
                        ModelDriftFinding(kind=EnumDriftKind.MISSING_UNIT, subject=name)
                    )
        for name in sorted(set(seen.units) - declared_units):
            findings.append(
                ModelDriftFinding(kind=EnumDriftKind.UNDECLARED_UNIT, subject=name)
            )

        return ModelHostDriftCheckResult(
            host=profile.host,
            ok=not findings,
            findings=tuple(findings),
            measurement=seen,
        )
