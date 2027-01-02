# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An isolated wake install must never move another waker's interpreter."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.agent_wake_unit import (
    apply_script,
    load_host,
    render_files,
    rollback_script,
    run_agent_wake,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.installed_inputs import (
    unit_environment,
    with_installed_inputs,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
UNIT = load_units()["agent-wake-units"]
SHA = "a" * 40


def _manifest(tmp_path: Path, **changes: object) -> str:
    row = {
        "isolate_waker": True,
        "ssh": "user@agent.invalid",
        "uv": str(tmp_path / "tools/uv"),
        "python": "/usr/bin/python3",
        "wakers": {"hermes": {"agent_name": "hermes", "thread": "one-thread"}},
        **changes,
    }
    path = tmp_path / "hosts.yaml"
    path.write_text(yaml.safe_dump({"hosts": {"host": row}}), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "changes",
    [
        {"isolate_waker": "false"},
        {"wakers": {}},
        {"wakers": {"hermes": {}, "jarvis": {}}},
        {"wakers": {"hermes": {"agent_name": "jarvis"}}},
        {
            "turns": {
                "hermes": {
                    "user": "turn",
                    "home": "/srv/turn",
                    "listen": "/run/sock",
                    "access": ["SocketMode=0600"],
                    "turn": "-- test",
                }
            }
        },
    ],
)
def test_invalid_scope_is_refused(tmp_path: Path, changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="not an agent hosts file"):
        load_host(_manifest(tmp_path, **changes), "host")


def test_dry_run_and_status_verify_the_effective_pin(tmp_path: Path) -> None:
    request = ModelRegistryUnitsRequest(
        unit="agent-wake-units",
        mode="dry-run",
        home=str(tmp_path),
        registry_root=str(tmp_path),
        host_name="host",
        agent_hosts_file=_manifest(tmp_path),
    )
    host = load_host(request.agent_hosts_file, "host")
    views = render_files(host, REPO / UNIT["source_directory"], UNIT, SHA)
    current = SHA
    calls: list[str] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv[0])
        cmd = argv[-1]
        if argv[0] == "git":
            out = SHA
        elif cmd.startswith("cat "):
            out = views[cmd[4:]]
        elif cmd.startswith("case "):
            assert f"/instances/hermes/venv-{SHA}/bin/python" in cmd
            out = current
        else:
            assert cmd == "systemctl is-active onex-agent-wake@hermes.service"
            out = "active"
        return subprocess.CompletedProcess(argv, 0, out, "")

    plan = run_agent_wake(request, UNIT, run=run, project=REPO)
    assert plan.exit_code == 0
    assert calls == ["git"]
    assert "onex-agent-wake@hermes.service.d/50-onex-wake-instance.conf" in plan.stdout
    assert "/previous/latest" not in plan.stdout
    assert "systemctl enable" not in plan.stdout
    status = request.model_copy(update={"mode": "status", "expected_revision": SHA})
    assert run_agent_wake(status, UNIT, run=run, project=REPO).exit_code == 0
    current = "b" * 40
    assert run_agent_wake(status, UNIT, run=run, project=REPO).exit_code == 1


@pytest.mark.parametrize("failure", ["none", "restart", "drift", "override"])
def test_isolated_pin_and_recovery(tmp_path: Path, failure: str) -> None:
    units, wake, tools, payload = (
        tmp_path / n for n in ("units", "wake", "tools", "payload")
    )
    for directory in (units, wake / "venv", tools, payload / "files"):
        directory.mkdir(parents=True)
    host = load_host(_manifest(tmp_path), "host")
    unit = {
        **UNIT,
        "unit_directory": str(units),
        "wake_directory": str(wake),
        "settle_seconds": 0,
    }
    files = render_files(host, REPO / UNIT["source_directory"], unit, SHA)
    template, settings, drop = [Path(p) for p in files]
    for i, text in enumerate(files.values()):
        (payload / "files" / str(i)).write_text(text, encoding="utf-8")
    shared = {
        template: files[str(template)],
        settings: files[str(settings)],
        wake / "BUILD": "before",
        wake / "venv/marker": "base",
        wake / "jarvis.yaml": "unrelated",
    }
    if failure == "drift":
        shared[settings] = "different settings"
    for path, value in shared.items():
        path.write_text(value, encoding="utf-8")
    (tools / "uv").write_text(
        '#!/bin/sh\nif [ "$1" = venv ]; then mkdir -p "$4/bin"; ln -s "$0" "$4/bin/python"; fi\n',
        encoding="utf-8",
    )
    (tools / "flock").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    log = tmp_path / "calls"
    (tools / "systemctl").write_text(
        f"""#!/bin/sh
echo "$*" >>"{log}"
if [ "$1" = restart ] && [ -e "{drop}" ] && [ "{failure}" = restart ]; then exit 1; fi
if [ "$1" = show ]; then
    if [ "{failure}" = override ]; then echo '{{ path=/other/python ; }}'
    elif [ -e "{drop}" ]; then echo '{{ path={wake}/instances/hermes/venv-{SHA}/bin/python ; }}'
    else echo '{{ path=/opt/onex-agent/wake/venv/bin/python ; }}'
    fi
fi
""",
        encoding="utf-8",
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    script = payload / "apply.sh"
    script.write_text(apply_script(host, files, unit, SHA), encoding="utf-8")
    env = {"PATH": f"{tools}:/usr/bin:/bin"}
    result = subprocess.run(["sh", str(script)], env=env, check=False)
    if failure == "none":
        assert result.returncode == 0
        assert drop.read_text() == files[str(drop)]
        assert subprocess.run(["sh", str(script)], env=env, check=False).returncode != 0
        undo = ["sh", "-c", rollback_script(host, unit)]
        drop.write_text("other owner", encoding="utf-8")
        assert subprocess.run(undo, env=env, check=False).returncode != 0
        assert drop.read_text() == "other owner"
        drop.write_text(files[str(drop)], encoding="utf-8")
        subprocess.run(undo, env=env, check=True)
    else:
        assert result.returncode != 0
    assert not drop.exists()
    for path, value in shared.items():
        assert path.read_text() == value
    calls = log.read_text()
    assert "jarvis" not in calls
    assert "socket" not in calls
    assert calls.count("restart onex-agent-wake@hermes.service") == (
        0 if failure in {"drift", "override"} else 2
    )


def test_remote_agent_never_inherits_the_installers_host(tmp_path: Path) -> None:
    root = tmp_path / ".config/systemd/user"
    root.mkdir(parents=True)
    (root / "other.service").write_text("Environment=LAB_WORK_HOST_NAME=unrelated\n")
    request = ModelRegistryUnitsRequest(
        unit="agent-wake-units",
        mode="dry-run",
        home=str(tmp_path),
        registry_root=str(tmp_path),
        agent_hosts_file=_manifest(tmp_path),
    )
    assert not with_installed_inputs(request, UNIT).host_name


def test_corrupt_launch_agent_gives_no_environment(tmp_path: Path) -> None:
    path = tmp_path / "other.plist"
    path.write_text("<plist><dict><string>a & b</string></dict></plist>")
    assert unit_environment(path) == {}
