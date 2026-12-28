# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge one docker command of a lab lane (OMN-28167).

On 2026-12-27 lab test containers that had installed whole environments into their own layer on the spinning disks
held up their own removal and froze CI jobs on those hosts. So a test container mounts the shared package store, is
removed when it ends, and an install that would write into its own layer is refused by name.

Only what the command says is judged: an install done by the image's entrypoint or by a script file the command
merely names is not seen.
"""

from __future__ import annotations

import posixpath
import shlex

from ..models.model_lane_container_run import (
    ModelLaneContainerRunRequest,
    ModelLaneContainerRunVerdict,
)

_SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")"})
# The grammar of the docker command line and of the installers this node reads.
_STORE_ENVIRONMENT_NAME = "UV_CACHE_DIR"
_GLOBAL_VALUE_FLAGS = frozenset(
    {
        "--config",
        "--context",
        "-c",
        "--host",
        "-H",
        "--log-level",
        "-l",
        "--tlscacert",
        "--tlscert",
        "--tlskey",
    }
)
_SHORT_VALUE_FLAGS = frozenset("acehlmpuvw")
_LONG_VALUE_FLAGS = frozenset(
    [
        "add-host",
        "annotation",
        "attach",
        "blkio-weight",
        "blkio-weight-device",
        "cap-add",
        "cap-drop",
        "cgroup-parent",
        "cgroupns",
        "cidfile",
        "cpu-period",
        "cpu-quota",
        "cpu-rt-period",
        "cpu-rt-runtime",
        "cpu-shares",
        "cpus",
        "cpuset-cpus",
        "cpuset-mems",
        "detach-keys",
        "device",
        "device-cgroup-rule",
        "device-read-bps",
        "device-read-iops",
        "device-write-bps",
        "device-write-iops",
        "dns",
        "dns-option",
        "dns-search",
        "domainname",
        "entrypoint",
        "env",
        "env-file",
        "expose",
        "gpus",
        "group-add",
        "health-cmd",
        "health-interval",
        "health-retries",
        "health-start-interval",
        "health-start-period",
        "health-timeout",
        "hostname",
        "ip",
        "ip6",
        "ipc",
        "isolation",
        "label",
        "label-file",
        "link",
        "link-local-ip",
        "log-driver",
        "log-opt",
        "mac-address",
        "memory",
        "memory-reservation",
        "memory-swap",
        "memory-swappiness",
        "mount",
        "name",
        "network",
        "network-alias",
        "oom-score-adj",
        "pid",
        "pids-limit",
        "platform",
        "publish",
        "pull",
        "restart",
        "runtime",
        "security-opt",
        "shm-size",
        "stop-signal",
        "stop-timeout",
        "storage-opt",
        "sysctl",
        "tmpfs",
        "ulimit",
        "user",
        "userns",
        "uts",
        "volume",
        "volume-driver",
        "volumes-from",
        "workdir",
    ]
)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ash"})
_PREFIXES = frozenset({"sudo", "env", "exec", "nice", "time", "timeout", "nohup"})
# Installers that only ever write into the image's own system folders.
_SYSTEM_INSTALLERS = {
    "apt": frozenset({"install", "upgrade"}),
    "apt-get": frozenset({"install", "upgrade", "dist-upgrade"}),
    "apk": frozenset({"add", "upgrade"}),
    "dnf": frozenset({"install", "upgrade"}),
    "yum": frozenset({"install", "upgrade"}),
    "microdnf": frozenset({"install", "upgrade"}),
    "gem": frozenset({"install"}),
}
# Installers that write beside the project in the working directory.
_PROJECT_INSTALLERS = {
    "npm": frozenset({"install", "i", "ci", "add"}),
    "pnpm": frozenset({"install", "i", "add"}),
    "yarn": frozenset({"install", "add"}),
    "poetry": frozenset({"install", "add", "sync"}),
}


def _verb(argv: tuple[str, ...]) -> tuple[str, int]:
    """(run|create|exec|"", index of the first word after the verb)."""
    i = 0
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in _GLOBAL_VALUE_FLAGS else 1
    if i < len(argv) and argv[i] == "container":
        i += 1
    if i < len(argv) and argv[i] in ("run", "create", "exec"):
        return argv[i], i + 1
    return "", len(argv)


def _options(argv: tuple[str, ...], start: int) -> tuple[list[tuple[str, str]], int]:
    """The (name, value) options from ``start``, and the index of the image or container name."""
    found: list[tuple[str, str]] = []
    i = start
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "--":
        word = argv[i]
        i += 1
        if word.startswith("--"):
            name, eq, value = word[2:].partition("=")
            if not eq and name in _LONG_VALUE_FLAGS and i < len(argv):
                value, i = argv[i], i + 1
            found.append((name, value))
            continue
        for at, letter in enumerate(word[1:], start=1):
            if letter not in _SHORT_VALUE_FLAGS:
                found.append((letter, ""))
                continue
            value = word[at + 1 :].removeprefix("=")
            if not value and i < len(argv):
                value, i = argv[i], i + 1
            found.append((letter, value))
            break
    if i < len(argv) and argv[i] == "--":
        i += 1
    return found, i


def _mounts(options: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(source, destination) of every volume, bind and tmpfs the options declare."""
    out: list[tuple[str, str]] = []
    for name, value in options:
        if name in ("v", "volume"):
            parts = value.split(":")
            out.append((parts[0], parts[1]) if len(parts) > 1 else ("", parts[0]))
        elif name == "mount":
            keys = dict(p.partition("=")[::2] for p in value.split(","))
            target = keys.get("target") or keys.get("dst") or keys.get("destination")
            if target:
                out.append((keys.get("source") or keys.get("src") or "", target))
        elif name == "tmpfs":
            out.append(("", value.split(":")[0]))
    return [(source, posixpath.normpath(target)) for source, target in out if target]


def _segments(command: list[str]) -> list[list[str]]:
    """The simple commands of the container command, a ``shell -c`` script split into its parts."""
    if command and posixpath.basename(command[0]) in _SHELLS:
        for at, word in enumerate(command[1:-1], start=1):
            if word.startswith("-") and not word.startswith("--") and "c" in word:
                lexer = shlex.shlex(
                    command[at + 1].replace("\n", " ; "),
                    posix=True,
                    punctuation_chars=True,
                )
                lexer.whitespace_split = True
                try:
                    words = list(lexer)
                except ValueError:
                    words = command[at + 1].split()
                parts: list[list[str]] = [[]]
                for part in words:
                    if part in _SEPARATORS:
                        parts.append([])
                    else:
                        parts[-1].append(part)
                return [seg for p in parts if p for seg in _segments(p)]
    return [command] if command else []


def _value_of(words: list[str], *names: str) -> str:
    for at, word in enumerate(words):
        for name in names:
            if word == name and at + 1 < len(words):
                return words[at + 1]
            if word.startswith(name + "="):
                return word[len(name) + 1 :]
    return ""


def _destination(
    words: list[str], env: dict[str, str], cwd: str
) -> tuple[str, str] | None:
    """(what installs, the folder it writes) for one simple command; folder "" is the image's system folders."""
    program, rest = posixpath.basename(words[0]), words[1:]
    subs = [w for w in rest if not w.startswith("-")]
    if program.startswith("python") and rest[:2] == ["-m", "pip"]:
        program, rest, subs = (
            "pip",
            rest[2:],
            [w for w in rest[2:] if not w.startswith("-")],
        )
    if program in ("pip", "pip3") and "install" in subs:
        venv = (
            posixpath.dirname(posixpath.dirname(words[0]))
            if words[0].endswith(("/bin/pip", "/bin/pip3"))
            else ""
        )
        return "pip install", _value_of(
            rest, "--target", "-t", "--prefix", "--root"
        ) or venv or env.get("VIRTUAL_ENV", "")
    if program in _SYSTEM_INSTALLERS and set(subs) & set(_SYSTEM_INSTALLERS[program]):
        return f"{program} install", ""
    if program in _PROJECT_INSTALLERS and (
        set(subs[:1]) & set(_PROJECT_INSTALLERS[program])
        or (program == "yarn" and not subs)
    ):
        return f"{program} install", _value_of(
            rest, "--prefix", "--dir", "--cwd", "--directory"
        ) or cwd or "/"
    if program != "uv":
        return None
    project = posixpath.join(cwd or "/", _value_of(rest, "--project", "--directory"))
    environment = env.get("UV_PROJECT_ENVIRONMENT") or posixpath.join(project, ".venv")
    head = subs[:2]
    if head[:1] == ["pip"] and head[1:] in (["install"], ["sync"]):
        python = _value_of(rest, "--python", "-p")
        chosen = (
            posixpath.dirname(posixpath.dirname(python)) if "/bin/" in python else ""
        )
        return "uv pip install", _value_of(
            rest, "--target", "--prefix"
        ) or chosen or env.get("VIRTUAL_ENV", "")
    if head[:1] == ["venv"]:
        return "uv venv", head[1] if len(head) > 1 else environment
    if head == ["tool", "install"]:
        return "uv tool install", env.get("UV_TOOL_DIR", "")
    if head[:1] in (["sync"], ["add"]) or (
        head[:1] == ["run"] and "--no-sync" not in rest
    ):
        return f"uv {head[0]}", environment
    return None


def _layer_install(
    command: list[str], env: dict[str, str], cwd: str, mounts: list[str]
) -> str:
    env = dict(env)
    for segment in _segments(command):
        words = list(segment)
        while words and (
            words[0] in _PREFIXES
            or "=" in words[0].split("/")[0]
            or words[0][:1].isdigit()
        ):
            key, eq, value = words.pop(0).partition("=")
            if eq:
                env[key] = value
        if words[:1] == ["export"]:
            env.update(w.partition("=")[::2] for w in words[1:] if "=" in w)
            continue
        if words[:1] == ["cd"] and len(words) > 1:
            cwd = posixpath.join(cwd or "/", words[1])
            continue
        found = _destination(words, env, cwd) if words else None
        if found is None:
            continue
        what, folder = found
        full = posixpath.normpath(posixpath.join(cwd or "/", folder)) if folder else ""
        if full and any(
            full == m or full.startswith(m.rstrip("/") + "/") for m in mounts
        ):
            continue
        where = full or "its system folders"
        return (
            f"CONTAINER-LAYER-INSTALL: {what} would write to {where} in the container's own layer; mount a folder of "
            "the lane's drive and install there (for uv, -e UV_PROJECT_ENVIRONMENT=<mounted folder>)"
        )
    return ""


class HandlerLaneContainerRun:
    def handle(
        self, request: ModelLaneContainerRunRequest
    ) -> ModelLaneContainerRunVerdict:
        argv = request.argv
        verb, start = _verb(argv)
        if not verb:
            return ModelLaneContainerRunVerdict(argv=argv)

        def refuse(why: str) -> ModelLaneContainerRunVerdict:
            return ModelLaneContainerRunVerdict(argv=argv, refusal=why)

        options, image_at = _options(argv, start)
        env = dict(
            v.partition("=")[::2] for n, v in options if n in ("e", "env") and "=" in v
        )
        cwd = next((v for n, v in reversed(options) if n in ("w", "workdir")), "")
        command = list(argv[image_at + 1 :])
        store_name = _STORE_ENVIRONMENT_NAME
        store = posixpath.normpath(request.shared_store) if request.shared_store else ""

        if verb == "exec":
            mounts = [posixpath.normpath(m) for m in request.container_mounts]
            why = _layer_install(command, env, cwd or request.container_workdir, mounts)
            return refuse(why) if why else ModelLaneContainerRunVerdict(argv=argv)

        if image_at >= len(argv):
            return ModelLaneContainerRunVerdict(
                argv=argv
            )  # no image: docker prints its own error or help
        if any(n == "restart" and v not in ("", "no") for n, v in options):
            return refuse(
                "CONTAINER-NOT-REMOVED: a test container is removed when it ends, so it takes no --restart policy"
            )
        if not posixpath.isabs(store):
            return refuse(
                f"CONTAINER-NO-SHARED-STORE: the host names no shared package store ({store_name})"
            )
        mounts_declared = _mounts(options)
        if any(
            target == store and posixpath.normpath(source) != store
            for source, target in mounts_declared
        ):
            return refuse(
                f"CONTAINER-STORE-SHADOWED: another mount takes the place of the shared package store {store}"
            )
        entrypoint = next((v for n, v in reversed(options) if n == "entrypoint"), "")
        if entrypoint:
            command = [entrypoint, *command]
        env[store_name] = store
        why = _layer_install(
            command, env, cwd, [store, *(t for _, t in mounts_declared)]
        )
        if why:
            return refuse(why)

        # Placed last before the image, so they win over an earlier --rm=false or another store path.
        added = ["--rm"]
        if not any(target == store for _, target in mounts_declared):
            added += ["--volume", f"{store}:{store}"]
        added += ["--env", f"{store_name}={store}"]
        end = image_at - 1 if argv[image_at - 1] == "--" else image_at
        return ModelLaneContainerRunVerdict(argv=(*argv[:end], *added, *argv[end:]))
