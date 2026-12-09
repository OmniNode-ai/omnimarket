# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex update``, run through the real command (OMN-25070).

The command runs against a uv tool environment on disk, a stand-in ``uv`` that
rewrites it, and a package index served on loopback.

Failure modes each test catches: an up-to-date or newer onex reinstalled or
moved backwards; ``--check`` or a declined prompt changing anything; the change
list missing or wrong; settings or login touched; an unreachable or malformed
index treated as an answer; a developer or pipx install overwritten; no uv, or
only the installer's private uv; a failed install reported as success, or
without saying what is installed now; an install that left the old version or a
broken onex; packages a person added to the tool dropped or silently replaced;
a dashboard from the old onex left running, or a stopped one started.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner, Result

from omnimarket.nodes.node_onex_update_effect import cli as update_cli
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update

pytestmark = pytest.mark.unit

OLD = "0.0.1.post2"
NEW = "0.0.2"
SETTINGS = {"config.yaml": b"theme: dark\n", "credentials.json": b'{"x": 1}\n'}

_FAKE_UV = """#!{python}
import os, pathlib, shutil, sys
state = pathlib.Path({state!r})
env = pathlib.Path({env!r})
if sys.argv[1:] == ["--version"]:
    print("uv 0.13.8 (stand-in)")
    sys.exit(0)
with (state / "uv.dirs").open("a") as dirs:
    dirs.write(os.environ.get("UV_TOOL_DIR", "-") + "\\n")
    dirs.write(os.environ.get("UV_TOOL_BIN_DIR", "-") + "\\n")
with (state / "uv.log").open("a") as log:
    log.write("\\t".join(sys.argv[1:]) + "\\n")
print("Resolved 3 packages in 9ms", file=sys.stderr)
if (state / "uv.fails").exists():
    sys.exit(2)
if not (state / "uv.noop").exists():
    version = sys.argv[-1].split("==")[1]
    site = env / "lib" / "python3.12" / "site-packages"
    for old in site.glob("omninode_onex-*.dist-info"):
        shutil.move(old, state / ("replaced-" + old.name))
    info = site / f"omninode_onex-{{version}}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: omninode-onex\\nVersion: {{version}}\\n")
"""

_FAKE_ONEX = """#!/bin/sh
echo "$*" >> {state}/onex.log
if [ "$1" = "dashboard" ] && [ -e {state}/dashboard.broken ]; then exit 1; fi
"""


# A stand-in for the installed omnibase_core: root help is metadata and always
# answers, while loading ``models`` can fail, as a broken release would.
_FAKE_CORE = """
import os

import click


class _Lazy(click.Group):
    def list_commands(self, ctx):
        return ["models", "setup"]

    def get_command(self, ctx, name):
        if name == "models" and os.path.exists(os.environ["FAKE_BROKEN"]):
            raise ImportError("No module named 'gone'")
        return click.Command(name)


cli = _Lazy()
"""


def _tool_python(root: Path, path: Path, broken: Path) -> None:
    """The tool environment's python, with the stand-in core on its path."""
    package = root / "fakecore" / "omnibase_core"
    (package / "cli").mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text("")
    (package / "cli" / "__init__.py").write_text("")
    (package / "cli" / "cli_commands.py").write_text(_FAKE_CORE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f"PYTHONPATH='{root / 'fakecore'}' FAKE_BROKEN='{broken}' "
        f"exec '{sys.executable}' \"$@\"\n"
    )
    path.chmod(0o755)


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return None


class Machine:
    """One home with a uv-installed onex, a stand-in uv and an index."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> None:
        self.root = root
        self.url = url
        self.home = root / "home"
        self.env = self.home / ".local/share/uv/tools/omninode-onex"
        self.state = root / "state"
        self.path = root / "path"
        self.index = root / "index"
        site = self.env / "lib/python3.12/site-packages"
        for directory in (site, self.env / "bin", self.state, self.path, self.index):
            directory.mkdir(parents=True)
        for name, version in (
            ("omninode_onex", OLD),
            ("omnimarket", "0.4.333"),
            ("omnibase_core", "0.47.76"),
        ):
            info = site / f"{name}-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(
                f"Name: {name.replace('_', '-')}\nVersion: {version}\n"
            )
        self.receipt('{ name = "omninode-onex", specifier = "==0.0.1.post2" }')
        self._executable(self.env / "bin" / "onex", _FAKE_ONEX.format(state=self.state))
        _tool_python(root, self.env / "bin" / "python", self.state / "command.broken")
        self.add_uv(self.path / "uv")
        onex = self.home / ".onex"
        onex.mkdir()
        for name, content in SETTINGS.items():
            (onex / name).write_bytes(content)
        self.publish(NEW)
        monkeypatch.setattr(sys, "prefix", str(self.env))
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("PATH", str(self.path))

    @staticmethod
    def _executable(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    def add_uv(self, path: Path) -> None:
        self._executable(
            path,
            _FAKE_UV.format(
                python=sys.executable, state=str(self.state), env=str(self.env)
            ),
        )

    def receipt(self, *requirements: str) -> None:
        (self.env / "uv-receipt.toml").write_text(
            f"[tool]\nrequirements = [{', '.join(requirements)}]\n"
        )

    def publish(self, latest: str, *others: str) -> None:
        package = self.index / "omninode-onex"
        for version in (latest, *others):
            (package / version).mkdir(parents=True, exist_ok=True)
            (package / version / "json").write_text(
                json.dumps(
                    {
                        "info": {
                            "version": version,
                            "requires_dist": [
                                "omnimarket==0.4.340",
                                "omnibase-core==0.47.76",
                                "omninode-claude==0.28.0",
                                "requests>=2",
                            ],
                        }
                    }
                )
            )
        (package / "json").write_text(json.dumps({"info": {"version": latest}}))

    def installed(self) -> str:
        (info,) = (self.env / "lib/python3.12/site-packages").glob(
            "omninode_onex-*.dist-info"
        )
        return info.name.removeprefix("omninode_onex-").removesuffix(".dist-info")

    def log(self, name: str) -> list[str]:
        path = self.state / name
        return path.read_text().splitlines() if path.exists() else []

    def settings(self) -> dict[str, bytes]:
        return {name: (self.home / ".onex" / name).read_bytes() for name in SETTINGS}

    def run(self, *args: str, stdin: str = "") -> Result:
        return CliRunner().invoke(
            update_cli.update_command,
            ["--index-url", self.url, *args],
            input=stdin,
        )


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Machine]:
    index = tmp_path / "index"
    index.mkdir()
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Quiet, directory=str(index))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    index.rmdir()
    try:
        yield Machine(
            tmp_path, monkeypatch, f"http://127.0.0.1:{server.server_address[1]}"
        )
    finally:
        server.shutdown()
        server.server_close()


def test_an_update_shows_what_changes_and_keeps_settings(machine: Machine) -> None:
    # Amended 2026-12-08 (amendment 6, AC32): the package list moved from the
    # screen to ~/.onex/install.log, as in the installer.
    result = machine.run()
    assert result.exit_code == 0, result.output
    log = (machine.home / ".onex" / "install.log").read_text()
    assert f"omninode-onex    {OLD} -> {NEW}" in log
    assert "omnimarket       0.4.333 -> 0.4.340" in log
    assert "omninode-claude  new -> 0.28.0" in log
    assert "omnibase-core " not in log  # unchanged
    assert "requests" not in log  # not a pin
    assert "omnimarket" not in result.output
    assert "Your settings and login stay" in result.output
    assert f"Updated to onex {NEW}." in result.output
    assert machine.log("uv.log") == [
        "\t".join(
            [
                "tool",
                "install",
                "--python",
                "3.12",
                "--no-build",
                f"omninode-onex=={NEW}",
            ]
        )
    ]
    assert machine.installed() == NEW
    assert machine.settings() == SETTINGS


@pytest.mark.parametrize(
    ("latest", "args", "said"),
    [
        (OLD, (), f"Version {OLD} already installed"),
        ("0.0.1.post1", (), "is newer than"),
        (NEW, ("--to", "0.0.1"), "is newer than"),
        (NEW, ("--check",), "Run onex update to update."),
    ],
)
def test_nothing_is_installed(
    machine: Machine, latest: str, args: tuple[str, ...], said: str
) -> None:
    machine.publish(latest, "0.0.1")
    result = machine.run(*args)
    assert result.exit_code == 0, result.output
    assert said in result.output
    assert machine.log("uv.log") == []
    assert machine.installed() == OLD


@pytest.mark.parametrize(("answer", "installs"), [("n\n", 0), ("\n", 1)])
def test_a_person_is_asked_before_the_update(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, answer: str, installs: int
) -> None:
    monkeypatch.setattr(update_cli, "_a_person_is_there", lambda: True)
    result = machine.run(stdin=answer)
    assert result.exit_code == 0, result.output
    assert f"Update to onex {NEW}? [Y/n]" in result.output
    assert len(machine.log("uv.log")) == installs


class _Terminal:
    """A stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("term", "asks"),
    [("xterm-256color", True), ("dumb", False), ("DUMB", False)],
)
def test_a_dumb_terminal_is_no_terminal(
    monkeypatch: pytest.MonkeyPatch, term: str, asks: bool
) -> None:
    """TERM=dumb cannot show a question, so it is treated as no terminal at all,
    the same as when stdin is not a terminal (OMN-25070 0.0.4, item B2)."""
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    monkeypatch.setenv("TERM", term)
    assert update_cli._a_person_is_there() is asks


def test_a_missing_term_still_asks_in_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(sys, "stdout", _Terminal())
    monkeypatch.delenv("TERM", raising=False)
    assert update_cli._a_person_is_there() is True


@pytest.mark.parametrize("answer", [None, "<html>", '{"info": {}}'])
def test_an_index_with_no_usable_answer_changes_nothing(
    machine: Machine, answer: str | None
) -> None:
    latest = machine.index / "omninode-onex" / "json"
    if answer is None:
        latest.rename(machine.state / "withdrawn")
    else:
        latest.write_text(answer)
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "Could not read the latest onex version" in result.output
    assert machine.log("uv.log") == []


@pytest.mark.parametrize("receipt", [None, '{ name = "omnibase-core" }'])
def test_an_onex_the_installer_did_not_install_is_left_alone(
    machine: Machine, receipt: str | None
) -> None:
    if receipt is None:
        (machine.env / "uv-receipt.toml").rename(machine.state / "receipt")
    else:
        machine.receipt(receipt)
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "was not installed by the onex installer" in result.output
    assert "curl -fsSL https://dev.omninode.ai/install.sh | bash" in result.output
    assert machine.log("uv.log") == []


def test_without_uv_the_installer_is_named(machine: Machine) -> None:
    (machine.path / "uv").rename(machine.state / "uv.aside")
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "uv was not found" in result.output
    assert "install.sh" in result.output
    # uv never ran, so there is no install.log to send anyone to.
    assert "Details:" not in result.output
    assert machine.installed() == OLD


def test_the_installers_private_uv_is_used(machine: Machine) -> None:
    (machine.path / "uv").rename(machine.state / "uv.aside")
    machine.add_uv(machine.home / ".local/share/omninode/uv/uv")
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert machine.installed() == NEW


def test_the_private_uv_is_found_under_a_custom_data_directory(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With XDG_DATA_HOME set, uv keeps the tool and the installer keeps its
    private uv under that directory, not under ~/.local/share."""
    data = machine.root / "xdg-data"
    env = data / "uv" / "tools" / "omninode-onex"
    env.parent.mkdir(parents=True)
    machine.env.rename(env)
    machine.env = env
    monkeypatch.setattr(sys, "prefix", str(env))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    (machine.path / "uv").rename(machine.state / "uv.aside")
    machine.add_uv(data / "omninode" / "uv" / "uv")
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert machine.installed() == NEW


def test_a_failed_install_says_what_is_still_installed(machine: Machine) -> None:
    (machine.state / "uv.fails").touch()
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert f"onex {OLD} is still installed" in result.output
    assert "Updated to" not in result.output


@pytest.mark.parametrize(
    ("fault", "said"),
    # Amended 2026-12-08 (OMN-26620 amendment 25, AC167): the broken command's own words are in the log.
    [
        ("uv.noop", f"still {OLD}"),
        ("command.broken", "one of its commands cannot start"),
    ],
)
def test_an_install_that_did_not_work_is_not_reported_as_done(
    machine: Machine, fault: str, said: str
) -> None:
    (machine.state / fault).touch()
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert said in result.output
    assert "Updated to" not in result.output


def test_packages_added_to_the_tool_are_kept(machine: Machine) -> None:
    machine.receipt(
        '{ name = "omninode-onex", specifier = "==0.0.1.post2" }',
        '{ name = "some-plugin", specifier = ">=1.0", extras = ["cli"] }',
    )
    result = machine.run()
    assert result.exit_code == 0, result.output
    (call,) = machine.log("uv.log")
    assert "--with\tsome-plugin[cli]>=1.0" in call


def test_an_added_package_that_cannot_be_carried_stops_the_update(
    machine: Machine,
) -> None:
    machine.receipt(
        '{ name = "omninode-onex" }',
        '{ name = "my-plugin", directory = "/somewhere/my-plugin" }',
    )
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "my-plugin" in result.output
    assert machine.log("uv.log") == []


@pytest.mark.parametrize("running", [True, False])
def test_only_a_running_dashboard_is_restarted(machine: Machine, running: bool) -> None:
    done = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    done.wait()
    (machine.home / ".onex/dashboard.json").write_text(
        json.dumps({"pid": os.getpid() if running else done.pid})
    )
    result = machine.run()
    assert result.exit_code == 0, result.output
    dashboard = [line for line in machine.log("onex.log") if "dashboard" in line]
    assert dashboard == (["dashboard stop", "dashboard start"] if running else [])


def test_a_dashboard_that_will_not_restart_is_a_warning(machine: Machine) -> None:
    (machine.home / ".onex/dashboard.json").write_text(json.dumps({"pid": os.getpid()}))
    (machine.state / "dashboard.broken").touch()
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert "Run `onex dashboard start`" in result.output


def test_the_installer_and_the_update_load_commands_the_same_way() -> None:
    from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
        HandlerOnexInstallerRender,
    )
    from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
        ModelOnexInstallerRequest,
    )
    from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update

    root = Path(__file__).resolve().parents[3]
    request = ModelOnexInstallerRequest.model_validate_json(
        (root / "packages/omninode-onex/installer.json").read_text()
    )
    script = HandlerOnexInstallerRender().handle(request).script
    assert f"COMMAND_LOAD_PROBE='{handler_onex_update.COMMAND_LOAD_PROBE}'" in script


def test_the_update_accepts_the_uv_the_installer_accepts() -> None:
    pins = Path(__file__).resolve().parents[3] / "packages/omninode-onex/installer.json"
    declared = json.loads(pins.read_text(encoding="utf-8"))["uv_min_version"]
    assert declared == handler_onex_update.UV_MIN_VERSION


def test_the_update_installs_under_the_installers_python() -> None:
    from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update

    root = Path(__file__).resolve().parents[3]
    pinned = json.loads((root / "packages/omninode-onex/installer.json").read_text())
    assert pinned["python"] == handler_onex_update.PYTHON
    assert pinned["package"] == handler_onex_update.PACKAGE
    # AC32: onex update sends people to the docs the installer names.
    assert pinned["docs_url"] == handler_onex_update.DOCS_URL


def test_the_update_installs_where_this_onex_is(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell without the install's XDG_DATA_HOME must not make a second onex."""
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    monkeypatch.delenv("UV_TOOL_BIN_DIR", raising=False)
    launchers = machine.root / "elsewhere" / "bin"
    (machine.env / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "omninode-onex" }]\n'
        f'entrypoints = [{{ name = "onex", install-path = "{launchers}/onex" }}]\n'
    )
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert machine.log("uv.dirs") == [str(machine.env.parent), str(launchers)]


def test_a_version_typed_another_way_is_still_the_version(machine: Machine) -> None:
    result = machine.run("--to", f"v{NEW}")
    assert result.exit_code == 0, result.output
    assert f"Updated to onex {NEW}." in result.output
    assert machine.installed() == NEW
    assert machine.log("uv.log")[-1].endswith(f"omninode-onex=={NEW}")


def test_a_uv_older_than_the_installer_accepts_is_not_used(machine: Machine) -> None:
    old = '#!/bin/sh\n[ "$1" = --version ] && echo "uv 0.4.0" && exit 0\nexit 2\n'
    machine._executable(machine.path / "uv", old)
    machine.add_uv(machine.home / ".local/share/omninode/uv/uv")
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert machine.installed() == NEW


def test_an_old_uv_and_no_other_names_the_installer(machine: Machine) -> None:
    old = '#!/bin/sh\n[ "$1" = --version ] && echo "uv 0.4.0" && exit 0\nexit 2\n'
    machine._executable(machine.path / "uv", old)
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "older than 0.8.0" in result.output
    assert "https://dev.omninode.ai/install.sh" in result.output
    assert machine.installed() == OLD


@pytest.mark.parametrize("args", [(), ("--to", NEW)])
def test_a_proxy_onex_cannot_use_is_said_plainly(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    def refuse(url: str, **_: object) -> None:
        # What httpx raises for ALL_PROXY=socks5://... without socksio.
        raise ImportError(
            "Using SOCKS proxy, but the 'socksio' package is not installed."
        )

    monkeypatch.setattr(httpx, "get", refuse)
    result = machine.run(*args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "SOCKS proxy" in result.output
    assert "nothing was changed" in result.output.lower()
    assert "socksio" not in result.output
    assert machine.log("uv.log") == []


def _way_back(machine: Machine) -> list[str]:
    # Amended 2026-12-08 (OMN-26620 amendment 25, AC167): the way back names the person's tool
    # folders, so it is kept in ~/.onex/logs/onex.log and no longer shown.
    log = (machine.home / ".onex" / "logs" / "onex.log").read_text(encoding="utf-8")
    line = " ".join(log.split()).split("Go back with: ", 1)[1]
    return shlex.split(line)


def test_the_way_back_names_the_uv_that_was_used(machine: Machine) -> None:
    (machine.state / "command.broken").write_text("")
    result = machine.run()
    assert result.exit_code == 1, result.output
    words = _way_back(machine)
    uv = words.index(str(machine.path / "uv"))
    assert words[uv + 1 : uv + 3] == ["tool", "install"]


def test_the_way_back_can_be_pasted_as_it_is(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The printed way back reinstalls the old onex in the same place, with
    the packages the person added, even when the uv path has a space."""
    monkeypatch.delenv("UV_TOOL_DIR", raising=False)
    monkeypatch.delenv("UV_TOOL_BIN_DIR", raising=False)
    uv = machine.root / "my tools" / "uv"
    machine.add_uv(uv)
    monkeypatch.setenv("PATH", str(uv.parent))
    launchers = machine.root / "elsewhere" / "bin"
    (machine.env / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "omninode-onex", specifier = "==0.0.1.post2" },'
        ' { name = "some-plugin", specifier = ">=1.0", extras = ["cli"] }]\n'
        f'entrypoints = [{{ name = "onex", install-path = "{launchers}/onex" }}]\n'
    )
    (machine.state / "command.broken").write_text("")
    result = machine.run()
    assert result.exit_code == 1, result.output
    words = _way_back(machine)
    assert words[:3] == [
        f"UV_TOOL_BIN_DIR={launchers}",
        f"UV_TOOL_DIR={machine.env.parent}",
        str(uv),
    ], words
    assert words[words.index("--with") : words.index("--with") + 2] == [
        "--with",
        "some-plugin[cli]>=1.0",
    ]
    assert words[-1] == f"omninode-onex=={OLD}"


def test_a_socks_proxy_message_names_every_variable_that_sets_it(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(url: str, **_: object) -> None:
        raise ImportError(
            "Using SOCKS proxy, but the 'socksio' package is not installed."
        )

    monkeypatch.setattr(httpx, "get", refuse)
    result = machine.run()
    assert result.exit_code == 1, result.output
    text = " ".join(result.output.split())
    for name in ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        assert name in text, name


# OMN-25070 AC32 (spec amendment 6, 2026-12-08): onex update keeps what it does
# and takes the installer's look, as the approved mock-up shows. Failure modes:
# the old "What changes" table or "onex is now" line still printed; uv's own
# lines on screen instead of in ~/.onex/install.log; --check or an up-to-date
# onex shown another way than the installer shows it; the look changed but the
# install, settings or way back lost.

_DOCS_LINE = "For what changed visit https://dev.omninode.ai/docs"


def _screen(output: str) -> list[str]:
    return [" ".join(line.split()) for line in output.splitlines() if line.strip()]


def test_onex_update_screen_and_behaviour(machine: Machine) -> None:
    result = machine.run()
    assert result.exit_code == 0, result.output
    assert _screen(result.output) == [
        f"Installed version: onex {OLD}.",
        f"Updating onex to version: {NEW}",
        _screen(result.output)[2],
        f"Updated to onex {NEW}. Your settings and login stay.",
        _DOCS_LINE,
    ], result.output
    assert re.fullmatch(r"\S+ 100%", _screen(result.output)[2]), result.output
    assert machine.log("uv.log") == [
        "\t".join(
            [
                "tool",
                "install",
                "--python",
                "3.12",
                "--no-build",
                f"omninode-onex=={NEW}",
            ]
        )
    ]
    assert machine.installed() == NEW
    assert machine.settings() == SETTINGS
    log = (machine.home / ".onex" / "install.log").read_text()
    assert "Resolved 3 packages" in log, log
    assert f"omninode-onex=={NEW}" in log, log


def test_onex_update_screen_and_behaviour_check(machine: Machine) -> None:
    result = machine.run("--check")
    assert result.exit_code == 0, result.output
    assert _screen(result.output) == [
        f"Installed version: onex {OLD}.",
        f"Latest version: onex {NEW}.",
        "Run onex update to update.",
    ], result.output
    assert machine.log("uv.log") == []
    assert machine.installed() == OLD


def test_onex_update_screen_and_behaviour_already_current(machine: Machine) -> None:
    machine.publish(OLD)
    for args in ((), ("--check",)):
        result = machine.run(*args)
        assert result.exit_code == 0, result.output
        assert _screen(result.output) == [f"Version {OLD} already installed"], args
    assert machine.log("uv.log") == []


def test_onex_update_screen_and_behaviour_failure_keeps_the_reason(
    machine: Machine,
) -> None:
    (machine.state / "uv.fails").touch()
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert f"onex {OLD} is still installed" in result.output
    assert "Details: ~/.onex/install.log" in result.output
    assert "Resolved 3 packages" in (machine.home / ".onex" / "install.log").read_text()
