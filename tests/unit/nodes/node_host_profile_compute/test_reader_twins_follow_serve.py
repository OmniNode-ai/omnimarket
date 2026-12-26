# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reader-twin systemd units are derived for serve-capable hosts and checked by drift."""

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
TWIN_LABELS = (
    "onex-job-log-filler",
    "onex-review-gate-context-probe",
    "onex-landing-join-j8",
    "onex-landing-ready-limit",
)
TWIN_UNITS = tuple(
    unit for label in TWIN_LABELS for unit in (f"{label}.service", f"{label}.timer")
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


def test_serve_profile_derives_the_reader_twins() -> None:
    profile = load_host("host-a").model_copy(update={"systemd_units": (SERVE_UNIT,)})
    derived = derive(profile)
    for unit in TWIN_UNITS:
        assert unit in derived.systemd_units, f"missing derived unit {unit}"


def test_non_serve_profile_derives_no_twin() -> None:
    profile = load_host("host-b")
    derived = derive(profile)
    for unit in TWIN_UNITS:
        assert unit not in derived.systemd_units, f"unexpected derived unit {unit}"


def test_serve_host_missing_twins_fails_drift() -> None:
    profile = load_host("host-a").model_copy(update={"systemd_units": (SERVE_UNIT,)})
    seen = matching(profile)
    stripped = seen.model_copy(
        update={"units": tuple(u for u in seen.units if u not in TWIN_UNITS)}
    )
    result = check(profile, stripped)
    assert not result.ok
    finding_pairs = {(f.kind, f.subject) for f in result.findings}
    for unit in TWIN_UNITS:
        assert (EnumDriftKind.MISSING_UNIT, unit) in finding_pairs, (
            f"expected MISSING_UNIT finding for {unit}"
        )


def test_twin_labels_match_registry_units() -> None:
    serve_labels = {
        u["label"]
        for u in load_units().values()
        if u.get("exec_condition_active_unit") == SERVE_UNIT
        or u.get("exec_condition_state_writer")
    }
    assert serve_labels == set(TWIN_LABELS)
