# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer installer, rendered by node_onex_installer_render_compute (OMN-25070, AC4).

The script is the node's output for packages/omninode-onex/installer.json, or the
file named by ONEX_TEST_INSTALL_SCRIPT when a workflow rendered it already.

Every case pipes the script into bash, as `curl -fsSL .../install.sh | bash`
does, so nothing may depend on the script having a file path. Since amendment 6
(2026-12-08) the script pins no onex version: it reads the latest from the
package index, so each offline case names a local index (``_index``).

Failure modes each test catches: a syntax construct the macOS Bash 3.2 cannot
parse; the script pinning an onex version, which it reads from the package
index instead, or a uv target without a checksum; a platform mapped to the wrong uv build, or an
unsupported one accepted; a missing tool reported late or not at all; a uv
download that is run although its sha256 differs; a launcher another tool owns
being overwritten; and (opt-in, real network) a clean install, reinstall or
upgrade that leaves anything but onex on PATH, or an
``onex update`` that does not move a real install, loses a setting or leaves
the older dashboard serving, or an update and a second ``onex setup`` after which

  L1  a saved key is gone or is another one, or is no longer sent to its server;
  L2  the models are tried in another order;
  L3  the dashboard no longer serves the tasks, their steps or the usage of before;
  L4  the settings that an older release wrote are not read (ONEX_TEST_UPDATE_FROM);
  L5  the test itself starts from another version than people have today;
  L6  a settings file or the sign-in is gone or is another one.

An update that stops part way is in tests/e2e/test_onex_update_keeps_onex_omn26620_e2e.py.

Amended 2026-12-25 (OMN-26620 AC235): the last lines are "To start:  onex" and the address of the docs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import tarfile
import threading
import tomllib
import urllib.request
import zipfile
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from http.server import (
    BaseHTTPRequestHandler,
    SimpleHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = REPO_ROOT / "packages" / "omninode-onex"
INSTALLER_REQUEST = PACKAGE_DIR / "installer.json"


def _render() -> str:
    supplied = os.environ.get("ONEX_TEST_INSTALL_SCRIPT")
    if supplied:
        return Path(supplied).read_text(encoding="utf-8")
    from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
        HandlerOnexInstallerRender,
    )
    from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
        ModelOnexInstallerRequest,
    )

    request = ModelOnexInstallerRequest.model_validate_json(
        INSTALLER_REQUEST.read_text(encoding="utf-8")
    )
    return HandlerOnexInstallerRender().handle(request).script


SCRIPT_TEXT = _render()
TARGETS = (
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
)
BASE_TOOLS = (
    "bash", "curl", "tar", "mktemp", "awk", "sed", "grep", "uname", "basename",
    "cat", "cp", "mv", "mkdir", "rm", "chmod", "dirname", "env", "gzip",
    "sha256sum", "shasum", "perl", "ldd", "sysctl",
)  # fmt: skip


def _toolbox(directory: Path, exclude: tuple[str, ...] = ()) -> Path:
    """A PATH directory holding only the named real tools (never uv)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in BASE_TOOLS:
        if name in exclude:
            continue
        found = shutil.which(name)
        if found:
            (directory / name).symlink_to(found)
    return directory


def _stub(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def _run(
    env: dict[str, str],
    script: str | None = None,
    timeout: int = 120,
    args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", "-s", "--", *args],
        input=script if script is not None else SCRIPT_TEXT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _index(root: Path, version: str) -> str:
    """A local package index whose latest omninode-onex is ``version``."""
    package = root / "index" / "omninode-onex"
    package.mkdir(parents=True, exist_ok=True)
    (package / "json").write_text(json.dumps({"info": {"version": version}}))
    return (root / "index").as_uri()


def _project_version() -> str:
    with (PACKAGE_DIR / "pyproject.toml").open("rb") as stream:
        return str(tomllib.load(stream)["project"]["version"])


def _script_value(name: str) -> str:
    match = re.search(rf'^{name}="([^"]*)"$', SCRIPT_TEXT, re.MULTILINE)
    assert match, name
    return match.group(1)


def _path_without_onex() -> str:
    """This machine's PATH without any onex it already has, which the installer
    would rightly refuse to install beside."""
    return os.pathsep.join(
        entry
        for entry in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
        if not any((Path(entry) / name).exists() for name in ("onex", "omni-agent"))
    )


@pytest.mark.unit
def test_script_parses_under_the_system_bash() -> None:
    assert SCRIPT_TEXT.startswith("#!/usr/bin/env bash\n")
    parsed = subprocess.run(
        ["/bin/bash", "-n"],
        input=SCRIPT_TEXT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert parsed.returncode == 0, parsed.stderr


@pytest.mark.unit
def test_shellcheck_is_clean() -> None:
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    checked = subprocess.run(
        [shellcheck, "-s", "bash", "-"],
        input=SCRIPT_TEXT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout


@pytest.mark.unit
def test_pins_no_onex_version_and_every_target_has_a_checksum() -> None:
    # Amended 2026-12-08 (amendment 6, AC28): the latest comes from the index.
    assert _script_value("ONEX_VERSION") == ""
    assert _script_value("INDEX_DEFAULT_URL") == "https://pypi.org/pypi"
    assert _script_value("ONEX_PACKAGE") == "omninode-onex"
    text = SCRIPT_TEXT
    for target in TARGETS:
        match = re.search(rf'{re.escape(target)}\) echo "([0-9a-f]*)"', text)
        assert match, target
        assert len(match.group(1)) == 64, target


@pytest.mark.unit
@pytest.mark.parametrize(
    ("system", "machine", "translated", "expected"),
    [
        ("Darwin", "arm64", "0", "target=aarch64-apple-darwin"),
        ("Darwin", "x86_64", "1", "target=aarch64-apple-darwin"),
        ("Darwin", "x86_64", "0", "Intel Macs are not supported yet"),
        ("Linux", "x86_64", "0", "target=x86_64-unknown-linux-gnu"),
        ("Linux", "aarch64", "0", "target=aarch64-unknown-linux-gnu"),
        ("Linux", "arm64", "0", "target=aarch64-unknown-linux-gnu"),
        ("Linux", "riscv64", "0", "unsupported Linux CPU 'riscv64'"),
        ("FreeBSD", "amd64", "0", "unsupported operating system 'FreeBSD'"),
        ("MINGW64_NT-10.0", "x86_64", "0", "Windows is not supported yet"),
    ],
)
def test_platform_detection(
    tmp_path: Path, system: str, machine: str, translated: str, expected: str
) -> None:
    stubs = tmp_path / "stubs"
    _stub(stubs, "uname", f'case "$1" in -s) echo {system};; -m) echo {machine};; esac')
    _stub(stubs, "sysctl", f"echo {translated}")
    _stub(stubs, "ldd", 'echo "ldd (GNU libc) 2.39"')
    tools = _toolbox(tmp_path / "tools", exclude=("uname", "sysctl", "ldd"))
    result = _run(
        {
            "HOME": str(tmp_path),
            "PATH": f"{stubs}:{tools}",
            "ONEX_INSTALL_DRY_RUN": "1",
        }
    )
    combined = result.stdout + result.stderr
    assert expected in combined, combined
    assert (result.returncode == 0) == expected.startswith("target="), combined


@pytest.mark.unit
def test_musl_linux_is_refused(tmp_path: Path) -> None:
    stubs = tmp_path / "stubs"
    _stub(stubs, "uname", 'case "$1" in -s) echo Linux;; -m) echo x86_64;; esac')
    # Real musl `ldd --version` prints to stderr and exits 1.
    _stub(stubs, "ldd", 'echo "musl libc (x86_64)" >&2; exit 1')
    tools = _toolbox(tmp_path / "tools", exclude=("uname", "ldd"))
    result = _run(
        {"HOME": str(tmp_path), "PATH": f"{stubs}:{tools}", "ONEX_INSTALL_DRY_RUN": "1"}
    )
    assert result.returncode == 1
    assert "musl" in result.stderr


@pytest.mark.unit
@pytest.mark.parametrize("build_tools", [False, True])
def test_intel_mac_is_refused_even_with_build_tools(
    tmp_path: Path, build_tools: bool
) -> None:
    """Intel Macs are not supported yet, so the installer never compiles anything."""
    stubs = tmp_path / "stubs"
    _stub(stubs, "uname", 'case "$1" in -s) echo Darwin;; -m) echo x86_64;; esac')
    _stub(stubs, "sysctl", "echo 0")
    if build_tools:
        _stub(stubs, "brew", f'echo "{tmp_path}/openssl@3"')
        _stub(stubs, "cargo", "exit 0")
    tools = _toolbox(tmp_path / "tools", exclude=("uname", "sysctl"))
    result = _run(
        {"HOME": str(tmp_path), "PATH": f"{stubs}:{tools}", "ONEX_INSTALL_DRY_RUN": "1"}
    )
    assert result.returncode == 1, result.stdout
    assert "Intel Macs are not supported yet" in result.stderr
    assert "target=" not in result.stdout


@pytest.mark.unit
def test_dry_run_installs_without_building(tmp_path: Path) -> None:
    stubs = tmp_path / "stubs"
    _stub(stubs, "uname", 'case "$1" in -s) echo Darwin;; -m) echo arm64;; esac')
    tools = _toolbox(tmp_path / "tools", exclude=("uname",))
    result = _run(
        {"HOME": str(tmp_path), "PATH": f"{stubs}:{tools}", "ONEX_INSTALL_DRY_RUN": "1"}
    )
    assert result.returncode == 0, result.stderr
    assert "build=--no-build" in result.stdout


@pytest.mark.unit
def test_help_works_when_piped(tmp_path: Path) -> None:
    result = subprocess.run(
        ["/bin/bash", "-s", "--", "--help"],
        input=SCRIPT_TEXT,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    # Amended 2026-12-08 (amendment 6, AC30): the opencode-style help.
    assert result.stdout.startswith("onex Installer\n"), result.stdout
    assert (
        "curl -fsSL https://dev.omninode.ai/install.sh | bash -s -- --version 0.0.3"
        in result.stdout
    )


@pytest.mark.unit
def test_missing_curl_is_named(tmp_path: Path) -> None:
    tools = _toolbox(tmp_path / "tools", exclude=("curl",))
    result = _run(
        {"HOME": str(tmp_path), "PATH": str(tools), "ONEX_INSTALL_DRY_RUN": "1"}
    )
    assert result.returncode == 1
    assert "needs 'curl'" in result.stderr


def _native_target() -> str:
    system, machine = os.uname().sysname, os.uname().machine
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    return f"{arch}-apple-darwin" if system == "Darwin" else f"{arch}-unknown-linux-gnu"


@pytest.mark.unit
def test_uv_with_a_wrong_checksum_is_never_installed(tmp_path: Path) -> None:
    target = _native_target()
    if target == "x86_64-apple-darwin":
        pytest.skip(
            "Intel Macs are not supported yet; the installer refuses before this step"
        )
    release = tmp_path / "release" / _script_value("UV_VERSION")
    payload = tmp_path / "payload" / f"uv-{target}"
    payload.mkdir(parents=True)
    fake_uv = payload / "uv"
    fake_uv.write_text('#!/bin/sh\necho ran >> "$HOME/fake-uv-ran"\n')
    fake_uv.chmod(0o755)
    release.mkdir(parents=True)
    with tarfile.open(release / f"uv-{target}.tar.gz", "w:gz") as archive:
        archive.add(payload, arcname=f"uv-{target}")
    home = tmp_path / "home"
    home.mkdir()
    tools = _toolbox(tmp_path / "tools")
    result = _run(
        {
            "HOME": str(home),
            "PATH": str(tools),
            "ONEX_INSTALL_UV_BASE_URL": (tmp_path / "release").as_uri(),
            "ONEX_INSTALL_INDEX_URL": _index(tmp_path, "0.0.3"),
        }
    )
    assert result.returncode == 1, result.stderr
    assert "does not match its published sha256" in result.stderr
    assert not (home / ".local" / "share" / "omninode" / "uv" / "uv").exists()
    assert not (home / "fake-uv-ran").exists()


@pytest.mark.unit
def test_a_uv_that_cannot_report_its_version_is_skipped(tmp_path: Path) -> None:
    """A uv on PATH whose --version fails is passed over, not fatal (OMN-25070 AC4).

    Before the fix the installer's pipefail ended it with exit 127 and no
    message. Now it fetches its own uv: here a local archive whose sha256 is
    wrong, so reaching the checksum refusal proves the broken uv was skipped.
    """
    target = _native_target()
    if target == "x86_64-apple-darwin":
        pytest.skip(
            "Intel Macs are not supported yet; the installer refuses before this step"
        )
    release = tmp_path / "release" / _script_value("UV_VERSION")
    payload = tmp_path / "payload" / f"uv-{target}"
    payload.mkdir(parents=True)
    (payload / "uv").write_text("#!/bin/sh\nexit 0\n")
    (payload / "uv").chmod(0o755)
    release.mkdir(parents=True)
    with tarfile.open(release / f"uv-{target}.tar.gz", "w:gz") as archive:
        archive.add(payload, arcname=f"uv-{target}")
    home = tmp_path / "home"
    home.mkdir()
    broken = tmp_path / "broken"
    _stub(broken, "uv", "exit 127")
    tools = _toolbox(tmp_path / "tools")
    result = _run(
        {
            "HOME": str(home),
            "PATH": f"{broken}{os.pathsep}{tools}",
            "ONEX_INSTALL_UV_BASE_URL": (tmp_path / "release").as_uri(),
            "ONEX_INSTALL_INDEX_URL": _index(tmp_path, "0.0.3"),
        }
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "does not match its published sha256" in result.stderr


@pytest.mark.unit
def test_a_launcher_another_tool_owns_is_left_alone(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    if _native_target() == "x86_64-apple-darwin":
        pytest.skip(
            "Intel Macs are not supported yet; the installer refuses before this step"
        )
    tools = _toolbox(tmp_path / "tools")
    (tools / "uv").symlink_to(uv)
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    foreign = bin_dir / "onex"
    foreign.write_text("#!/bin/sh\necho foreign onex\n")
    foreign.chmod(0o755)
    before = foreign.read_bytes()
    result = _run(
        {
            "HOME": str(home),
            "PATH": str(tools),
            "UV_TOOL_DIR": str(tmp_path / "tool-envs"),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "ONEX_INSTALL_INDEX_URL": _index(tmp_path, "0.0.3"),
        }
    )
    assert result.returncode == 1, result.stderr
    assert str(foreign) in result.stderr
    assert "was not installed by uv" in result.stderr
    assert foreign.read_bytes() == before
    assert not (bin_dir / "omni-agent").exists()


@pytest.mark.unit
@pytest.mark.parametrize("foreign_first", [True, False])
def test_only_a_foreign_launcher_that_shadows_the_install_is_refused(
    tmp_path: Path, foreign_first: bool
) -> None:
    """A foreign onex before uv's bin directory on PATH hides the install, so the
    installer refuses and names it; one after it cannot, so the install goes on."""
    if _native_target() == "x86_64-apple-darwin":
        pytest.skip("Intel Macs are not supported yet; the installer refuses first")
    tools = _toolbox(tmp_path / "tools")
    _stub(
        tools,
        "uv",
        r"""
case "$1 ${2:-}" in
    "--version ") echo "uv 0.13.8" ;;
    "tool dir") echo "$UV_TOOL_BIN_DIR" ;;
    "tool list") ;;
    "tool install") echo ran > "$HOME/install-ran" ;;
    *) exit 2 ;;
esac
""",
    )
    home, bin_dir = tmp_path / "home", tmp_path / "uv-bin"
    home.mkdir()
    bin_dir.mkdir()
    foreign = tmp_path / "foreign tools"
    _stub(foreign, "onex", "echo foreign-onex")
    before = (foreign / "onex").read_bytes()
    launchers = (foreign, bin_dir) if foreign_first else (bin_dir, foreign)

    result = _run(
        {
            "HOME": str(home),
            "PATH": os.pathsep.join(str(path) for path in (*launchers, tools)),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "TMPDIR": str(tmp_path),
            "ONEX_INSTALL_INDEX_URL": _index(tmp_path, "0.0.3"),
        }
    )

    assert (foreign / "onex").read_bytes() == before
    if foreign_first:
        assert result.returncode == 1, result.stderr
        assert str(foreign / "onex") in result.stderr
        assert "would hide the one installed here" in result.stderr
        assert not (home / "install-ran").exists()
    else:
        # The stand-in uv has no tool environment, so the installer's last
        # checks fail; what matters is that it got past the PATH check and ran
        # the install.
        assert "would hide the one installed here" not in result.stderr, result.stderr
        assert (home / "install-ran").is_file(), result.stderr


@pytest.mark.e2e
@pytest.mark.release_proof
def test_install_reinstall_and_upgrade_for_real(tmp_path: Path) -> None:
    """Real network: pinned uv from Astral's mirror, packages from PyPI.

    Opt in with ONEX_TEST_ONEX_WHEEL, the built omninode-onex wheel at the
    package's version, which is asked for with --version; until that version is
    on PyPI the installer finds it through ONEX_INSTALL_FIND_LINKS. No uv is on PATH, so the installer
    downloads and verifies its own.
    """
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if not supplied:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("Installer e2e requires ONEX_TEST_ONEX_WHEEL")
        pytest.skip("Installer e2e requires ONEX_TEST_ONEX_WHEEL")
    wheel = Path(supplied).resolve()
    home = tmp_path / "home"
    home.mkdir()
    # A uv that cannot report a version comes first on the caller's PATH, so the
    # installer must fetch and verify its own.
    shadow = tmp_path / "shadow"
    _stub(shadow, "uv", "exit 127")
    env = {
        "HOME": str(home),
        "PATH": f"{shadow}{os.pathsep}{_path_without_onex()}",
        "SHELL": "/bin/bash",
        "ONEX_INSTALL_FIND_LINKS": str(wheel.parent),
    }
    bin_dir = home / ".local" / "bin"
    current = _project_version()

    first = _run(env, timeout=1800, args=("--version", current))
    assert first.returncode == 0, first.stdout + first.stderr
    assert "checksum verified" in (home / ".onex" / "install.log").read_text()
    assert {p.name for p in bin_dir.iterdir()} == {"onex"}
    assert "Successfully added onex to $PATH in ~/.bashrc" in first.stdout or (
        "Successfully added onex to $PATH in ~/.bash_profile" in first.stdout
    )

    again = _run(env, timeout=1800, args=("--version", current))
    assert again.returncode == 0, again.stdout + again.stderr
    assert f"Version {current} already installed" in again.stdout
    assert {p.name for p in bin_dir.iterdir()} == {"onex"}

    uv_bin = shutil.which("uv")
    if uv_bin is None:
        pytest.skip("building the upgrade wheel needs uv on PATH")
    # Bump the trailing number: 0.0.2 -> 0.0.3, 0.0.1.post1 -> 0.0.1.post2.
    trailing = re.search(r"(\d+)$", current)
    assert trailing, current
    newer = current[: trailing.start()] + str(int(trailing.group(1)) + 1)
    package = tmp_path / "newer-package"
    package.mkdir()
    (package / "pyproject.toml").write_text(
        (PACKAGE_DIR / "pyproject.toml")
        .read_text()
        .replace(f'version = "{current}"', f'version = "{newer}"')
    )
    wheels = tmp_path / "wheels"
    built = subprocess.run(
        [uv_bin, "build", "--wheel", "--out-dir", str(wheels), str(package)],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert built.returncode == 0, built.stderr
    # Dependency wheels built beside the customer wheel (an unreleased omnimarket)
    # are needed for the upgrade as well.
    for sibling in wheel.parent.glob("*.whl"):
        if not sibling.name.startswith("omninode_onex-"):
            shutil.copy2(sibling, wheels / sibling.name)
    upgraded = _run(
        {**env, "ONEX_INSTALL_FIND_LINKS": str(wheels)},
        timeout=1800,
        args=("--version", newer),
    )
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert f"Installed version: onex {current}." in upgraded.stdout
    assert f"onex {newer} is installed. It took" in upgraded.stdout
    assert f"omninode-onex=={newer}" in (home / ".onex" / "install.log").read_text()
    assert {p.name for p in bin_dir.iterdir()} == {"onex"}


def _build_customer_wheel(
    root: Path, wheels: Path, version: str, market: str
) -> list[str]:
    """Build omninode-onex at ``version`` on the omnimarket built from this commit."""
    text = (PACKAGE_DIR / "pyproject.toml").read_text(encoding="utf-8")
    text, versions = re.subn(
        r'^version = "[^"]*"$', f'version = "{version}"', text, flags=re.MULTILINE
    )
    text, pins = re.subn(r"omnimarket==[0-9a-z.]+", f"omnimarket=={market}", text)
    assert (versions, pins) == (1, 1)
    package = root / f"package-{version}"
    package.mkdir()
    (package / "pyproject.toml").write_text(text, encoding="utf-8")
    _build_wheel(package, wheels, root)
    return list(tomllib.loads(text)["project"]["dependencies"])


def _build_wheel(package: Path, wheels: Path, scratch: Path) -> None:
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(wheels), str(package)],
        env=os.environ | {"TMPDIR": str(scratch)},
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert built.returncode == 0, built.stderr


class _QuietIndex(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return None


# Saves a test sign-in, valid for an hour, with the installed onex's own store,
# the way onex login saves one. It runs in the installed Python because the
# sign-in code needs packages this test's own environment does not carry.
_STORE_TEST_SIGN_IN = """
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys

from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

default, environments = load_sign_in_environments()
env = environments[default]
StoreSignInSession(onex_home=Path(sys.argv[1])).save(
    ModelSignInSession(
        environment=env.name,
        issuer=env.issuer,
        client_id=env.client_id,
        email="fixture@example.test",
        subject="fixture-subject",
        token_endpoint=env.issuer + "/protocol/openid-connect/token",
        revocation_endpoint=env.issuer + "/protocol/openid-connect/revoke",
        access_token=SecretStr("fixture-access"),
        refresh_token=SecretStr("fixture-refresh"),
        access_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
)
"""


def _store_test_sign_in(tool_python: Path, home: Path, env: dict[str, str]) -> None:
    """A stored test sign-in in this HOME, saved by the installed onex's Python."""
    assert tool_python.is_file(), f"no installed Python at {tool_python}"
    done = subprocess.run(
        [str(tool_python), "-c", _STORE_TEST_SIGN_IN, str(home / ".onex")],
        env=env,
        cwd=home,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr


#: Made up. The server of the test takes any key and writes down which one it got.
_CONNECTION_KEY = "made-up-key-of-the-connection"
_PROVIDER_KEY = "made-up-key-of-the-provider"
#: Neither by name nor as the server lists them, so an order made anew is another one.
_MODELS = ["zebra-model", "apple-model"]
#: The tasks that ran, their steps and the usage of the day. The dashboard also serves other
#: topics about past tasks, such as metering, savings and quality. This test does not read them.
_DAY_TOTALS = "onex.snapshot.projection.usage-by-model-day.v1"
#: Each sums the calls of the day. A cost is null when no call had one.
_TOTALS = (
    "call_count",
    "unmeasured_call_count",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "measured_cost_usd",
)
_DASHBOARD_TOPICS = (
    "onex.snapshot.projection.delegation.decisions.v1",
    "onex.snapshot.projection.run-trace.v1",
    _DAY_TOTALS,
)
_ANSWER = (
    "### ANSWER\nNamed connections bind each endpoint to its own credential and selected "
    "models. A key is resolved only for its configured server. Separate identities "
    "prevent one endpoint from overwriting another server's configuration."
)

_Setup = dict[str, dict[str, Any]]


class _ModelServer(BaseHTTPRequestHandler):
    """A server that speaks the OpenAI API, for a real key check and a real task."""

    asked: list[tuple[str | None, str]]

    def log_message(self, format: str, *args: object) -> None:
        return None

    def _say(self, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._say({"object": "list", "data": [{"id": m} for m in sorted(_MODELS)]})

    def do_POST(self) -> None:
        model = json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
            "model"
        ]
        self.asked.append((self.headers.get("Authorization"), model))
        message = {"role": "assistant", "content": _ANSWER}
        self._say(
            {
                "id": "made-up",
                "object": "chat.completion",
                "model": model,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 17,
                    "completion_tokens": 40,
                    "total_tokens": 57,
                },
            }
        )


# Runs in the installed onex's Python: its own store reads the keys, as a task does.
_READ_KEYS = """
import asyncio, hashlib, json
from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore

async def main():
    store = LocalByokCredentialStore()
    keys = {
        name: hashlib.sha256((await store.get_secret(name)).encode()).hexdigest()
        for name in await store.list_keys()
        if name.startswith("cred_")
    }
    token = await store.get_secret("setup.dashboard.session")
    print(json.dumps({"keys": keys, "token": token}))

asyncio.run(main())
"""


def _setup_of(
    onex_run: Callable[..., subprocess.CompletedProcess[str]],
    tool_python: Path,
    env: dict[str, str],
) -> _Setup:
    """The saved keys, the model order and the dashboard data, as onex itself gives them."""
    home = Path(env["HOME"])
    read = subprocess.run(
        [str(tool_python), "-c", _READ_KEYS],
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert read.returncode == 0, read.stderr
    stored = json.loads(read.stdout)
    listed = onex_run("models", "list", "--json")
    assert listed.returncode == 0, listed.stderr
    connected = onex_run("models", "connections", "--json")
    assert connected.returncode == 0, connected.stderr
    order = {
        row["provider"]: row["models"]
        for row in map(json.loads, listed.stdout.splitlines())
        if row["models"]
    } | {
        row["connection_id"]: row["models"]
        for row in json.loads(connected.stdout)["connections"]
    }
    url = json.loads((home / ".onex" / "dashboard.json").read_text())["url"]
    rows = {}
    for topic in _DASHBOARD_TOPICS:
        request = urllib.request.Request(
            f"{url}/projection/{quote(topic, safe='')}",
            headers={"Authorization": f"Bearer {stored['token']}"},
        )
        with urllib.request.urlopen(request, timeout=60) as answer:
            rows[topic] = json.load(answer)["rows"]
    return {"saved keys": stored["keys"], "model order": order, "dashboard data": rows}


def _kept(topic: str, row: dict[str, Any], now: dict[str, Any]) -> bool:
    """Whether ``now`` still says what ``row`` said. The totals of a day only grow."""
    if topic != _DAY_TOTALS:
        return row.items() <= now.items()
    key = ("tenant_id", "usage_day", "model_id", "cost_tier_name")
    return all(row[name] == now[name] for name in key) and all(
        row[name] is None
        or (now.get(name) is not None and float(row[name]) <= float(now[name]))
        for name in _TOTALS
    )


def _lost(before: _Setup, after: _Setup) -> list[str]:
    """What is not as it was. A newer onex may add a row or a field to the dashboard."""
    lost = [
        what for what in ("saved keys", "model order") if before[what] != after[what]
    ]
    if not all(
        any(_kept(topic, row, now) for now in after["dashboard data"][topic])
        for topic, rows in before["dashboard data"].items()
        for row in rows
    ):
        lost.append("dashboard data")
    return lost


#: What each loss looks like in the store of a computer.
_LOSSES = {
    "saved keys": "UPDATE local_inference_credentials SET secret_value = 'another key' "
    "WHERE secret_ref LIKE 'cred_%'",
    "model order": "UPDATE local_byok_credential_models SET position = -position",
    "dashboard data": "DELETE FROM delegation_events",
}


def _plant_loss(home: Path, what: str) -> None:
    store = sqlite3.connect(
        home / ".omninode" / "delegation" / "delegation.sqlite", timeout=30
    )
    with store:
        assert store.execute(_LOSSES[what]).rowcount > 0, what
    store.close()


def _newest_release(answer: dict[str, Any]) -> str:
    """The newest release in what PyPI says of a package that people can install today."""
    offered: list[str] = [
        version
        for version, files in answer["releases"].items()
        if not Version(version).is_prerelease
        and any(f["packagetype"] == "bdist_wheel" and not f["yanked"] for f in files)
    ]
    assert offered, "PyPI names no release that is not yanked"
    return max(offered, key=Version)


def _real_home() -> dict[Path, int | None]:
    """When the settings of whoever runs this test were last written. None is read."""
    names = (
        ".onex/config.yaml",
        ".onex/credentials.json",
        ".onex/setup.json",
        ".omninode/delegation/bifrost_overrides.yaml",
    )
    paths = [Path.home() / name for name in names]
    return {path: path.stat().st_mtime_ns if path.exists() else None for path in paths}


def _day_total(calls: int, **other: float | None) -> dict[str, Any]:
    key = {"tenant_id": "t", "usage_day": "2026-12-29", "model_id": "zebra-model"}
    tokens = {"input_tokens": 17 * calls, "output_tokens": 40 * calls}
    costs = {"cost_usd": 0.1 * calls, "measured_cost_usd": 0.1 * (calls - 1)}
    counts = {"call_count": calls, "unmeasured_call_count": 1}
    return key | {"cost_tier_name": "cheap_cloud"} | counts | tokens | costs | other


@pytest.mark.unit
@pytest.mark.parametrize(
    ("what", "now", "lost"),
    [
        ("saved keys", {"a": "1", "b": "2"}, []),
        ("saved keys", {"a": "1", "b": "9"}, ["saved keys"]),
        ("saved keys", {"a": "1"}, ["saved keys"]),
        ("model order", {"p": ["y", "x"]}, ["model order"]),
        ("model order", {}, ["model order"]),
        ("dashboard data", {"t": [{"id": 2}, {"id": 1, "cost": 5, "new": 0}]}, []),
        ("dashboard data", {"t": [{"id": 1, "cost": 0}]}, ["dashboard data"]),
        ("dashboard data", {"t": []}, ["dashboard data"]),
        # onex setup may test a model again, and that call adds to the day's totals.
        ("dashboard data", {_DAY_TOTALS: [_day_total(calls=4)]}, []),
        ("dashboard data", {_DAY_TOTALS: [_day_total(calls=2)]}, ["dashboard data"]),
        ("dashboard data", {_DAY_TOTALS: []}, ["dashboard data"]),
        *(
            (
                "dashboard data",
                {_DAY_TOTALS: [_day_total(calls=3, **{name: fell})]},
                ["dashboard data"],
            )
            for name, fell in (
                ("call_count", 2),
                ("unmeasured_call_count", 0),
                ("input_tokens", 50),
                ("output_tokens", 119),
                ("cost_usd", 0.2),
                ("cost_usd", None),
                ("measured_cost_usd", 0.1),
                ("measured_cost_usd", None),
            )
        ),
    ],
)
def test_the_comparison_of_two_setups_names_each_loss(
    what: str, now: dict[str, Any], lost: list[str]
) -> None:
    """The control of the real update below: a comparison that sees no loss proves none."""
    before: _Setup = {
        "saved keys": {"a": "1", "b": "2"},
        "model order": {"p": ["x", "y"]},
        "dashboard data": {
            "t": [{"id": 1, "cost": 5}],
            _DAY_TOTALS: [_day_total(calls=3)],
        },
    }
    if what == "dashboard data":
        now = before[what] | now
    assert _lost(before, before | {what: now}) == lost


@pytest.mark.unit
@pytest.mark.parametrize(
    ("releases", "newest"),
    [
        ({"0.0.9": [False], "0.0.10": [False], "0.0.2": [False]}, "0.0.10"),
        ({"0.0.9": [False], "0.0.10": [True]}, "0.0.9"),
        ({"0.0.9": [False], "0.0.10": []}, "0.0.9"),
        ({"0.0.9": [False], "0.0.10rc1": [False]}, "0.0.9"),
        ({"0.0.1": [False], "0.0.1.post2": [False]}, "0.0.1.post2"),
        ({"0.0.9": [True]}, None),
        ({}, None),
    ],
)
def test_the_real_update_starts_from_the_newest_release_that_is_not_yanked(
    releases: dict[str, list[bool]], newest: str | None
) -> None:
    """L5: a text order, a yanked release or an empty answer would pick a wrong start."""
    answer = {
        "releases": {
            version: [{"packagetype": "bdist_wheel", "yanked": y} for y in yanked]
            for version, yanked in releases.items()
        }
    }
    if newest is None:
        with pytest.raises(AssertionError, match="names no release"):
            _newest_release(answer)
    else:
        assert _newest_release(answer) == newest


@pytest.mark.e2e
@pytest.mark.release_proof
def test_onex_update_for_real(tmp_path: Path) -> None:
    """Install, then update with the installed ``onex``: real uv, real packages.

    Needs ONEX_TEST_ONEX_WHEEL with the omnimarket wheel of this commit beside
    it, or ``build``, and then the test builds that wheel. ONEX_TEST_UPDATE_FROM names
    the release on PyPI to start from; ``newest`` reads which one that is from PyPI. A
    run that must be complete and names none starts from ``newest``. Any other run
    without it builds the older version here too, on the same omnimarket as the newer
    one, and shows how onex updates but not that the data of a release is kept.
    ONEX_TEST_EVIDENCE names a file to write what was observed to.
    """
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if not supplied:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("Installer e2e requires ONEX_TEST_ONEX_WHEEL")
        pytest.skip("Installer e2e requires ONEX_TEST_ONEX_WHEEL")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    if supplied == "build":
        _build_wheel(REPO_ROOT, wheels, tmp_path)
    else:
        for built in Path(supplied).resolve().parent.glob("omnimarket-*.whl"):
            shutil.copy2(built, wheels / built.name)
    (market_wheel,) = wheels.glob("omnimarket-*.whl")
    with zipfile.ZipFile(market_wheel) as archive:
        assert any("node_onex_update_effect/cli.py" in n for n in archive.namelist())
    market = market_wheel.name.split("-")[1]
    released = os.environ.get("ONEX_TEST_UPDATE_FROM")
    if not released and os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
        released = "newest"
    if released == "newest":
        address = "https://pypi.org/pypi/omninode-onex/json"
        with urllib.request.urlopen(address, timeout=60) as answer:
            released = _newest_release(json.load(answer))
    old, new = released or "0.0.900", "0.0.901"
    real_home = _real_home()
    if not released:
        _build_customer_wheel(tmp_path, wheels, old, market)

    home = tmp_path / "home"
    home.mkdir()
    # No uv either, so the installer keeps a private one, and under a custom
    # data directory, which the update has to find again.
    data = home / "custom" / "data"
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    path = os.pathsep.join(
        entry
        for entry in _path_without_onex().split(os.pathsep)
        if not (Path(entry) / "uv").exists()
    )
    env = {
        "HOME": str(home),
        "TMPDIR": str(scratch),
        "XDG_DATA_HOME": str(data),
        "ONEX_STATE_DIR": str(home / "state"),
        "PATH": path,
        "SHELL": "/bin/bash",
        "ONEX_INSTALL_FIND_LINKS": str(wheels),
    }
    installed = _run(env, timeout=1800, args=("--version", old))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (data / "omninode" / "uv" / "uv").is_file(), installed.stderr
    assert not (home / ".local" / "share" / "omninode").exists()
    onex = home / "custom" / "bin" / "onex"
    assert onex.exists(), installed.stderr
    env["PATH"] = f"{onex.parent}{os.pathsep}{path}"

    def onex_run(*args: str, key: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(onex), *args],
            env=env,
            cwd=home,
            input=key,
            capture_output=True,
            text=True,
            check=False,
            timeout=1800,
        )

    def dashboard_pid() -> int:
        record = home / ".onex" / "dashboard.json"
        return int(json.loads(record.read_text(encoding="utf-8"))["pid"])

    def settings_files() -> dict[str, bytes]:
        """L6: the settings files and the sign-in, byte for byte."""
        folder = home / ".onex"
        files = [*folder.glob("*.y*ml"), folder / "credentials.json"]
        return {file.name: file.read_bytes() for file in files if file.is_file()}

    before_version = onex_run("--version").stdout.strip()
    # Every onex command needs a sign-in (amendment 8), so a stored test
    # sign-in goes into this HOME first, the way onex login stores one.
    tool_python = data / "uv" / "tools" / "omninode-onex" / "bin" / "python"
    _store_test_sign_in(tool_python, home, env)
    asked: list[tuple[str | None, str]] = []
    models = ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Models", (_ModelServer,), {"asked": asked})
    )
    threading.Thread(target=models.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{models.server_address[1]}"
    setup: tuple[str, ...] = ("setup", "--no-interactive", "--yes", "--json")
    setup += ("--workspace", str(home / "work"))
    choices: tuple[str, ...] = ("--component", "delegation", "--component", "dashboard")
    choices += ("--connection", "made-up-server", "--provider", "openai_compatible")
    choices += ("--model", ",".join(_MODELS), "--url", address)
    added: tuple[str, ...] = ("models", "add", "openai_compatible", "--url", address)
    added += ("--model", _MODELS[0], "--model", _MODELS[1])
    task = ("delegate", "Explain why named connections keep endpoints independent.")
    try:
        for args, key in (
            (("local", "init"), ""),
            (("dashboard", "start"), ""),
            ((*setup, *choices), _CONNECTION_KEY),
            (added, _PROVIDER_KEY),
            (task, ""),
        ):
            done = onex_run(*args, key=key)
            assert done.returncode == 0, (args, done.stdout, done.stderr)
        before = _setup_of(onex_run, tool_python, env)
        assert len(set(before["saved keys"].values())) == 2, before["saved keys"]
        assert before["model order"] == {
            "openai_compatible": _MODELS,
            "made-up-server": _MODELS,
        }
        assert all(before["dashboard data"].values()), before["dashboard data"]
        old_pid = dashboard_pid()
        settings = home / ".onex" / "w1-setting.yaml"
        settings.write_text("kept: true\n", encoding="utf-8")
        kept = settings_files()
        assert {"config.yaml", "credentials.json", settings.name} <= set(kept)

        requires = _build_customer_wheel(tmp_path, wheels, new, market)
        package = tmp_path / "index" / "omninode-onex"
        (package / new).mkdir(parents=True)
        (package / "json").write_text(json.dumps({"info": {"version": new}}))
        (package / new / "json").write_text(
            json.dumps({"info": {"version": new, "requires_dist": requires}})
        )
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(_QuietIndex, directory=str(package.parent))
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        update = (
            "update",
            "--index-url",
            f"http://127.0.0.1:{server.server_address[1]}",
            "--find-links",
            str(wheels),
        )
        try:
            updated = onex_run(*update, "--yes")
            again = onex_run(*update, "--yes")
        finally:
            server.shutdown()
            server.server_close()
        assert updated.returncode == 0, (updated.stdout, updated.stderr)
        # Amended 2026-12-08 (amendment 6, AC32): the installer's look.
        assert f"Installed version: onex {old}." in updated.stdout
        assert f"Updated to onex {new}. Your settings and login stay." in updated.stdout
        assert "dashboard was restarted" in updated.stdout, updated.stderr
        assert again.returncode == 0, again.stderr
        assert f"Version {new} already installed" in again.stdout
        after_version = onex_run("--version").stdout.strip()
        assert new in after_version, after_version
        new_pid = dashboard_pid()
        assert new_pid != old_pid
        assert onex_run("dashboard", "status").returncode == 0
        assert settings_files() == kept

        repeated = onex_run(*setup)
        assert repeated.returncode == 0, repeated.stdout + repeated.stderr
        after = _setup_of(onex_run, tool_python, env)
        assert _lost(before, after) == []
        assert settings_files() == kept
        # Each of the two keys still goes to its server.
        for args, key in (
            (task, _CONNECTION_KEY),
            (("models", "test", "openai_compatible", "--json"), _PROVIDER_KEY),
        ):
            done = onex_run(*args)
            assert done.returncode == 0, (args, done.stdout, done.stderr)
            assert asked[-1] == (f"Bearer {key}", _MODELS[0])
        # The control: each loss, planted in this same setup, is seen.
        for number, what in enumerate(_LOSSES, start=1):
            _plant_loss(home, what)
            seen = _lost(before, _setup_of(onex_run, tool_python, env))
            assert seen == list(_LOSSES)[:number]
        assert _real_home() == real_home
    finally:
        models.shutdown()
        models.server_close()
        if onex_run("dashboard", "stop").returncode:
            with suppress(OSError, ValueError):
                os.kill(dashboard_pid(), signal.SIGTERM)
        shutil.rmtree(wheels)

    evidence = os.environ.get("ONEX_TEST_EVIDENCE")
    if evidence:
        Path(evidence).write_text(
            json.dumps(
                {
                    "installed_before": before_version,
                    "installed_after": after_version,
                    "dashboard_pid_before": old_pid,
                    "dashboard_pid_after": new_pid,
                    "settings_files_unchanged": sorted(kept),
                    "saved_keys_unchanged": sorted(after["saved keys"]),
                    "model_order_unchanged": after["model order"],
                    "dashboard_rows_unchanged": {
                        topic: len(rows)
                        for topic, rows in before["dashboard data"].items()
                    },
                    "planted_losses_seen": list(_LOSSES),
                    "update_output": updated.stdout.splitlines(),
                    "second_run_output": again.stdout.splitlines(),
                    "omnimarket_wheel": market_wheel.name,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


@pytest.mark.unit
def test_the_last_line_sends_the_customer_to_the_docs() -> None:
    """Amended 2026-12-08 (amendment 6, AC25): the install ends on the docs
    address from installer.json, after `onex` is named as the way to start."""
    docs = json.loads(INSTALLER_REQUEST.read_text(encoding="utf-8"))["docs_url"]
    assert _script_value("DOCS_URL") == docs
    last = [
        line
        for line in SCRIPT_TEXT.splitlines()
        if "For more information visit" in line
    ]
    assert last == ['    tell "For more information visit $DOCS_URL"'], last
    assert "To start:  onex" in SCRIPT_TEXT
