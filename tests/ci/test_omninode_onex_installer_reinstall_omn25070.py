# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Re-install handling and the interactive look of the rendered installer (OMN-25070).

The real rendered script is piped into bash against a stand-in ``uv`` and the
``onex`` it "installs", so each case is offline and exact.

Failure modes each test catches: a foreign ``onex`` elsewhere on PATH installed
over or shadowed silently, or changed; our own launcher mistaken for a foreign
one; an older or equal install not reported for what it is; a newer install
downgraded; post-releases compared as text; a dashboard served by an older
``onex`` left running, a stopped one started, or a current one restarted; a
failed dashboard restart failing a good install; an interactive terminal without
the header, step rail, ready card or the Open now / Later choice; Later or a
non-terminal run launching ``onex``; box drawing or colour where the terminal
cannot show it; and the header logo drifting from the TUI's wordmark.

Amended 2026-12-08 (OMN-25070 amendment 6): the header card, step rail and
Open now / Later card are replaced by the opencode-style screens (AC25, AC30),
so those cases now check that a terminal shows the one bar and the logo and
never launches onex. The script pins no version: each machine serves a local
package index whose latest is the version under test.

Amended 2026-12-24 (OMN-26620 AC228): uv prepares the new onex in a folder of its own, so the
stand-in makes a whole environment where it is told to, and launchers are links, as uv's are.
The real uv is in tests/e2e/test_onex_install_keeps_onex_omn26620_e2e.py.

Amended 2026-12-25 (OMN-26620 AC235): in a terminal the install line now asks with a menu, and the new onex
is named in one line, "onex <version> is installed.", as the approved screens show it. A
terminal that cannot show a menu (no colour, no UTF-8) gets plain lines without a bar.
"""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUEST = ModelOnexInstallerRequest.model_validate_json(
    (REPO_ROOT / "packages" / "omninode-onex" / "installer.json").read_text(
        encoding="utf-8"
    )
)
TOOLS = (
    "bash", "curl", "tar", "mktemp", "awk", "sed", "grep", "uname", "basename",
    "cat", "cp", "mv", "mkdir", "rm", "chmod", "dirname", "env", "gzip", "tail",
    "cut", "tr", "head", "stty", "dd", "od", "sha256sum", "shasum", "perl", "ldd", "sysctl",
)  # fmt: skip

_FAKE_UV = r"""#!/bin/sh
case "$1 $2" in
    "--version ") echo "uv 0.13.8" ;;
    "tool dir")
        if [ "$3" = "--bin" ]; then echo "$FAKE_BIN"; else echo "$FAKE_TOOLS"; fi
        ;;
    "tool list") cat "$FAKE_TOOLS/omninode-onex/list" 2>/dev/null ;;
    "tool install")
        echo "$*" >> "$FAKE_STATE/installs"
        for last; do :; done
        "$FAKE_STATE/environment" "${last##*==}" "$UV_TOOL_DIR/omninode-onex" "$UV_TOOL_BIN_DIR" \
            onex omni-agent
        ;;
esac
"""

#: What uv leaves for a tool: $1 its version, $2 its environment, $3 the launchers' folder,
#: and then the names of the launchers.
UV_ENVIRONMENT = r"""#!/bin/sh
version="$1" place="$2" bin="$3"
shift 3
mkdir -p "$place/bin" "$place/lib/python3.12/site-packages/omninode_onex-$version.dist-info" "$bin"
echo "omninode-onex v$version" > "$place/list"
cp "$FAKE_STATE/python" "$place/bin/python"
receipt="$place/uv-receipt.toml"
printf '[tool]\nrequirements = [{ name = "omninode-onex" }]\nentrypoints = [\n' > "$receipt"
for name; do
    echo "- $name" >> "$place/list"
    sed "s/@V@/$version/" "$FAKE_STATE/onex.template" > "$place/bin/$name"
    chmod 755 "$place/bin/$name"
    /bin/ln -s "$place/bin/$name" "$bin/$name"
    printf '    { name = "%s", install-path = "%s" },\n' "$name" "$bin/$name" >> "$receipt"
done
echo ']' >> "$receipt"
"""

_FAKE_ONEX = r"""#!/bin/sh
case "$*" in
    --version) echo "onex version @V@" ;;
    --help) echo help ;;
    "dashboard stop" | "dashboard start")
        echo "$* @V@" >> "$FAKE_STATE/dashboard"
        if [ -e "$FAKE_STATE/dashboard.broken" ]; then
            echo "Traceback line the person does not need" >&2
            echo "Error: Could not read the local onex database: database is locked" >&2
            exit 1
        fi
        ;;
    "") echo "launched @V@" >> "$FAKE_STATE/launched" ;;
esac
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


class Machine:
    """One empty home with a stand-in uv."""

    def __init__(self, root: Path, version: str | None = None) -> None:
        self.script = HandlerOnexInstallerRender().handle(REQUEST).script
        self.version = version or "0.0.3"
        index = root / "index" / "omninode-onex"
        index.mkdir(parents=True)
        (index / "json").write_text(json.dumps({"info": {"version": self.version}}))
        self.home = root / "home"
        self.bin = self.home / ".local" / "bin"
        self.state = root / "state"
        self.stubs = root / "stubs"
        tools = root / "tools"
        for directory in (self.bin, self.state, self.stubs, tools):
            directory.mkdir(parents=True)
        for name in TOOLS:
            found = shutil.which(name)
            if found:
                (tools / name).symlink_to(found)
        self.stub("uv", _FAKE_UV)
        self.stub("environment", UV_ENVIRONMENT, self.state)
        _tool_python(root, self.state / "python", self.state / "command.broken")
        (self.state / "onex.template").write_text(_FAKE_ONEX)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.stubs}:{tools}",
            "SHELL": "/bin/bash",
            "LANG": "en_US.UTF-8",
            # A real terminal names itself; bash reads an unset TERM as dumb,
            # which gets plain text (amendment 6).
            "TERM": "xterm-256color",
            "FAKE_BIN": str(self.bin),
            "FAKE_TOOLS": str(root / "tool-envs"),
            "FAKE_STATE": str(self.state),
            "ONEX_INSTALL_INDEX_URL": (root / "index").as_uri(),
        }

    def stub(self, name: str, body: str, directory: Path | None = None) -> Path:
        path = (directory or self.stubs) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)
        return path

    def preinstall(self, version: str) -> None:
        """An omninode-onex already installed by uv."""
        place = Path(self.env["FAKE_TOOLS"]) / "omninode-onex"
        subprocess.run(
            [
                self.state / "environment",
                version,
                place,
                self.bin,
                "onex",
                "omni-agent",
            ],
            env=self.env,
            check=True,
        )

    def dashboard_record(self, pid: int, stamp: str | None = None) -> None:
        """The record onex writes: the pid and the stamp of the process it started."""
        if stamp is None:
            stamp = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "lstart=", "-o", "comm="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
        onex = self.home / ".onex"
        onex.mkdir(exist_ok=True)
        (onex / "dashboard.json").write_text(
            json.dumps(
                {"pid": pid, "process_stamp": stamp, "url": "http://127.0.0.1:1"}
            )
            + "\n"
        )

    def log(self, name: str) -> list[str]:
        path = self.state / name
        return path.read_text().splitlines() if path.exists() else []

    def run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash"],
            input=self.script,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            start_new_session=True,
        )

    def run_in_terminal(self, answer: str) -> tuple[int, str]:
        """``curl ... | bash`` in a real terminal: the script on stdin, a tty around."""
        script_file = self.state / "install.sh"
        script_file.write_text(self.script)
        pid, master = pty.fork()
        if pid == 0:
            fd = os.open(script_file, os.O_RDONLY)
            os.dup2(fd, 0)
            os.execve("/bin/bash", ["bash"], self.env)
        output = b""
        answered = False
        menus = [b"esc cancel", b"esc close"]
        keys = [b"\r", b"\x1b"]  # Install; then leave the last menu
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.2)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if menus and menus[0] in output:
                del menus[0]
                time.sleep(0.3)
                os.write(master, keys.pop(0))
            if not answered and b"Enter = Open now" in output:
                # Amendment 6: there is no question any more; kept so a
                # question coming back is answered and caught by the test.
                os.write(master, answer.encode() + b"\n")
                answered = True
        else:
            os.kill(pid, 9)
        _, status = os.waitpid(pid, 0)
        os.close(master)
        return os.waitstatus_to_exitcode(status), output.decode(errors="replace")


def _dead_pid() -> int:
    done = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    done.wait()
    return done.pid


def test_a_foreign_onex_elsewhere_on_path_stops_the_install(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    foreign = machine.stub("onex", "#!/bin/sh\necho foreign\n", tmp_path / "other")
    machine.env["PATH"] += f":{foreign.parent}"
    before = foreign.read_bytes()
    result = machine.run()
    assert result.returncode == 1, result.stderr
    assert str(foreign) in result.stderr
    assert "take its folder off your PATH" in result.stderr
    assert foreign.read_bytes() == before
    assert machine.log("installs") == []
    assert not (machine.bin / "onex").exists()


def test_our_own_launcher_on_path_is_not_foreign(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    shortcut = tmp_path / "shortcut"
    shortcut.mkdir()
    (shortcut / "onex").symlink_to(machine.bin / "onex")
    machine.env["PATH"] += f":{shortcut}:{machine.bin}"
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert len(machine.log("installs")) == 1


def test_an_older_install_is_updated_and_named(tmp_path: Path) -> None:
    machine = Machine(tmp_path, version="0.0.2.post10")
    machine.preinstall("0.0.2.post2")
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert "Installed version: onex 0.0.2.post2." in result.stdout
    assert "onex 0.0.2.post10 is installed." in result.stdout
    assert machine.log("installs")[-1].endswith("omninode-onex==0.0.2.post10")


@pytest.mark.parametrize(
    ("offered", "installed"),
    [("0.0.2", "0.0.2rc1"), ("0.0.2", "0.0.2.dev3"), ("0.0.2.post1", "0.0.2")],
)
def test_an_earlier_pre_release_is_updated(
    tmp_path: Path, offered: str, installed: str
) -> None:
    machine = Machine(tmp_path, version=offered)
    machine.preinstall(installed)
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert f"Installed version: onex {installed}." in result.stdout
    assert f"onex {offered} is installed." in result.stdout
    assert machine.log("installs")[-1].endswith(f"omninode-onex=={offered}")


def test_versions_that_cannot_be_compared_change_nothing(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    (tmp_path / "tool-envs/omninode-onex/bin/python").write_text("#!/bin/sh\nexit 1\n")
    before = (machine.bin / "onex").read_bytes()
    result = machine.run()
    assert result.returncode == 1, result.stderr
    assert "could not compare onex 0.0.0" in result.stderr
    assert "uv tool uninstall omninode-onex" in result.stderr
    assert machine.log("installs") == []
    assert (machine.bin / "onex").read_bytes() == before


def test_the_same_version_is_reported_as_already_installed(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.preinstall(machine.version)
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"Installed version: onex {machine.version}.",
        f"Version {machine.version} already installed",
    ]


@pytest.mark.parametrize(
    ("offered", "installed"),
    [
        ("0.0.2", "0.0.3"),
        ("0.0.2", "0.0.2.post1"),
        ("0.0.2.post2", "0.0.2.post10"),
        ("0.0.2.post1", "0.0.2.post2.dev1"),
        ("0.0.2", "0.0.2+local"),
        ("0.0.2rc1", "0.0.2"),
    ],
)
def test_a_newer_install_is_never_downgraded(
    tmp_path: Path, offered: str, installed: str
) -> None:
    machine = Machine(tmp_path, version=offered)
    machine.preinstall(installed)
    before = (machine.bin / "onex").read_bytes()
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert f"onex {installed} is newer than {offered}" in result.stdout
    assert "onex update" in result.stdout
    assert machine.log("installs") == []
    assert (machine.bin / "onex").read_bytes() == before


def test_a_running_dashboard_from_an_older_onex_is_replaced(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    machine.dashboard_record(os.getpid())
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert machine.log("dashboard") == [
        f"dashboard stop {machine.version}",
        f"dashboard start {machine.version}",
    ]


# OMN-25070 "reused": a record from days ago whose pid now belongs to another
# process. Only the stamp tells them apart; a live pid alone restarted nothing
# of ours and warned on 2026-12-03.
@pytest.mark.parametrize("case", ["stopped", "same-version", "none", "reused"])
def test_a_dashboard_that_needs_no_replacing_is_left_alone(
    tmp_path: Path, case: str
) -> None:
    machine = Machine(tmp_path)
    machine.preinstall(machine.version if case == "same-version" else "0.0.0")
    if case != "none":
        if case == "reused":
            machine.dashboard_record(
                os.getpid(), stamp="Mon Nov 30 20:34:30 2026     /old/onex/python"
            )
        else:
            machine.dashboard_record(_dead_pid() if case == "stopped" else os.getpid())
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert machine.log("dashboard") == []


def test_a_dashboard_that_will_not_restart_is_a_warning(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    machine.dashboard_record(os.getpid())
    (machine.state / "dashboard.broken").touch()
    result = machine.run()
    assert result.returncode == 0, result.stderr
    assert "onex dashboard start" in result.stdout
    assert "Your dashboard could not be restarted:" in result.stdout
    # OMN-25070: the warning names the reason, the last line the dashboard printed.
    assert (
        "could not be restarted: Error: Could not read the local onex database"
        in result.stdout
    )


def test_a_command_that_cannot_load_fails_the_install(tmp_path: Path) -> None:
    """Root help is declared metadata, so it answers even when a command is broken."""
    machine = Machine(tmp_path)
    (machine.state / "command.broken").touch()
    result = machine.run()
    assert result.returncode == 1, result.stderr
    assert "onex models cannot load" in result.stderr
    assert "No module named 'gone'" in result.stderr
    assert "Done." not in result.stderr


def test_a_terminal_shows_the_bar_and_logo_and_asks_nothing(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    code, screen = machine.run_in_terminal("l")
    assert code == 0, screen
    assert "▄▀▄ █▄ █ █▀▀ ▀▄▀" in screen
    assert "100%" in screen
    assert "Open now" not in screen
    assert "[5/5]" not in screen
    assert machine.log("launched") == []


@pytest.mark.parametrize("answer", ["", "o"])
def test_a_key_after_the_install_never_launches_onex(
    tmp_path: Path, answer: str
) -> None:
    """Amendment 6 replaced Open now / Later (AC19): onex is started by the
    person, as the closing lines say, never by the installer."""
    machine = Machine(tmp_path)
    code, screen = machine.run_in_terminal(answer)
    assert code == 0, screen
    assert "To start:" in screen
    assert machine.log("launched") == []


def test_without_a_terminal_nothing_is_asked_or_launched(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    result = machine.run()
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    assert "Open now" not in combined
    assert "\x1b[" not in combined
    assert "\r" not in combined
    assert machine.log("launched") == []


def test_a_terminal_without_utf8_or_colour_gets_plain_text(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.env["LANG"] = "C"
    machine.env["NO_COLOR"] = "1"
    code, screen = machine.run_in_terminal("l")
    assert code == 0, screen
    assert screen.isascii(), screen
    assert "\x1b[" not in screen
    assert f"onex {machine.version} is installed." in screen


def test_the_header_logo_is_the_tui_wordmark() -> None:
    design = yaml.safe_load(
        (
            REPO_ROOT / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
        ).read_text(encoding="utf-8")
    )
    script = HandlerOnexInstallerRender().handle(REQUEST).script
    for row in design["wordmark"]["rows"]:
        assert row in script


def _nearest_of_256(red: int, green: int, blue: int) -> int:
    """The xterm 256-colour index nearest to an RGB colour (6x6x6 cube or grey)."""
    levels = (0, 95, 135, 175, 215, 255)

    def step(value: int) -> int:
        return min(range(6), key=lambda i: abs(levels[i] - value))

    r, g, b = step(red), step(green), step(blue)
    cube = 16 + 36 * r + 6 * g + b
    cube_rgb = (levels[r], levels[g], levels[b])
    grey_index = min(
        range(24), key=lambda i: abs(8 + 10 * i - (red + green + blue) // 3)
    )
    grey = 8 + 10 * grey_index

    def distance(other: tuple[int, int, int]) -> int:
        return sum((x - y) ** 2 for x, y in zip(other, (red, green, blue), strict=True))

    return (
        cube if distance(cube_rgb) <= distance((grey, grey, grey)) else 232 + grey_index
    )


def test_the_nearest_of_256_control() -> None:
    # Positive controls: the old gold and the xterm cube's own corners.
    assert _nearest_of_256(240, 185, 11) == 214
    assert _nearest_of_256(255, 255, 255) == 231
    assert _nearest_of_256(0, 0, 0) == 16


# Amended 2026-12-07 (OMN-26620, operator ruling "Blue, like the TUI"): the header card
# takes the onex TUI's main colour, read here from tui_design.yaml rather than
# pinned, so the installer cannot drift from the TUI again. Direction D moved the
# TUI from gold #F0B90B to blue #60A5FA.
@pytest.mark.parametrize("colorterm", ["truecolor", ""])
def test_the_logo_takes_the_tui_colour(tmp_path: Path, colorterm: str) -> None:
    design = yaml.safe_load(
        (
            REPO_ROOT / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
        ).read_text(encoding="utf-8")
    )
    # The primary colour as the truecolour sequence a terminal takes.
    primary = design["theme"]["primary"].lstrip("#")
    red, green, blue = (int(primary[i : i + 2], 16) for i in (0, 2, 4))
    code = (
        f"38;2;{red};{green};{blue}"
        if colorterm
        else f"38;5;{_nearest_of_256(red, green, blue)}"
    )
    machine = Machine(tmp_path)
    machine.env["COLORTERM"] = colorterm
    status, screen = machine.run_in_terminal("l")
    assert status == 0, screen
    row = design["wordmark"]["rows"][0]
    assert f"\x1b[{code}m{row}\x1b[0m" in screen


def _receipt(machine: Machine, *added: str) -> None:
    """uv's record of the install, with what the person added to the tool."""
    env = Path(machine.env["FAKE_TOOLS"]) / "omninode-onex"
    items = ['{ name = "omninode-onex", specifier = "==0.0.0" }', *added]
    (env / "uv-receipt.toml").write_text(
        f"[tool]\nrequirements = [{', '.join(items)}]\n"
    )


def test_a_reinstall_keeps_the_packages_the_person_added(tmp_path: Path) -> None:
    # Amended 2026-12-08 (amendment 6, AC30): the same version that works is
    # left as it is, so the case that installs is an older version.
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    _receipt(
        machine,
        '{ name = "extra-plugin", specifier = "==1.0.0" }',
        '{ name = "other", extras = ["a", "b"] }',
    )
    result = machine.run()
    assert result.returncode == 0, result.stderr
    (install,) = machine.log("installs")
    assert "--with extra-plugin==1.0.0 --with other[a,b] " in install


def test_an_added_package_that_cannot_be_carried_stops_the_reinstall(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path)
    machine.preinstall("0.0.0")
    _receipt(machine, '{ name = "mine", directory = "/srv/mine" }')
    result = machine.run()
    assert result.returncode == 1, result.stderr
    assert "mine" in result.stderr
    assert "Nothing was changed" in result.stderr
    assert machine.log("installs") == []


def test_a_broken_install_can_still_be_repaired(tmp_path: Path) -> None:
    """The tool's python cannot read the receipt, so the re-install must still run."""
    machine = Machine(tmp_path)
    machine.preinstall(machine.version)
    _receipt(machine, '{ name = "extra-plugin" }')
    (Path(machine.env["FAKE_TOOLS"]) / "omninode-onex" / "bin" / "python").unlink()
    result = machine.run()
    assert len(machine.log("installs")) == 1, result.stderr
    # Amended 2026-12-08 (amendment 6): the screen names it after a finished
    # install; this stand-in install cannot finish, so the log holds it.
    log = (machine.home / ".onex" / "install.log").read_text()
    assert "packages added to it cannot be read" in log, log
    # Amended 2026-12-24 (OMN-26620 AC228): the stand-in install now finishes as uv's does.
    assert result.returncode == 0, result.stderr
    assert "Packages added to the earlier onex could not be read" in result.stdout
