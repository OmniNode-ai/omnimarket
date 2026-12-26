# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offline install acceptance for an APR wheel through the official renderer.

Amended 2026-12-25 (OMN-26620 AC228): the installer carries shared modules of
``omnimarket/handlers`` as text, so the test wheel holds them for the renderer. Its log
names the version of the package; what the new onex answers stands on a line of its own.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path

from omnimarket.nodes.node_apr_packaging_effect import (
    runtime_check_wheels,
    runtime_render_installer,
)

from . import test_check_wheels as wheel_fixtures
from .test_build_light import write_release_config
from .test_check_wheels import (
    CLI_TARGETS,
    CORE_PIN,
    CORE_REQUIREMENT,
    CORE_VERSION,
    MARKET_VERSION,
    NODE_TARGETS,
    ONEX_TARGET,
    ONEX_VERSION,
    _write_wheel,
)

RENDERER_NODE = "omnimarket/nodes/node_onex_installer_render_compute/"
MARKET_PACKAGE_FILES = {"omnimarket/__init__.py", "omnimarket/nodes/__init__.py"}
CUSTOMER_INSTALLER_CONFIG = {
    "package": "omninode-onex",
    "python": "3.12",
    "launchers": ["onex", "omni-agent"],
    "uv_version": "0.13.1",
    "uv_min_version": "0.1.0",
    "uv_sha256": {
        "aarch64-apple-darwin": "0" * 64,
        "x86_64-apple-darwin": "0" * 64,
        "x86_64-unknown-linux-gnu": "0" * 64,
        "aarch64-unknown-linux-gnu": "0" * 64,
    },
    "uv_download_base_url": "https://github.com/astral-sh/uv/releases/download",
    "index_url": "https://pypi.org/pypi",
    "docs_url": "https://omninode.ai/docs",
    "install_url": "https://omninode.ai/install.sh",
    "support_url": "https://omninode.ai/support",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wheel_record(files: dict[str, bytes], dist_info: str) -> bytes:
    record = io.StringIO(newline="")
    writer = csv.writer(record, lineterminator="\n")
    for name, content in sorted(files.items()):
        digest = (
            base64.urlsafe_b64encode(hashlib.sha256(content).digest())
            .rstrip(b"=")
            .decode()
        )
        writer.writerow((name, f"sha256={digest}", str(len(content))))
    writer.writerow((f"{dist_info}/RECORD", "", ""))
    return record.getvalue().encode()


def _write_synthetic_core(path: Path) -> Path:
    """Create a tiny core dependency for the generated launcher's import target."""
    dist_info = f"omnibase_core-{CORE_VERSION}.dist-info"
    module = (
        b"import sys\n"
        b"def cli():\n"
        b"    if sys.argv[1:] == ['--version']:\n"
        b"        print('onex prototype fixture')\n"
        b"    elif sys.argv[1:] == ['--help']:\n"
        b"        print('usage: onex [--help]')\n"
        b"    else:\n"
        b"        print('synthetic core command')\n"
        b"    return 0\n"
        b"cli.list_commands = lambda ctx: ['prototype']\n"
        b"cli.get_command = lambda ctx, name: cli\n"
    )
    # The installer loads every listed command through click, as real core allows.
    click = (
        b"class Context:\n    def __init__(self, command, info_name):\n        pass\n"
    )
    files = {
        "click/__init__.py": click,
        "omnibase_core/__init__.py": b'"""Synthetic test dependency."""\n',
        "omnibase_core/cli/__init__.py": b'"""Synthetic CLI."""\n',
        "omnibase_core/cli/cli_commands.py": module,
        f"{dist_info}/METADATA": (
            "Metadata-Version: 2.3\n"
            "Name: omnibase-core\n"
            f"Version: {CORE_VERSION}\n"
            "Requires-Python: >=3.12\n\n"
        ).encode(),
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Generator: APR installer test fixture\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n\n"
        ),
    }
    files[f"{dist_info}/RECORD"] = _wheel_record(files, dist_info)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            archive.writestr(name, content)
    return path


def _path_entries_without_launchers() -> list[str]:
    """PATH without any onex already on it (the test venv's own, a developer's),
    which the installer rightly refuses to install beside."""
    return [
        entry
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if not any((Path(entry) / name).exists() for name in ("onex", "omni-agent"))
    ]


class SlimInstallerIntegrationTests(unittest.TestCase):
    """Use the existing wheel fixtures, official renderer code, and temp-only uv dirs."""

    def setUp(self) -> None:
        self.fixture = wheel_fixtures.VerifyWheelsTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.root = Path(self.fixture.root)
        self.full_path = self.fixture.full_path
        self.customer_path = self.fixture.customer_path
        self.full_files = self.fixture.full_files
        self.renderer_source = self._renderer_files()
        self.full_files.update(self.renderer_source)
        license_member = f"omnimarket-{MARKET_VERSION}.dist-info/licenses/LICENSE"
        self.full_files[license_member] = b"Synthetic test-only license.\n"

        _write_wheel(
            self.full_path,
            name="omnimarket",
            version=MARKET_VERSION,
            dependencies=(CORE_REQUIREMENT, "packaging>=24.0; extra == 'dev'"),
            groups={"onex.nodes": NODE_TARGETS, "onex.cli": CLI_TARGETS},
            files=self.full_files,
        )
        self._add_requires_python(self.full_path)
        _write_wheel(
            self.customer_path,
            name="omninode-onex",
            version=ONEX_VERSION,
            dependencies=(
                f"omnimarket=={MARKET_VERSION}",
                CORE_PIN,
            ),
            groups={"console_scripts": {"onex": ONEX_TARGET}},
        )

        self.wheelhouse = self.root / "wheelhouse"
        self.wheelhouse.mkdir()
        self.core_wheel = _write_synthetic_core(
            self.wheelhouse / f"omnibase_core-{CORE_VERSION}-py3-none-any.whl"
        )
        self.slim_wheel = self.root / "dist" / "omninode_apr.whl"
        self.dist_dir = self.slim_wheel.parent
        release_config = write_release_config(self.root, MARKET_VERSION, ONEX_VERSION)
        built = subprocess.run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_apr_packaging_effect.runtime_build_light",
                "--release-config",
                str(release_config),
                str(self.full_path),
                str(self.customer_path),
                "--out",
                str(self.dist_dir),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert built.returncode == 0, built.stderr
        (self.slim_wheel,) = self.dist_dir.glob("*.whl")
        self.wheelhouse.mkdir(exist_ok=True)
        shutil.copyfile(self.slim_wheel, self.wheelhouse / self.slim_wheel.name)

        self.installer_config = self.root / "customer-installer.json"
        self.installer_config.write_text(json.dumps(CUSTOMER_INSTALLER_CONFIG))
        self.install_script = self.root / "install.sh"
        wheels = [
            "--full-market",
            str(self.full_path),
            "--customer-onex",
            str(self.customer_path),
            "--slim-apr",
            str(self.slim_wheel),
        ]
        assert runtime_check_wheels.main(wheels) == 0
        assert (
            runtime_render_installer.main(
                [
                    *wheels,
                    "--customer-installer-json",
                    str(self.installer_config),
                    "--full-market-sha256",
                    _sha256(self.full_path),
                    "--out",
                    str(self.install_script),
                ]
            )
            == 0
        )
        self.install_script.chmod(0o700)

    def _renderer_files(self) -> dict[str, bytes]:
        src = Path(__file__).resolve().parents[3] / "src"
        members = [src / member for member in MARKET_PACKAGE_FILES]
        members.extend((src / RENDERER_NODE).rglob("*.py"))
        members.extend((src / "omnimarket/handlers").glob("*.py"))
        files = {
            member.relative_to(src).as_posix(): member.read_bytes()
            for member in members
        }
        required = MARKET_PACKAGE_FILES | {
            f"{RENDERER_NODE}handlers/handler_onex_installer_render.py",
            f"{RENDERER_NODE}models/model_onex_installer.py",
            f"{RENDERER_NODE}runtime_onex_installer_render.py",
        }
        assert required.issubset(files), (
            f"missing official renderer files: {required - files.keys()}"
        )
        return files

    @staticmethod
    def _add_requires_python(wheel_path: Path) -> None:
        temporary = wheel_path.with_suffix(".rewritten.whl")
        with (
            zipfile.ZipFile(wheel_path) as source,
            zipfile.ZipFile(temporary, "w") as result,
        ):
            for item in source.infolist():
                content = source.read(item.filename)
                if item.filename.endswith(".dist-info/METADATA"):
                    text = content.decode()
                    text = text.replace(
                        "Version: " + MARKET_VERSION + "\n",
                        "Version: " + MARKET_VERSION + "\nRequires-Python: >=3.12\n",
                        1,
                    )
                    content = text.encode()
                result.writestr(item, content)
        temporary.replace(wheel_path)

    def _install_env(self, case_root: Path) -> dict[str, str]:
        uv = shutil.which("uv")
        assert uv is not None
        # uv's own folder can hold an onex too (~/.local/bin), so link uv alone.
        uv_only = case_root / "uv-only"
        uv_only.mkdir(parents=True, exist_ok=True)
        if not (uv_only / "uv").exists():
            (uv_only / "uv").symlink_to(uv)
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(case_root / "home"),
                "XDG_DATA_HOME": str(case_root / "xdg-data"),
                "XDG_CONFIG_HOME": str(case_root / "xdg-config"),
                "XDG_CACHE_HOME": str(case_root / "xdg-cache"),
                "UV_TOOL_DIR": str(case_root / "tool-dir"),
                "UV_TOOL_BIN_DIR": str(case_root / "tool-bin"),
                "UV_CACHE_DIR": str(case_root / "uv-cache"),
                "UV_NO_CONFIG": "1",
                "UV_NO_INDEX": "1",
                "UV_OFFLINE": "1",
                "UV_PYTHON_DOWNLOADS": "never",
                "ONEX_INSTALL_FIND_LINKS": str(self.wheelhouse),
                "PATH": os.pathsep.join(
                    [str(uv_only), *_path_entries_without_launchers()]
                ),
                "SHELL": "/bin/bash",
            }
        )
        for name in (
            "home",
            "xdg-data",
            "xdg-config",
            "xdg-cache",
            "tool-dir",
            "tool-bin",
            "uv-cache",
        ):
            (case_root / name).mkdir(parents=True, exist_ok=True)
        return env

    def _run_installer(self, case_root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.install_script)],
            env=self._install_env(case_root),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_offline_generated_installer_installs_slim_wheel_and_only_onex(
        self,
    ) -> None:
        case_root = self.root / "install-success"
        case_root.mkdir()
        result = self._run_installer(case_root)
        assert result.returncode == 0, result.stderr
        install_log = (case_root / "home/.onex/install.log").read_text()
        # The new onex answered beside the installed one, before it took its place.
        assert "\nonex prototype fixture\n" in install_log, install_log
        assert f"\nInstalled: onex {MARKET_VERSION} (" in install_log, install_log

        tool_bin = case_root / "tool-bin"
        assert (tool_bin / "onex").is_file()
        assert os.access(tool_bin / "onex", os.X_OK)
        assert not (tool_bin / "omni-agent").exists()
        invoked = subprocess.run(
            [str(tool_bin / "onex"), "--version"],
            env=self._install_env(case_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert invoked.returncode == 0, invoked.stderr
        assert invoked.stdout.strip() == "onex prototype fixture"
        # Resolve the registrations inside the installed fixture. An archive
        # alone cannot prove that a named Python attribute exists or is callable.
        tool_python = case_root / "tool-dir/omninode-apr/bin/python"
        loaded = subprocess.run(
            [
                str(tool_python),
                "-I",
                "-c",
                "from importlib.metadata import distribution\n"
                "commands = distribution('omninode-apr').entry_points.select(group='onex.cli')\n"
                "for command in sorted(commands, key=lambda entry: entry.name):\n"
                "    if callable(command.load()):\n"
                "        print(command.name)\n",
            ],
            env=self._install_env(case_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert loaded.returncode == 0, loaded.stderr
        assert loaded.stdout.splitlines() == ["mcp-server", "performance-review"]
        assert not (case_root / "home/.local").exists()

    def test_rendered_installer_preserves_preexisting_onex(self) -> None:
        case_root = self.root / "install-collision"
        case_root.mkdir()
        env = self._install_env(case_root)
        existing = case_root / "tool-bin/onex"
        sentinel = b"#!/bin/sh\nprintf 'existing user onex intact\\n'\n"
        existing.write_bytes(sentinel)
        existing.chmod(0o700)

        result = subprocess.run(
            ["bash", str(self.install_script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode != 0
        assert "already exists and was not installed by uv" in result.stderr
        assert str(existing) in result.stderr
        assert existing.read_bytes() == sentinel
        assert not (case_root / "tool-bin/omni-agent").exists()


if __name__ == "__main__":
    unittest.main()
