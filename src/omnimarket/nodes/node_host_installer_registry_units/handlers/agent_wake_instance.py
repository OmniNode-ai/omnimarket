# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pin just one already-running waker to a wheel, leaving the host install untouched.

The service template and the named YAML are read-only prerequisites. The only
systemd change is a named drop-in that replaces the interpreter in ExecStart.
Refuse to overwrite any existing pin. Rollback removes only our unchanged pin.
"""

from __future__ import annotations

import re
from shlex import quote
from typing import Any

from omnimarket.nodes.node_host_installer_registry_units.models.model_agent_wake_install import (
    ModelAgentWakeHost,
)


def _paths(host: ModelAgentWakeHost, unit: dict[str, Any]) -> tuple[str, str, str]:
    name = next(iter(host.wakers))
    service = f"onex-agent-wake@{name}.service"
    root = f"{unit['wake_directory']}/instances/{name}"
    target = f"{unit['unit_directory']}/{service}.d/50-onex-wake-instance.conf"
    return service, root, target


def _python(root: str, revision: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("isolated waker requires a full git revision")
    return f"{root}/venv-{revision}/bin/python"


def _command(template: str) -> tuple[str, str]:
    starts = [s for s in template.splitlines() if s.startswith("ExecStart=")]
    if len(starts) != 1 or " -m " not in starts[0]:
        raise ValueError("expected one module command in the wake template")
    interpreter, _, args = starts[0].removeprefix("ExecStart=").partition(" ")
    return interpreter, args


def instance_pin(
    host: ModelAgentWakeHost, unit: dict[str, Any], template: str, revision: str
) -> tuple[str, str]:
    _, root, target = _paths(host, unit)
    _, args = _command(template)
    return (
        target,
        f"[Service]\nExecStart=\nExecStart={_python(root, revision)} {args}\n",
    )


def instance_status(
    host: ModelAgentWakeHost, unit: dict[str, Any], revision: str
) -> str:
    service, root, _ = _paths(host, unit)
    interpreter = _python(root, revision)
    return (
        f'case "$(systemctl show --property=ExecStart --value {service})" in '
        f'*"path={interpreter} "*) echo {revision} ;; *) exit 1 ;; esac'
    )


def _bindings(host: ModelAgentWakeHost, unit: dict[str, Any]) -> str:
    service, root, target = _paths(host, unit)
    return f"""set -eu
N={quote(service)}
R={quote(root)}
D={quote(target)}
restore() {{
    test ! -L "$D" && cmp -s "$D" "$R/pin.conf" || {{ echo "no matching instance pin" >&2; return 1; }}
    mv "$D" "$R/reverted.conf" || return 1
    systemctl daemon-reload && systemctl restart "$N" && systemctl is-active --quiet "$N"
}}
"""


def instance_rollback(host: ModelAgentWakeHost, unit: dict[str, Any]) -> str:
    return (
        _bindings(host, unit)
        + """exec 9>"$R/lock"
flock -n 9
restore
echo "restored $N to host install"
"""
    )


def instance_apply(
    host: ModelAgentWakeHost, unit: dict[str, Any], files: dict[str, str], revision: str
) -> str:
    template, settings, target = files
    _, root, drop_in = _paths(host, unit)
    original, _ = _command(files[template])
    if target != drop_in:
        raise ValueError("the only writable file must be the instance drop-in")
    return (
        "#!/bin/sh\n"
        + _bindings(host, unit)
        + f"""umask 022
S=$(cd "$(dirname "$0")" && pwd)
check_base() {{
    systemctl is-active --quiet "$N"
    test ! -e "$D" && test ! -L "$D" || {{ echo "instance pin already exists" >&2; exit 1; }}
    case "$(systemctl show --property=ExecStart --value "$N")" in
        *"path={original} "*) : ;;
        *) echo "the active waker already uses a different interpreter" >&2; exit 1 ;;
    esac
    cmp "$S/files/0" {quote(template)}
    cmp "$S/files/1" {quote(settings)}
}}
check_base
mkdir -p "$R"
exec 9>"$R/lock"
flock -n 9
V={quote(root + "/venv-" + revision)}
if [ ! -f "$V/.ready" ]; then
    {quote(host.uv)} venv --python {quote(host.python)} "$V"
    {quote(host.uv)} pip install --link-mode copy --python "$V/bin/python" -r "$S/requirements.txt" "$S"/*.whl
fi
"$V/bin/python" -I -c {quote("import " + str(unit["smoke_import"]))}
touch "$V/.ready"
check_base
mkdir -p "$(dirname "$D")"
install -m 0644 "$S/files/2" "$R/pin.conf"
install -m 0644 "$R/pin.conf" "$D"
trap 'restore || echo "instance rollback failed" >&2' EXIT
systemctl daemon-reload
systemctl restart "$N"
sleep {int(unit["settle_seconds"])}
systemctl is-active --quiet "$N"
{instance_status(host, unit, revision)}
trap - EXIT
"""
    )
