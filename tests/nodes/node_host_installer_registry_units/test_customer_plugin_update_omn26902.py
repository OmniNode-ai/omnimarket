# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared hourly unit moves the customer plugin entry to the marketplace's declared version (OMN-26902).

The marketplace here is a real git repository whose default branch is not the one a reader might
assume: ``trunk`` declares 0.4.1 while ``release`` declares 0.4.0. The installed record holds 0.3.3.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    make_checkout,
    request,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units_systemd import (
    Recorder,
)

pytestmark = pytest.mark.unit

UNIT = "customer-plugin-update-systemd"
MODULE = (
    "omnimarket.nodes.node_host_drift_plugin_sync_effect.runtime_customer_plugin_tick"
)
ENTRY = "src/omnimarket/nodes/node_host_drift_plugin_sync_effect/runtime_customer_plugin_tick.py"
NAME = "onex@omninode-tools"
SUBDIR = "plugins/onex-delegate"
HANDLERS = "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def publish(repo: Path, version: str, *, manifest_name: str = "onex") -> str:
    """Commit one marketplace state: the entry declares ``version`` and the plugin tree carries it."""
    marketplace = repo / ".claude-plugin/marketplace.json"
    marketplace.parent.mkdir(parents=True, exist_ok=True)
    marketplace.write_text(
        json.dumps(
            {
                "name": "omninode-tools",
                "plugins": [
                    {"name": "onex", "version": version, "source": f"./{SUBDIR}"}
                ],
            }
        )
    )
    manifest = repo / SUBDIR / ".claude-plugin/plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"name": manifest_name, "version": version}))
    (repo / SUBDIR / "skill.md").write_text(f"{manifest_name} {version}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", version)
    return git(repo, "rev-parse", "HEAD")


class Fixture:
    def __init__(self, tmp: Path) -> None:
        self.remote = tmp / "remote"
        self.remote.mkdir()
        git(self.remote, "init", "-q", "-b", "trunk")
        self.old = publish(self.remote, "0.3.3")
        self.home = tmp / "home"
        self.cache = self.home / ".claude/plugins/cache/omninode-tools/onex/0.3.3"
        shutil.copytree(self.remote / SUBDIR, self.cache)
        self.registry = self.home / ".claude/plugins/installed_plugins.json"
        self.registry.write_text(
            json.dumps(
                {
                    "version": 2,
                    "plugins": {
                        NAME: [
                            {
                                "scope": "user",
                                "installPath": str(self.cache),
                                "version": "0.3.3",
                                "gitCommitSha": self.old,
                            }
                        ]
                    },
                }
            )
        )
        self.registry_root = tmp / "registry_root"
        self.registry_root.mkdir()
        self.state = tmp / "state"

    def clone(self) -> None:
        subprocess.run(
            [
                "git",
                "clone",
                "-q",
                str(self.remote),
                str(self.registry_root / "omniclaude"),
            ],
            env=scrub_git_location_env(os.environ),
            check=True,
        )

    def tick(self) -> int:
        from omnimarket.nodes.node_host_drift_plugin_sync_effect import (
            runtime_customer_plugin_tick as tick,
        )

        return tick.main(
            ["--omni-home", str(self.registry_root), "--state-dir", str(self.state)]
        )

    def entry(self) -> dict[str, str]:
        record = json.loads(self.registry.read_text())
        found: dict[str, str] = record["plugins"][NAME][0]
        return found

    def last_run(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads((self.state / "last-run.json").read_text())
        return found


@pytest.fixture
def fx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fixture:
    built = Fixture(tmp_path)
    monkeypatch.setenv("HOME", str(built.home))
    return built


def test_the_entry_moves_to_the_version_the_default_branch_declares(
    fx: Fixture,
) -> None:
    git(fx.remote, "checkout", "-q", "-b", "release")
    publish(fx.remote, "0.4.0")
    git(fx.remote, "checkout", "-q", "trunk")
    publish(fx.remote, "0.4.1")
    fx.clone()
    # merged after the clone: the tick itself has to fetch it
    tip = publish(fx.remote, "0.4.2")

    assert fx.tick() == 0

    entry = fx.entry()
    assert (entry["version"], entry["gitCommitSha"]) == ("0.4.2", tip)
    assert Path(entry["installPath"]).name == "0.4.2"
    assert (Path(entry["installPath"]) / "skill.md").read_text() == "onex 0.4.2\n"
    last = fx.last_run()
    assert (last["declared_version"], last["ref"]) == ("0.4.2", "trunk")
    assert last["result"]["outcome"] == "APPLIED"


def test_a_tree_that_fails_the_staged_check_leaves_the_entry_as_it_was(
    fx: Fixture,
) -> None:
    publish(fx.remote, "0.4.0", manifest_name="another-plugin")
    fx.clone()
    before = fx.registry.read_text()

    assert fx.tick() == 1

    assert fx.registry.read_text() == before
    assert (fx.cache / "skill.md").read_text() == "onex 0.3.3\n"
    assert fx.last_run()["result"]["outcome"] == "FAILED"


def test_a_missing_registry_clone_is_indeterminate_and_changes_nothing(
    fx: Fixture,
) -> None:
    before = fx.registry.read_text()

    assert fx.tick() == 3

    assert fx.registry.read_text() == before
    assert "indeterminate" in fx.last_run()


def test_the_unit_is_declared_hourly_on_linux() -> None:
    unit = load_units()[UNIT]
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["schedule"]["run_timeout_s"] < 3600
    assert (unit["module"], unit["entry_file"]) == (MODULE, ENTRY)


def test_install_renders_the_timer_and_the_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_checkout(tmp_path / "omni" / "omnimarket", entry=ENTRY)
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=ENTRY)
    monkeypatch.setattr(
        f"{HANDLERS}.interpreter_present", lambda path: path == "/usr/bin/python3.12"
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )

    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
        )
    )

    assert result.status == "success", result.stderr
    assert f'"-m" "{MODULE}"' in result.rendered
    assert "OnUnitActiveSec=3600" in result.rendered
