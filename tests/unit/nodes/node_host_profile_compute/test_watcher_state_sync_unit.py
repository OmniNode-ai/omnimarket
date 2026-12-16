# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Watcher state-sync units are derived for non-serve hosts and checked by drift."""

from pathlib import Path

from omnimarket.handlers.handler_host_profile import (
    HandlerHostProfileCompute,
    parse_host_profile,
    prepush_target_files,
)
from omnimarket.models.model_host_profile import (
    EnumDriftKind,
    ModelHostDriftCheckRequest,
    ModelHostDriftCheckResult,
    ModelHostMeasurement,
    ModelHostProfile,
    ModelHostProfileDerived,
    ModelHostProfileDeriveRequest,
)
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

EXAMPLE_PROFILES = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_host_profile_compute/host_profiles.example.yaml"
)

SERVE_UNIT = "onex-pr-watcher-serve.service"
STATE_SYNC_UNITS = (
    "onex-pr-watcher-state-sync.service",
    "onex-pr-watcher-state-sync.timer",
)


def load_host(host: str) -> ModelHostProfile:
    return parse_host_profile(EXAMPLE_PROFILES.read_text(), host)


def derive(profile: ModelHostProfile) -> ModelHostProfileDerived:
    return HandlerHostProfileCompute().handle(
        ModelHostProfileDeriveRequest(profile=profile)
    )


class FakeMeasurement:
    def __init__(self, seen: ModelHostMeasurement) -> None:
        self.seen = seen

    def measure(self, profile: ModelHostProfile) -> ModelHostMeasurement:
        return self.seen


def matching(profile: ModelHostProfile) -> ModelHostMeasurement:
    derived = derive(profile)
    registry = profile.registry_root
    return ModelHostMeasurement(
        host=profile.host,
        git_dirs_in_registry=tuple(
            c.path.removeprefix(f"{registry}/")
            for c in derived.clones
            if c.path.startswith(f"{registry}/")
            and c.path.count("/") == registry.count("/") + 1
        ),
        present_clone_paths=tuple(c.path for c in derived.clones),
        present_venvs=tuple(v.venv_path for v in derived.venvs),
        workroot_present=True,
        prepush_rows={t: (line,) for t, line in prepush_target_files(profile).items()},
        liveness_native_ids=tuple(
            u.native_id for u in (profile.liveness.units if profile.liveness else ())
        ),
        units=derived.systemd_units,
    )


def check(
    profile: ModelHostProfile, seen: ModelHostMeasurement
) -> ModelHostDriftCheckResult:
    return HandlerHostDriftCheck(FakeMeasurement(seen)).handle(
        ModelHostDriftCheckRequest(profile=profile)
    )


# ---------------------------------------------------------------------------
# 1. ModelHostProfile gains watcher_serve_host field
# ---------------------------------------------------------------------------


def test_model_host_profile_has_watcher_serve_host_field() -> None:
    profile = load_host("host-b")
    assert hasattr(profile, "watcher_serve_host")
    assert profile.watcher_serve_host is None


# ---------------------------------------------------------------------------
# 2. declared_units: watcher_serve_host set + no serve unit → state-sync units
# ---------------------------------------------------------------------------


def test_non_serve_host_with_watcher_serve_host_derives_state_sync_units() -> None:
    profile = load_host("host-b").model_copy(update={"watcher_serve_host": "host-a"})
    derived = derive(profile)
    for unit in STATE_SYNC_UNITS:
        assert unit in derived.systemd_units, f"missing derived unit {unit}"


def test_serve_host_does_not_derive_state_sync_units() -> None:
    profile = load_host("host-a").model_copy(
        update={
            "watcher_serve_host": "host-a",
            "systemd_units": (*load_host("host-a").systemd_units, SERVE_UNIT),
        }
    )
    derived = derive(profile)
    for unit in STATE_SYNC_UNITS:
        assert unit not in derived.systemd_units, f"unexpected derived unit {unit}"


def test_host_without_watcher_serve_host_does_not_derive_state_sync_units() -> None:
    profile = load_host("host-b")
    derived = derive(profile)
    for unit in STATE_SYNC_UNITS:
        assert unit not in derived.systemd_units, f"unexpected derived unit {unit}"


# ---------------------------------------------------------------------------
# 3. Drift check: missing state-sync units, stale watcher state
# ---------------------------------------------------------------------------


def test_missing_state_sync_units_yields_missing_unit_findings() -> None:
    profile = load_host("host-b").model_copy(update={"watcher_serve_host": "host-a"})
    seen = matching(profile)
    stripped = seen.model_copy(
        update={"units": tuple(u for u in seen.units if u not in STATE_SYNC_UNITS)}
    )
    result = check(profile, stripped)
    assert not result.ok
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    for unit in STATE_SYNC_UNITS:
        assert (EnumDriftKind.MISSING_UNIT, unit) in finding_pairs, (
            f"expected MISSING_UNIT finding for {unit}"
        )


def test_stale_watcher_state_age_181_yields_finding() -> None:
    profile = load_host("host-b").model_copy(update={"watcher_serve_host": "host-a"})
    seen = matching(profile).model_copy(update={"watcher_state_age_seconds": 181})
    result = check(profile, seen)
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    assert (EnumDriftKind.STALE_WATCHER_STATE, "pr-watcher-state-sync") in finding_pairs


def test_watcher_state_age_180_yields_no_stale_finding() -> None:
    profile = load_host("host-b").model_copy(update={"watcher_serve_host": "host-a"})
    seen = matching(profile).model_copy(update={"watcher_state_age_seconds": 180})
    result = check(profile, seen)
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    assert (
        EnumDriftKind.STALE_WATCHER_STATE,
        "pr-watcher-state-sync",
    ) not in finding_pairs


def test_watcher_state_age_none_yields_stale_finding() -> None:
    profile = load_host("host-b").model_copy(update={"watcher_serve_host": "host-a"})
    seen = matching(profile).model_copy(update={"watcher_state_age_seconds": None})
    result = check(profile, seen)
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    assert (EnumDriftKind.STALE_WATCHER_STATE, "pr-watcher-state-sync") in finding_pairs


def test_serve_host_never_yields_stale_watcher_state() -> None:
    profile = load_host("host-a").model_copy(
        update={
            "watcher_serve_host": "host-a",
            "systemd_units": (*load_host("host-a").systemd_units, SERVE_UNIT),
        }
    )
    seen = matching(profile).model_copy(update={"watcher_state_age_seconds": 999})
    result = check(profile, seen)
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    assert (
        EnumDriftKind.STALE_WATCHER_STATE,
        "pr-watcher-state-sync",
    ) not in finding_pairs


# ---------------------------------------------------------------------------
# 4. load_units() contains pr-watcher-state-sync entry
# ---------------------------------------------------------------------------


def test_load_units_contains_pr_watcher_state_sync() -> None:
    units = load_units()
    assert "pr-watcher-state-sync" in units, (
        "missing pr-watcher-state-sync in registry units"
    )
    entry = units["pr-watcher-state-sync"]
    assert entry["kind"] == "watcher_state_sync"
    assert entry["platform"] == "systemd"
    assert entry["label"] == "onex-pr-watcher-state-sync"
    assert entry["schedule"]["start_interval"] == 60
    assert entry["rsync_args"] == ["-a", "--update"]
