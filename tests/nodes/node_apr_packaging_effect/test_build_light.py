# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Focused tests for the isolated APR wheel staging builder."""

from __future__ import annotations

import configparser
import random
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

import pytest

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_build_light import (
    COMMANDS,
    NODES,
    stage,
)
from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    SELECTED_SHARED_FILES,
    release_requirements,
    selected_source_path,
    verify_wheels,
)

MARKET_VERSION = "0.4.327"
CUSTOMER_VERSION = "0.0.1.post1"
CORE_PIN = "1.2.3"
ONEX_TARGET = "omnibase_core.cli.cli_commands:cli"
NODE_TARGETS = {name: f"omnimarket.nodes.{name}:build_handler" for name in NODES}
CLI_TARGETS = {
    "performance-review": "omnimarket.nodes.node_agent_performance_review_form_effect.cli:performance_review_group",
    "mcp-server": "omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp:mcp_server_group",
}
FORM_NODE = "node_agent_performance_review_form_effect"


def test_source_selector_excludes_unrelated_and_hidden_files() -> None:
    assert selected_source_path(
        "omnimarket/models/agent_performance_review/model_review.py"
    )
    assert selected_source_path(
        "omnimarket/nodes/node_mcp_server_effect/runtime_local_mcp.py"
    )
    assert not selected_source_path("omnimarket/nodes/node_unrelated/runtime.py")
    assert not selected_source_path(
        "omnimarket/models/agent_performance_review/.secret"
    )
    assert not selected_source_path(
        "omnimarket/models/agent_performance_review/__pycache__/cache.pyc"
    )


def test_source_candidate_refuses_different_base_version(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.4.333"\n')
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_apr_packaging_effect.runtime_build_source_candidate",
            "--source",
            str(tmp_path),
            "--out",
            str(tmp_path / "out"),
            "--version",
            "0.4.332+local.trial",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "source project base version" in result.stderr
    assert not (tmp_path / "out").exists()


def _entry_points(groups: dict[str, dict[str, str]]) -> bytes:
    parser = configparser.ConfigParser(interpolation=None)
    for group, entries in sorted(groups.items()):
        parser[group] = entries
    from io import StringIO

    output = StringIO()
    parser.write(output)
    return output.getvalue().encode()


def _wheel(
    path: Path,
    *,
    name: str,
    version: str,
    requires: tuple[str, ...] = (),
    entries: dict[str, dict[str, str]] | None = None,
    files: dict[str, bytes] | None = None,
) -> Path:
    normalized = name.replace("-", "_")
    info = f"{normalized}-{version}.dist-info"
    metadata = [
        "Metadata-Version: 2.3",
        f"Name: {name}",
        f"Version: {version}",
        "Requires-Python: >=3.12",
        *[f"Requires-Dist: {item}" for item in requires],
        "",
    ]
    payload = dict(files or {})
    payload[f"{info}/METADATA"] = "\n".join(metadata).encode()
    payload[f"{info}/WHEEL"] = (
        b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    payload[f"{info}/licenses/LICENSE"] = b"Synthetic license for fixture only.\n"
    if entries is not None:
        payload[f"{info}/entry_points.txt"] = _entry_points(entries)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member, content in sorted(payload.items()):
            archive.writestr(member, content)
    return path


def _reference_files() -> dict[str, bytes]:
    files: dict[str, bytes] = {
        "omnimarket/__init__.py": b'"""Synthetic package."""\n',
        "omnimarket/models/agent_performance_review/model_review.py": b"class ModelReview: ...\n",
        "omnimarket/nodes/shared.py": b"SHARED = True\n",
        "omnimarket/nodes/__init__.py": b'"""Synthetic nodes."""\n',
        "omnimarket/nodes/node_unrelated_effect/runtime_unrelated.py": b"must not stage\n",
        "omnimarket/nodes/node_unrelated_effect/fixture_payload.bin": random.Random(
            23
        ).randbytes(256_000),
    }
    for node in NODES:
        root = f"omnimarket/nodes/{node}/"
        files[root + "contract.yaml"] = f"name: {node}\n".encode()
        files[root + "metadata.yaml"] = f"node: {node}\n".encode()
        files[root + "__init__.py"] = b'"""Synthetic node."""\n'
    form = f"omnimarket/nodes/{FORM_NODE}/"
    files[form + "page/index.html"] = b"<html>synthetic form</html>"
    files[form + "page/styles.css"] = b"body { color: black; }"
    files[form + "cli.py"] = b"def performance_review_group(): ...\n"
    files["omnimarket/nodes/node_mcp_server_effect/runtime_local_mcp.py"] = (
        b"def mcp_server_group(): pass\n"
    )
    files["omnimarket/nodes/node_mcp_server_effect/local_profiles.yaml"] = (
        b"profiles: {}\n"
    )
    files["omnimarket/models/agent_performance_review/secret_patterns.yaml"] = (
        b"patterns: []\n"
    )
    files["omnimarket/adapters/codex/skills/agent-performance-review/SKILL.md"] = (
        b"codex"
    )
    files["omnimarket/adapters/claude_code/agent-performance-review_SKILL.md"] = (
        b"claude"
    )
    for path in SELECTED_SHARED_FILES:
        files.setdefault(path, b"# required shared fixture\n")
    return files


def write_release_config(root: Path, version: str, customer_version: str) -> Path:
    path = root / "release.toml"
    path.write_text(
        f'[project]\nname = "omninode-onex"\nversion = "{customer_version}"\ndependencies = ["omnimarket=={version}"]\n'
    )
    return path


def test_non_core_dependency_pinning_preserves_builder_behavior() -> None:
    assert release_requirements(
        ("utility @ file:///wheelhouse/utility.whl", "library[plugin]>=1"),
        ("utility==1.2", "library==2"),
    ) == ["utility==1.2", "library[plugin]==2"]


class BuildLightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.market_path = self.root / "omnimarket.whl"
        self.customer_path = self.root / "omninode_onex.whl"
        self.market_files = _reference_files()
        self.config = write_release_config(self.root, MARKET_VERSION, CUSTOMER_VERSION)
        self._write_inputs()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_inputs(
        self,
        *,
        pin: str = MARKET_VERSION,
        market_core: str = "omnibase-core>=1.0",
        market_help: dict[str, str] | None = None,
    ) -> None:
        _wheel(
            self.market_path,
            name="omnimarket",
            version=MARKET_VERSION,
            requires=(market_core, "packaging>=23; extra == 'dev'"),
            entries={
                "onex.nodes": NODE_TARGETS,
                "onex.cli": CLI_TARGETS,
                **({"onex.cli.help": market_help} if market_help is not None else {}),
            },
            files=self.market_files,
        )
        _wheel(
            self.customer_path,
            name="omninode-onex",
            version=CUSTOMER_VERSION,
            requires=(f"omnimarket=={pin}", f"omnibase-core=={CORE_PIN}"),
            entries={"console_scripts": {"onex": ONEX_TARGET}},
        )

    def _stage(self, destination: Path) -> None:
        with (
            zipfile.ZipFile(self.market_path) as market,
            zipfile.ZipFile(self.customer_path) as customer,
        ):
            stage(market, customer, destination, self.config)

    def test_stages_only_planned_nodes_with_source_and_customer_pins(self) -> None:
        destination = self.root / "staged"
        self._stage(destination)

        for node in NODES:
            assert (
                destination / "src" / f"omnimarket/nodes/{node}/contract.yaml"
            ).is_file()
            assert (
                destination / "src" / f"omnimarket/nodes/{node}/metadata.yaml"
            ).is_file()
        assert (
            destination
            / "src/omnimarket/models/agent_performance_review/model_review.py"
        ).is_file()
        assert not (destination / "src/omnimarket/nodes/node_unrelated_effect").exists()
        assert (
            destination / "src/omnimarket/nodes" / FORM_NODE / "page/index.html"
        ).read_bytes() == self.market_files[
            f"omnimarket/nodes/{FORM_NODE}/page/index.html"
        ]

        pyproject = tomllib.loads((destination / "pyproject.toml").read_text())
        project = pyproject["project"]
        assert project["name"] == "omninode-apr"
        assert project["version"] == MARKET_VERSION
        assert project["dependencies"] == ["omnibase-core==1.2.3"]
        assert (
            pyproject["project"]["entry-points"]["onex.cli"]["performance-review"]
            == "omnimarket.nodes.node_agent_performance_review_form_effect.cli:performance_review_group"
        )
        assert (destination / "LICENSE").is_file()

    def test_preserves_only_selected_help_entries_when_present(self) -> None:
        self._write_inputs(
            market_help={
                "mcp-server": "Serve local MCP.",
                "performance-review": "Manage reviews.",
                "unrelated": "Other command.",
            }
        )
        destination = self.root / "staged"
        self._stage(destination)
        entries = tomllib.loads((destination / "pyproject.toml").read_text())[
            "project"
        ]["entry-points"]
        assert entries["onex.cli.help"] == {
            "mcp-server": "Serve local MCP.",
            "performance-review": "Manage reviews.",
        }

    def test_old_market_without_help_group_remains_supported(self) -> None:
        destination = self.root / "staged"
        self._stage(destination)
        entries = tomllib.loads((destination / "pyproject.toml").read_text())[
            "project"
        ]["entry-points"]
        assert "onex.cli.help" not in entries

    def test_stages_customer_core_pin_with_market_extras(self) -> None:
        self._write_inputs(market_core="omnibase-core[cli]>=1.0")
        destination = self.root / "staged"
        self._stage(destination)
        project = tomllib.loads((destination / "pyproject.toml").read_text())["project"]
        assert project["dependencies"] == [f"omnibase-core[cli]=={CORE_PIN}"]

    def test_rejects_mismatched_customer_pin_before_staging(self) -> None:
        self._write_inputs(pin="0.4.326")
        destination = self.root / "staged"
        with pytest.raises(ValueError, match=r"exact omnimarket==0\.4\.327"):
            self._stage(destination)
        assert not destination.exists()

    def test_rejects_missing_planned_node_file(self) -> None:
        del self.market_files[f"omnimarket/nodes/{FORM_NODE}/metadata.yaml"]
        self._write_inputs()
        destination = self.root / "staged"
        with pytest.raises(
            ValueError, match="lacks required APR payload or registration"
        ):
            self._stage(destination)
        assert not destination.exists()

    def test_rejects_pair_from_a_different_configured_release(self) -> None:
        self.config = write_release_config(self.root, "1.0", CUSTOMER_VERSION)
        destination = self.root / "staged"
        with pytest.raises(ValueError, match="Expected exact omnimarket"):
            self._stage(destination)
        assert not destination.exists()

    def test_builds_and_verifies_wheel_with_real_hatchling_and_uv(self) -> None:
        output = self.root / "dist"
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_apr_packaging_effect.runtime_build_light",
                "--release-config",
                str(self.config),
                str(self.market_path),
                str(self.customer_path),
                "--out",
                str(output),
            ],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
        (wheel,) = output.glob("*.whl")
        result = verify_wheels(self.market_path, self.customer_path, wheel)
        assert result["full_version"] == MARKET_VERSION
        assert result["slim_version"] == MARKET_VERSION
        assert result["node_entry_point_count"] == len(NODES)
        assert result["cli_entry_point_count"] == len(COMMANDS)
        assert result["slim_size"] < result["full_size"]


@pytest.mark.parametrize("with_help", [False, True])
def test_source_candidate_carries_selected_help_only_when_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_help: bool
) -> None:
    from click.testing import CliRunner

    from omnimarket.nodes.node_apr_packaging_effect import (
        runtime_build_source_candidate,
    )

    source = tmp_path / "source"
    source.mkdir()
    for name, content in _reference_files().items():
        target = source / "src" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (source / "LICENSE").write_text("synthetic")
    lines = [
        "[project]",
        'version = "0.4.333"',
        'requires-python = ">=3.12"',
        'dependencies = ["omnibase-core>=0"]',
        '[project.entry-points."onex.nodes"]',
        *(f'{name} = "{target}"' for name, target in NODE_TARGETS.items()),
        '[project.entry-points."onex.cli"]',
        *(f'{name} = "{target}"' for name, target in CLI_TARGETS.items()),
    ]
    if with_help:
        lines.extend(
            [
                '[project.entry-points."onex.cli.help"]',
                'mcp-server = "Serve local MCP."',
                'performance-review = "Manage reviews."',
                'unrelated = "Other command."',
            ]
        )
    (source / "pyproject.toml").write_text("\n".join(lines) + "\n")
    pins = (
        "omnibase-core",
        "omnibase-infra",
        "omnibase-spi",
        "omninode-memory",
        "mcp",
        "psutil",
    )
    (source / "uv.lock").write_text(
        "\n".join(f'[[package]]\nname = "{name}"\nversion = "1.2.3"' for name in pins)
    )
    out = tmp_path / "output"

    def fake_build(_args, *, cwd, check):
        assert check
        assert Path(cwd) == out / "stage"
        (out / "dist" / "synthetic.whl").write_bytes(b"synthetic")

    monkeypatch.setattr(runtime_build_source_candidate.subprocess, "run", fake_build)
    result = CliRunner().invoke(
        runtime_build_source_candidate.main,
        ["--source", str(source), "--out", str(out), "--version", "0.4.333+local.test"],
    )
    assert result.exit_code == 0, repr(result.exception)
    entries = tomllib.loads((out / "stage/pyproject.toml").read_text())["project"][
        "entry-points"
    ]
    if with_help:
        assert entries["onex.cli.help"] == {
            "mcp-server": "Serve local MCP.",
            "performance-review": "Manage reviews.",
        }
    else:
        assert "onex.cli.help" not in entries


if __name__ == "__main__":
    unittest.main()
