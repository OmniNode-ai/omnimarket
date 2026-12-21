# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pod writes the Claude configuration the remote-lane runner reads, from the image's plugin tree (OMN-28006).

Every test runs ``main``, the prepare step's own entry, over a stand-in for the image's plugin repository tree and pins file.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lane_fill_tick_effect.runtime_place_claude_config import (
    main,
)

pytestmark = pytest.mark.unit

PIN = "ccc13df98c226495f3ecfd229bb969105ce6acc0"
MARKET = "vendor-internal"
REPO = "Vendor/plugin-repo"
ORIGIN = f"https://github.com/{REPO}.git"
T0 = datetime(2026, 12, 21, 5, 30, tzinfo=UTC)


def _tree(root: Path, *, name: str = MARKET) -> Path:
    source = root / "image-tree"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps(
            {
                "name": name,
                "plugins": [
                    {"name": "omni", "source": "./plugins/omni"},
                    {"name": "extras", "source": "./plugins/extras"},
                    {"name": "remote", "source": {"source": "github"}},
                ],
            }
        )
    )
    for plugin, version in (("omni", "0.4.584"), ("extras", "0.1.53")):
        (source / "plugins" / plugin / ".claude-plugin").mkdir(parents=True)
        (source / "plugins" / plugin / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": plugin, "version": version})
        )
    (source / "src").mkdir()
    (source / "src" / "unrelated.py").write_text("x = 1\n")
    return source


def _pins(root: Path, value: object = PIN) -> Path:
    pins = root / "pins.json"
    pins.write_text(json.dumps({"omniclaude_internal": value}))
    return pins


def _run(root: Path, source: Path, pins: Path, *plugins: str) -> tuple[int, Path]:
    claude = root / "home" / ".claude"
    code = main(
        [
            "--marketplace-source",
            str(source),
            "--marketplace",
            MARKET,
            "--repository",
            REPO,
            "--origin-url",
            ORIGIN,
            "--pins",
            str(pins),
            "--pins-key",
            "omniclaude_internal",
            *[arg for plugin in plugins for arg in ("--plugin", plugin)],
            "--claude-dir",
            str(claude),
        ],
        now=T0,
    )
    return code, claude


def _git(checkout: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def test_places_the_four_files_the_runner_reads(tmp_path: Path) -> None:
    code, claude = _run(tmp_path, _tree(tmp_path), _pins(tmp_path), "omni", "extras")

    assert code == 0
    settings = json.loads((claude / "settings.json").read_text())
    assert settings == {
        "enabledPlugins": {f"omni@{MARKET}": True, f"extras@{MARKET}": True}
    }
    markets = json.loads((claude / "plugins" / "known_marketplaces.json").read_text())
    checkout = claude / "plugins" / "marketplaces" / MARKET
    assert markets[MARKET]["installLocation"] == str(checkout)
    assert markets[MARKET]["source"] == {"source": "github", "repo": REPO}


def test_install_record_names_the_pinned_commit_and_version(tmp_path: Path) -> None:
    _, claude = _run(tmp_path, _tree(tmp_path), _pins(tmp_path), "omni", "extras")

    record = json.loads((claude / "plugins" / "installed_plugins.json").read_text())
    entry = record["plugins"][f"omni@{MARKET}"][0]
    assert entry["gitCommitSha"] == PIN
    assert entry["scope"] == "user"
    assert entry["version"] == "0.4.584"
    assert record["plugins"][f"extras@{MARKET}"][0]["version"] == "0.1.53"


def test_the_marketplace_is_a_clean_git_checkout_of_the_github_repository(
    tmp_path: Path,
) -> None:
    _, claude = _run(tmp_path, _tree(tmp_path), _pins(tmp_path), "omni")
    checkout = claude / "plugins" / "marketplaces" / MARKET

    assert _git(checkout, "remote", "get-url", "origin") == ORIGIN
    assert len(_git(checkout, "rev-parse", "HEAD")) == 40
    assert _git(checkout, "status", "--porcelain") == ""
    assert _git(checkout, "rev-parse", "--show-toplevel") == str(checkout.resolve())
    assert (checkout / "plugins" / "omni").is_dir()
    assert not (checkout / "src").exists()


def test_a_second_run_replaces_the_checkout(tmp_path: Path) -> None:
    source, pins = _tree(tmp_path), _pins(tmp_path)
    _run(tmp_path, source, pins, "omni")

    code, _ = _run(tmp_path, source, pins, "omni")

    assert code == 0


@pytest.mark.parametrize("value", ["abc123", None, 7])
def test_a_pin_that_is_not_a_full_commit_is_refused(
    tmp_path: Path, value: object, capsys: pytest.CaptureFixture[str]
) -> None:
    code, claude = _run(tmp_path, _tree(tmp_path), _pins(tmp_path, value), "omni")

    assert code == 78
    assert "CLAUDE-CONFIG REFUSED" in capsys.readouterr().out
    assert not (claude / "settings.json").exists()


def test_a_plugin_the_manifest_gives_no_relative_source_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _run(tmp_path, _tree(tmp_path), _pins(tmp_path), "remote")

    assert code == 78
    assert "no relative source directory" in capsys.readouterr().out


def test_a_manifest_named_for_another_marketplace_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _tree(tmp_path, name="someone-else")

    code, _ = _run(tmp_path, source, _pins(tmp_path), "omni")

    assert code == 78
    assert "someone-else" in capsys.readouterr().out
