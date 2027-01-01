# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-brief check's key is filled from the secret store, never from a file or the unit (OMN-24239).

The seam is store entry -> the node's overlay -> the preparer's environment -> the ticket-text read of ``lane_brief.py``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr, ValidationError

from omnimarket.handlers.handler_host_profile import parse_host_profile
from omnimarket.handlers.handler_host_shell import HandlerHostShell
from omnimarket.models.model_host_profile import (
    ModelHostDriftCheckRequest,
    ModelHostProfile,
)
from omnimarket.nodes.node_host_drift_check_effect import runtime_host_drift_check
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
    LaneBriefPreparer,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.store_environment import (
    StoreEnvironmentFiller,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
    render_brief,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelDriftOwnerOverlay,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.protocols import (
    BriefEnvironmentAbsentError,
    DriftStateUnreadableError,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.runtime_host_drift_owner_dispatch import (
    build_handler,
    main,
)

from .support import NODE, item, overlay

pytestmark = pytest.mark.unit

ENV = "EXAMPLE_LINEAR_KEY"
FOLDER = "/example/lane-env"
PLANTED = "planted-store-value-1"
CAUSE = "host-drift:h-example:env-file:host-env"

# A stand-in for lane_brief.py whose ticket-text read needs the key in its environment, as the real read needs the Linear key.
LANE_BRIEF = f"""
import os, sys
args = sys.argv[1:]
sub = next(a for a in args if a in ("ticket-text", "constraints", "check"))
if sub == "ticket-text":
    if not os.environ.get("{ENV}"):
        print("ticket-text read needs the Linear key", file=sys.stderr)
        sys.exit(1)
    print("ticket-text: OMN-1 host drift")
elif sub == "constraints":
    print("## 3a. Constraints")
"""
RULES = "print('# Standing rules for every dispatched lane')"


class FakeStore:
    """The store seam: values by entry name, every read recorded, optionally a read that fails with the value in its text."""

    def __init__(self, values: dict[str, str] | None = None, *, fail: bool = False):
        self.values = values or {}
        self.fail = fail
        self.reads: list[tuple[str, str]] = []

    async def read(self, folder: str, name: str) -> SecretStr | None:
        self.reads.append((folder, name))
        if self.fail:
            raise RuntimeError(f"store refused {PLANTED}")
        value = self.values.get(name)
        return SecretStr(value) if value is not None else None


def _filler(store: FakeStore) -> StoreEnvironmentFiller:
    return StoreEnvironmentFiller(overlay().brief_environment, store)


def test_a_name_the_unit_lacks_is_filled_from_the_store_in_a_copy_only() -> None:
    environ = {"HOME": "/example/home"}
    filled = _filler(FakeStore({ENV: PLANTED})).fill(environ)
    assert filled[ENV] == PLANTED
    assert filled["HOME"] == "/example/home"
    assert ENV not in environ
    assert ENV not in os.environ


def test_a_name_the_unit_holds_is_kept_and_the_store_is_not_asked() -> None:
    store = FakeStore({ENV: PLANTED})
    filled = _filler(store).fill({ENV: "from-the-unit"})
    assert filled[ENV] == "from-the-unit"
    assert store.reads == []


def test_the_store_is_asked_for_the_overlays_folder_and_entry() -> None:
    store = FakeStore({ENV: PLANTED})
    _filler(store).fill({})
    assert store.reads == [(FOLDER, ENV)]


def test_an_entry_the_store_lacks_is_refused_naming_the_name_and_folder() -> None:
    with pytest.raises(BriefEnvironmentAbsentError) as refused:
        _filler(FakeStore({})).fill({})
    assert ENV in str(refused.value)
    assert FOLDER in str(refused.value)
    assert "absent" in str(refused.value)


def test_a_blank_entry_is_refused_like_an_absent_one() -> None:
    with pytest.raises(BriefEnvironmentAbsentError):
        _filler(FakeStore({ENV: "  "})).fill({})


def test_a_failing_store_read_is_refused_naming_the_error_class_and_never_its_text() -> (
    None
):
    with pytest.raises(BriefEnvironmentAbsentError) as refused:
        _filler(FakeStore({ENV: PLANTED}, fail=True)).fill({})
    assert "RuntimeError" in str(refused.value)
    assert PLANTED not in str(refused.value)


def _plugin(tmp_path: Path) -> Path:
    root = tmp_path / "plugin"
    (root / "skills/lane-brief/scripts").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "skills/lane-brief/scripts/lane_brief.py").write_text(LANE_BRIEF)
    (root / "scripts/lane_rules_block.py").write_text(RULES)
    return root


def _prepare(tmp_path: Path, environ: dict[str, str]) -> tuple[bool, str]:
    preparer = LaneBriefPreparer(
        tmp_path / "briefs",
        _plugin(tmp_path),
        overlay().brief,
        model="sonnet",
        ticket="OMN-1",
        environ={**environ, "EXAMPLE_LEDGER_PATH": str(tmp_path / "ledger.md")},
    )
    task = render_brief(
        item(),
        CAUSE,
        "host-drift-x-20261113T1000Z",
        "2026-11-13T16:00:00Z",
        overlay().brief.sections,
    )
    done = preparer.prepare(lane="host-drift-x", name="x-brief.md", text=task)
    return done.passed, done.detail


def test_seam_the_ticket_text_read_passes_with_the_filled_environment(
    tmp_path: Path,
) -> None:
    filled = _filler(FakeStore({ENV: PLANTED})).fill({})
    passed, detail = _prepare(tmp_path, filled)
    assert passed, detail
    text = (tmp_path / "briefs/x-brief.md").read_text(encoding="utf-8")
    assert "ticket-text: OMN-1 host drift" in text


def test_seam_failing_control_the_unfilled_environment_does_not_pass_the_ticket_text_read(
    tmp_path: Path,
) -> None:
    passed, detail = _prepare(tmp_path, {})
    assert not passed
    assert "ticket-text" in detail
    assert not (tmp_path / "briefs/x-brief.md").exists()


def _runtime(tmp_path: Path) -> tuple[ModelDriftOwnerOverlay, dict[str, str]]:
    runner = tmp_path / "plugin/skills/remote-lane/scripts/onex_remote_lane.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("")
    environ = {
        "EXAMPLE_REMOTE_LANE_RUNNER": str(runner),
        "EXAMPLE_LANE_CLAUDE_DIR": str(tmp_path / "lane-claude"),
        "EXAMPLE_LEDGER_PATH": str(tmp_path / "ledger.md"),
    }
    return overlay().model_copy(update={"backend": "runtime"}), environ


def test_the_runtime_backend_hands_the_preparer_the_filled_environment(
    tmp_path: Path,
) -> None:
    changed, environ = _runtime(tmp_path)
    handler = build_handler(
        changed,
        root=tmp_path,
        environ=environ,
        store=FakeStore({ENV: PLANTED}),
    )
    preparer = handler._briefs
    assert isinstance(preparer, LaneBriefPreparer)
    assert preparer._environ[ENV] == PLANTED
    assert ENV not in environ


def test_the_runtime_backend_with_no_store_entry_is_refused_before_any_item_is_read(
    tmp_path: Path,
) -> None:
    changed, environ = _runtime(tmp_path)
    with pytest.raises(BriefEnvironmentAbsentError) as refused:
        build_handler(changed, root=tmp_path, environ=environ, store=FakeStore({}))
    assert ENV in str(refused.value)


def test_the_inmemory_backend_never_reads_the_store(tmp_path: Path) -> None:
    store = FakeStore({})
    build_handler(overlay(), root=tmp_path, environ={}, store=store)
    assert store.reads == []


def test_a_pass_with_the_store_entry_absent_ends_unreadable_and_prints_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, environ = _runtime(tmp_path)
    data = yaml.safe_load((NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    data["backend"] = "runtime"
    root = tmp_path / "overlays/node_host_drift_owner_dispatch_effect"
    root.mkdir(parents=True)
    (root / "overlay.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "overlays"))
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_drift_owner_dispatch_effect.runtime_host_drift_owner_dispatch._default_store",
        lambda _overlay, _environ: FakeStore({}),
    )
    code = main(["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")])
    said = capsys.readouterr().out
    assert code == 3
    assert "UNREADABLE" in said
    assert ENV in said


@pytest.mark.parametrize("missing", ["secret_store", "brief_environment"])
def test_an_overlay_without_the_store_blocks_is_refused_and_names_the_key(
    missing: str,
) -> None:
    data = yaml.safe_load((NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    del data[missing]
    with pytest.raises(ValidationError) as refused:
        ModelDriftOwnerOverlay.model_validate(data)
    assert missing in str(refused.value)


def test_the_runtime_backend_of_an_overlay_naming_no_claude_dir_variable_builds_without_one(
    tmp_path: Path,
) -> None:
    changed, environ = _runtime(tmp_path)
    del environ["EXAMPLE_LANE_CLAUDE_DIR"]
    named = changed.dispatch.model_copy(update={"claude_dir_env": "", "plugins": ()})
    handler = build_handler(
        changed.model_copy(update={"dispatch": named}),
        root=tmp_path,
        environ=environ,
        store=FakeStore({ENV: PLANTED}),
    )
    assert handler._claude_dir == ""
    # failing control: the overlay that names the variable, with it unset, is refused
    with pytest.raises(DriftStateUnreadableError, match="EXAMPLE_LANE_CLAUDE_DIR"):
        build_handler(
            changed, root=tmp_path, environ=environ, store=FakeStore({ENV: PLANTED})
        )


# The watcher's environment (OMN-24239): a half installed package there stopped a watcher and nothing named it.


def _local_shell(profile: ModelHostProfile, script: str) -> str:
    """The measurement script on this machine, against the fake registry root; the real host is never read."""
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout


def _watcher_host(root: Path, **declared: str) -> ModelHostProfile:
    return ModelHostProfile.model_validate(
        {
            "host": "h-example",
            "registry_root": str(root),
            "python": "python3",
            "git_remote_template": "https://example.invalid/{repo}.git",
            "clones": [],
            **declared,
        }
    )


def _venv(root: Path, *records: tuple[str, ...]) -> Path:
    """A fake environment: an interpreter, and one install record per tuple (its name, then the files it has)."""
    venv = root / "market/.venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").touch(mode=0o755)
    site = venv / "lib/python3.12/site-packages"
    site.mkdir(parents=True)
    for name, *files in records:
        (site / name).mkdir()
        for file in files:
            (site / name / file).touch()
    return venv


def _findings(profile: ModelHostProfile) -> list[tuple[str, str]]:
    result = HandlerHostDriftCheck(HandlerHostShell(_local_shell)).handle(
        ModelHostDriftCheckRequest(profile=profile)
    )
    return [
        (f.kind.value, f.subject)
        for f in result.findings
        if f.kind.value in {"damaged_package", "missing_venv"}
    ]


def test_a_half_installed_package_in_the_watchers_environment_is_drift(
    tmp_path: Path,
) -> None:
    venv = _venv(
        tmp_path,
        ("whole-1.0.dist-info", "METADATA", "RECORD"),
        ("half-2.0.dist-info", "METADATA"),
        ("bare-3.0.dist-info",),
    )
    found = _findings(_watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv"))
    assert found == [
        ("damaged_package", f"{venv}: bare-3.0.dist-info lacks METADATA"),
        ("damaged_package", f"{venv}: bare-3.0.dist-info lacks RECORD"),
        ("damaged_package", f"{venv}: half-2.0.dist-info lacks RECORD"),
    ]


def test_a_whole_watcher_environment_is_not_drift(tmp_path: Path) -> None:
    _venv(tmp_path, ("whole-1.0.dist-info", "METADATA", "RECORD"))
    declared = _watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv")
    assert _findings(declared) == []


def test_a_declared_watcher_environment_with_no_interpreter_is_missing(
    tmp_path: Path,
) -> None:
    declared = _watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv")
    assert _findings(declared) == [("missing_venv", f"{tmp_path}/market/.venv")]


def test_a_host_that_names_no_watcher_environment_is_not_checked_for_one(
    tmp_path: Path,
) -> None:
    _venv(tmp_path, ("half-2.0.dist-info", "METADATA"))
    assert _findings(_watcher_host(tmp_path)) == []


def test_an_interpreter_that_cannot_be_executed_is_a_missing_venv(
    tmp_path: Path,
) -> None:
    venv = _venv(tmp_path)
    (venv / "bin/python").chmod(0o644)
    declared = _watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv")
    assert _findings(declared) == [("missing_venv", str(venv))]


def test_a_damaged_package_under_any_python_version_is_drift(tmp_path: Path) -> None:
    venv = _venv(tmp_path)
    (venv / "lib/python3.13/site-packages/half-2.0.dist-info").mkdir(parents=True)
    ((venv / "lib/python3.13/site-packages/half-2.0.dist-info") / "METADATA").touch()
    found = _findings(_watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv"))
    assert found == [("damaged_package", f"{venv}: half-2.0.dist-info lacks RECORD")]


def test_a_directory_does_not_count_as_metadata_or_record(tmp_path: Path) -> None:
    venv = _venv(tmp_path, ("hollow-1.0.dist-info",))
    record = venv / "lib/python3.12/site-packages/hollow-1.0.dist-info"
    (record / "METADATA").mkdir()
    (record / "RECORD").mkdir()
    found = _findings(_watcher_host(tmp_path, watcher_venv="$OMNI_HOME/market/.venv"))
    assert found == [
        ("damaged_package", f"{venv}: hollow-1.0.dist-info lacks METADATA"),
        ("damaged_package", f"{venv}: hollow-1.0.dist-info lacks RECORD"),
    ]


def test_a_watcher_environment_under_a_path_with_a_space_is_measured(
    tmp_path: Path,
) -> None:
    root = tmp_path / "registry root"
    venv = _venv(root, ("half-2.0.dist-info", "METADATA"))
    found = _findings(_watcher_host(root, watcher_venv="$OMNI_HOME/market/.venv"))
    assert found == [("damaged_package", f"{venv}: half-2.0.dist-info lacks RECORD")]


def test_damaged_packages_are_listed_in_a_stable_order(tmp_path: Path) -> None:
    def unordered(profile: ModelHostProfile, script: str) -> str:
        return "K\tzeta lacks RECORD\nK\talpha lacks RECORD\n"

    measured = HandlerHostShell(unordered).measure(_watcher_host(tmp_path))
    assert measured.damaged_packages == ("alpha lacks RECORD", "zeta lacks RECORD")


def test_a_watcher_environment_that_is_also_a_clones_venv_is_missing_once(
    tmp_path: Path,
) -> None:
    declared = _watcher_host(
        tmp_path,
        clones=[
            {
                "repo": "example/market",
                "ref": "main",
                "path": "$OMNI_HOME/market",
                "venv": True,
            }
        ],
        watcher_venv="$OMNI_HOME/market/.venv",
    )
    assert _findings(declared) == [("missing_venv", f"{tmp_path}/market/.venv")]


def _profiles_file(root: Path) -> Path:
    """A profiles file for one host; the unit prefix matches no unit of the machine that runs the test."""
    path = root / "profiles.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "hosts": {
                    "h-example": {
                        "registry_root": str(root),
                        "python": "python3",
                        "git_remote_template": "https://example.invalid/{repo}.git",
                        "unit_prefix": "zz-no-such-unit-",
                        "watcher_venv": "$OMNI_HOME/market/.venv",
                        "clones": [],
                    }
                }
            }
        )
    )
    return path


def test_the_profiles_loader_keeps_the_declared_watcher_environment(
    tmp_path: Path,
) -> None:
    profile = parse_host_profile(_profiles_file(tmp_path).read_text(), "h-example")
    assert profile.watcher_venv == "$OMNI_HOME/market/.venv"


@pytest.mark.parametrize(
    ("files", "code", "lines"),
    [
        (
            ("METADATA",),
            1,
            [
                "DRIFT h-example damaged_package {venv}: half-2.0.dist-info lacks RECORD",
                "VERDICT h-example: DRIFTED findings=1",
            ],
        ),
        (("METADATA", "RECORD"), 0, ["VERDICT h-example: IN_SYNC findings=0"]),
    ],
)
def test_the_check_command_judges_the_declared_watcher_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    files: tuple[str, ...],
    code: int,
    lines: list[str],
) -> None:
    venv = _venv(tmp_path, ("half-2.0.dist-info", *files))
    # A systemctl that lists no unit, so the verdict does not depend on the test machine's service manager.
    (tmp_path / "stubs").mkdir()
    (tmp_path / "stubs/systemctl").write_text("#!/bin/sh\nexit 0\n")
    (tmp_path / "stubs/systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/stubs{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(
        runtime_host_drift_check,
        "HandlerHostShell",
        lambda: HandlerHostShell(_local_shell),
    )
    profiles = _profiles_file(tmp_path)
    argv = ["--host", "h-example", "--profiles", str(profiles), "--local"]
    assert runtime_host_drift_check.main(argv) == code
    assert capsys.readouterr().out.splitlines() == [
        line.format(venv=venv) for line in lines
    ]
