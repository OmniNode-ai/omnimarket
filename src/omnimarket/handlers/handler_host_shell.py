# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host measurement and actions over a shell: local, or ssh to the profile's target."""

import shlex
import sys
from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.handlers.adapter_host_bash import host_script_bound, run_bash
from omnimarket.handlers.handler_host_profile import (
    WATCHER_STATE_FIRST_PATH,
    HandlerHostProfileCompute,
    carries_state_sync,
    prepush_target_files,
)
from omnimarket.models.model_host_profile import (
    EnumGapActionKind,
    ModelClaudeSession,
    ModelGapAction,
    ModelHostMeasurement,
    ModelHostProfile,
    ModelHostProfileDeriveRequest,
    ModelHostStateRequest,
)

UNIT_LIMITS = ("MemoryHigh", "MemoryMax", "MemorySwapMax", "CPUWeight")
"""The limits read back for a declared limit unit."""
UNIT_INVENTORY_UNAVAILABLE = "unit inventory unavailable"
"""Suffix of the error reported when a systemd unit inventory scope cannot be read."""
_SIZES = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}

ShellRunner = Callable[[ModelHostProfile, str], str]
"""Runs a script on the host named by the profile and returns its stdout."""


def run_script(profile: ModelHostProfile, script: str) -> str:
    """Run a script through bash, locally or over the existing ssh transport."""
    done = run_bash(profile.ssh_target, script, timeout=host_script_bound())
    if done.stderr:
        sys.stderr.write(done.stderr)
    if done.returncode != 0:
        raise RuntimeError(f"{profile.host}: host script exited {done.returncode}")
    return done.stdout


def shown_limit(value: str) -> str:
    """A unit file's value as ``systemctl show`` reports it: a size in bytes, any other value as written."""
    size = _SIZES.get(value[-1:])
    return str(int(value[:-1]) * size) if size and value[:-1].isdigit() else value


def measure_script(profile: ModelHostProfile) -> str:
    derived = HandlerHostProfileCompute().handle(
        ModelHostProfileDeriveRequest(profile=profile)
    )
    q = shlex.quote
    lines = [
        "set -euo pipefail",
        f"test -d {q(profile.registry_root)}",
        f"test -r {q(profile.registry_root)}",
        f"test -x {q(profile.registry_root)}",
        f"for d in {q(profile.registry_root.rstrip('/'))}/*/; do "
        '[ -e "${d}.git" ] && printf "G\\t%s\\n" "$(basename "$d")"; done; true',
    ]
    for c in derived.clones:
        lines.append(f'[ -e {q(c.path)}/.git ] && printf "C\\t%s\\n" {q(c.path)}; true')
    for v in derived.venvs:
        lines.append(
            f'[ -x {q(v.venv_path)}/bin/python ] && printf "V\\t%s\\n" {q(v.venv_path)}; true'
        )
    if profile.watcher_venv is not None:
        # The rule of lock_environment.install_record_damage, in shell so it runs over the ssh transport too.
        venv = q(profile.resolve(profile.watcher_venv))
        lines.append(f'[ -x {venv}/bin/python ] && printf "V\\t%s\\n" {venv}; true')
        lines.append(
            f"for d in {venv}/lib/python*/site-packages/*.dist-info; do "
            '[ -d "$d" ] || continue; for f in METADATA RECORD; do '
            f'[ -f "$d/$f" ] || printf "K\\t%s: %s lacks %s\\n" {venv} "${{d##*/}}" "$f"; '
            "done; done; true"
        )
    if derived.prepush_workroot is not None:
        lines.append(f'[ -d {q(derived.prepush_workroot)} ] && printf "W\\n"; true')
    for target in prepush_target_files(profile):
        lines.append(
            f'[ -f {q(target)} ] && while IFS= read -r l; do printf "P\\t%s\\t%s\\n" {q(target)} "$l"; '
            f"done < {q(target)}; true"
        )
    if profile.liveness is not None:
        rows = q(profile.resolve(profile.liveness.rows_target))
        lines.append(f"[ -f {rows} ] && sed -n 's/^ *native_id: /L\\t/p' {rows}; true")
    if profile.overlay_clone is not None:
        oc, ref = q(profile.overlay_clone.path), profile.overlay_clone.ref
        # No fetch here: the check reads the clone's own origin/<ref> (kept current by the host's clone sync), so it adds no remote call.
        lines.append(
            f"if git -C {oc} rev-parse --verify --quiet origin/{ref} >/dev/null; then "
            f'printf "O\\tbehind\\t%s\\n" "$(git -C {oc} rev-list --count HEAD..origin/{ref})"; '
            f'[ -z "$(git -C {oc} status --porcelain --untracked-files=no)" ] || printf "O\\tdirty\\n"; '
            f"else printf 'E\\t%s\\n' {q('overlay clone unreadable')}; fi"
        )
    if profile.plugin_hooks_path is not None:
        hooks = q(profile.resolve(profile.plugin_hooks_path))
        # Running claude sessions (pid, start epoch) and the hooks file's mtime; both read-only.
        lines.append(
            "ps -eo pid=,lstart=,comm= | awk '$NF==\"claude\"{print $1}' | "
            'while read -r p; do t=$(date -d "$(ps -o lstart= -p "$p")" +%s 2>/dev/null) '
            '&& printf "S\\t%s\\t%s\\n" "$p" "$t"; done; true'
        )
        lines.append(
            f'[ -f {hooks} ] && printf "H\\t%s\\n" "$(stat -c %Y {hooks})"; true'
        )
    if carries_state_sync(profile):
        state = q(f"{profile.registry_root.rstrip('/')}/{WATCHER_STATE_FIRST_PATH}")
        lines.append(
            f'[ -f {state} ] && printf "A\\t%s\\n" "$(( $(date +%s) - $(stat -c %Y {state}) ))"; true'
        )
    for limit in profile.limit_units:
        unit, declared = q(limit.unit), q(profile.resolve(limit.declared_path))
        # A file with no limit is unread, not unlimited: grep then ends 1 and the error line is written.
        lines.append(
            f"(grep -E {q('^(' + '|'.join(UNIT_LIMITS) + ')=')} {declared} | "
            f"while IFS= read -r l; do printf 'D\\t%s\\t%s\\n' {unit} \"$l\"; done) || "
            f"printf 'E\\t%s\\n' {q(limit.unit + ' declared limits unreadable')}"
        )
        lines.append(
            f"(systemctl show {unit} {' '.join('-p ' + name for name in UNIT_LIMITS)} | "
            f"while IFS= read -r l; do printf 'M\\t%s\\t%s\\n' {unit} \"$l\"; done) || "
            f"printf 'E\\t%s\\n' {q(limit.unit + ' live limits unreadable')}"
        )
    glob = q(profile.unit_prefix + "*")
    for scope in ("--user", "--system"):
        lines.append(
            f"(systemctl {scope} list-unit-files --no-legend {glob} | "
            "awk '{print \"U\\t\" $1}') || "
            f"printf 'E\\t%s\\n' {q(scope + ' unit inventory unavailable')}"
        )
    return "\n".join(lines) + "\n"


def parse_measurement(profile: ModelHostProfile, output: str) -> ModelHostMeasurement:
    errors: list[str] = []
    git_dirs: list[str] = []
    clones: list[str] = []
    venvs: list[str] = []
    units: list[str] = []
    native_ids: list[str] = []
    rows: dict[str, list[str]] = {}
    damaged: list[str] = []
    workroot = False
    overlay_measured = False
    overlay_behind = 0
    overlay_dirty = False
    sessions: list[ModelClaudeSession] = []
    hooks_changed: datetime | None = None
    state_age: int | None = None
    limits: dict[str, dict[str, dict[str, str]]] = {"D": {}, "M": {}}
    for raw in output.splitlines():
        tag, _, rest = raw.partition("\t")
        if tag == "E":
            errors.append(rest)
        elif tag == "G":
            git_dirs.append(rest)
        elif tag == "C":
            clones.append(rest)
        elif tag == "V":
            venvs.append(rest)
        elif tag == "K":
            damaged.append(rest)
        elif tag == "W":
            workroot = True
        elif tag == "P":
            target, _, line = rest.partition("\t")
            rows.setdefault(target, []).append(line)
        elif tag == "L":
            native_ids.append(rest.strip())
        elif tag == "A":
            state_age = int(rest)
        elif tag == "U":
            units.append(rest)
        elif tag == "S":
            pid, _, epoch = rest.partition("\t")
            sessions.append(
                ModelClaudeSession(
                    pid=int(pid), started_at=datetime.fromtimestamp(int(epoch), UTC)
                )
            )
        elif tag == "H":
            hooks_changed = datetime.fromtimestamp(int(rest), UTC)
        elif tag in limits:
            unit, _, setting = rest.partition("\t")
            name, _, value = setting.partition("=")
            limits[tag].setdefault(unit, {})[name] = (
                shown_limit(value) if tag == "D" else value
            )
        elif tag == "O":
            kind, _, count = rest.partition("\t")
            if kind == "behind":
                overlay_measured = True
                overlay_behind = int(count)
            elif kind == "dirty":
                overlay_dirty = True
    return ModelHostMeasurement(
        host=profile.host,
        errors=tuple(errors),
        git_dirs_in_registry=tuple(git_dirs),
        present_clone_paths=tuple(clones),
        present_venvs=tuple(venvs),
        damaged_packages=tuple(sorted(damaged)),
        workroot_present=workroot,
        prepush_rows={k: tuple(v) for k, v in rows.items()},
        liveness_native_ids=tuple(native_ids),
        units=tuple(sorted(set(units))),
        watcher_state_age_seconds=state_age,
        overlay_clone_measured=overlay_measured,
        overlay_clone_behind=overlay_behind,
        overlay_clone_dirty=overlay_dirty,
        declared_limits=limits["D"],
        live_limits=limits["M"],
        claude_sessions=tuple(sessions),
        plugin_hooks_changed_at=hooks_changed,
    )


def action_script(profile: ModelHostProfile, action: ModelGapAction) -> str:
    q = shlex.quote
    if action.kind is EnumGapActionKind.CLONE:
        url = profile.git_remote_template.format(repo=action.repo)
        return f"git clone --branch {q(action.ref)} {q(url)} {q(action.path)}\n"
    if action.kind is EnumGapActionKind.MKDIR:
        return f"mkdir -p {q(action.path)}\n"
    if action.kind is EnumGapActionKind.VENV:
        return f"uv venv --python {q(action.python)} {q(action.path)}\n"
    parent = action.path.rsplit("/", 1)[0]
    return f"set -e\nmkdir -p {q(parent)}\nprintf %s {q(action.content)} > {q(action.path)}\n"


class HandlerHostShell:
    """Implements the measurement and action ports through an injected shell runner."""

    def __init__(self, runner: ShellRunner = run_script) -> None:
        self._runner = runner

    def handle(self, request: ModelHostStateRequest) -> ModelHostMeasurement:
        """Read the host state as a contract-dispatched shared node operation."""
        return self.measure(request.profile)

    def measure(self, profile: ModelHostProfile) -> ModelHostMeasurement:
        return parse_measurement(
            profile, self._runner(profile, measure_script(profile))
        )

    def apply(self, profile: ModelHostProfile, action: ModelGapAction) -> None:
        self._runner(profile, action_script(profile, action))
