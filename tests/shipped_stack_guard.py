# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep a test run off the shipped ``onex-self-hosted`` stack (OMN-26620).

The onex setup tests run the real ``onex stack`` commands in-process, so a test that fakes
nothing reaches ``docker compose`` on the machine that runs it. A program named ``docker`` is
put first on PATH for those tests: it hands a command that only reads to the docker that PATH
held before, refuses every other one, and records the refusal. ``open`` and ``osascript``,
which start and quit Docker Desktop on a Mac, are judged the same way. A program that a test
starts gets the guard before the real docker, whatever PATH the test gave it; a program of the
test's own that PATH finds first stays the one that runs. The fixture at the end installs
all this and fails the test that asked. A folder or a test module gets it by importing its name.

Not seen: a shell line or a child that itself sets another PATH or names the real docker by its
whole path, ``os.system`` and ``executable=``, and a program that talks to Docker's socket.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

_REFUSE = """#!/bin/sh
refuse() {
  printf '%s\\n' "$1" >> {record}
  echo "refused: a test run never starts or changes the shipped onex-self-hosted stack or Docker" >&2
  exit 1
}
"""

_DOCKER = (
    _REFUSE
    + """
compose_reads() {
  while [ $# -gt 0 ]; do
    case "$1" in
      -f|--file|-p|--project-name|--project-directory|--profile|--env-file|--ansi|--parallel|--progress)
        [ $# -ge 2 ] || return 1
        shift 2 ;;
      --*=*|--all-resources|--compatibility|--verbose) shift ;;
      *) break ;;
    esac
  done
  case "${1:-}" in
    ps|ls|images|logs|port|top|stats|events|config|version|--help) return 0 ;;
  esac
  return 1
}
only_reads() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --context|-c|--host|-H|--config|--log-level|-l) [ $# -ge 2 ] || return 1; shift 2 ;;
      --*=*|--debug|-D) shift ;;
      *) break ;;
    esac
  done
  case "${1:-}" in
    info|version|ps|images|inspect|logs|port|top|stats|events|--version|-v|--help) return 0 ;;
    compose) shift; compose_reads "$@"; return ;;
    container|image|volume|network|context|system|desktop)
      case "${2:-}" in
        ls|list|ps|inspect|logs|df|info|show|status|version|--help) return 0 ;;
      esac ;;
  esac
  return 1
}
only_reads "$@" || refuse "$*"
real="${{env}:-}"
[ -n "$real" ] || real={real}
if [ -z "$real" ]; then
  echo "docker: command not found" >&2
  exit 127
fi
exec "$real" "$@"
"""
)

_DESKTOP = (
    _REFUSE
    + """
case "$*" in
  {asks}) refuse "$*" ;;
esac
exec {real} "$@"
"""
)

# Kept from before any test: a test may replace ``shutil.which``.
_which = shutil.which

# How `open` and `osascript` name Docker Desktop. A link to a page about Docker is not one.
_ASKS = {
    "open": '*"-a "[Dd]ocker*|*/[Dd]ocker.app|*/[Dd]ocker.app/*|*com.docker*',
    "osascript": """*app*'"'[Dd]ocker*|*com.docker*""",
}


def _is(found: str | None, real: Path | None) -> bool:
    return bool(found and real and real.exists() and os.path.samefile(found, real))


@dataclass
class ShippedStackGuard:
    """The installed guard: its folder on PATH, what it stands before, and what it refused."""

    folder: Path
    real_docker_env: str = "ONEX_TEST_REAL_DOCKER"
    real: dict[str, Path | None] = field(default_factory=dict)

    @property
    def program(self) -> Path:
        return self.stand_in("docker")

    @property
    def record(self) -> Path:
        return self.folder / "refused.log"

    def stand_in(self, name: str) -> Path:
        """Each has a folder of its own, so PATH can get one without the others."""
        return self.folder / name / name

    def before(self, path: str, names: Iterable[str] | None = None) -> str:
        """``path`` with the stand-ins of these programs first; by default all."""
        folders = [str(self.stand_in(name).parent) for name in names or self.real]
        return os.pathsep.join([*folders, path])

    def write(self, real: Mapping[str, Path | None] | None = None) -> None:
        """Stand before these programs; by default before the ones PATH holds now."""
        if real is None:
            real = {
                name: Path(found) if (found := _which(name)) else None
                for name in ("docker", *_ASKS)
            }
        self.real = dict(real)
        for name, program in self.real.items():
            if name != "docker" and program is None:
                continue
            text = (
                (_DOCKER if name == "docker" else _DESKTOP)
                .replace("{record}", shlex.quote(str(self.record)))
                .replace("{env}", self.real_docker_env)
                .replace("{asks}", _ASKS.get(name, ""))
                .replace("{real}", shlex.quote(str(program or "")))
            )
            stand_in = self.stand_in(name)
            stand_in.parent.mkdir(parents=True, exist_ok=True)
            stand_in.write_text(text, encoding="utf-8")
            stand_in.chmod(0o755)

    def before_the_real_ones(self, start: Callable[..., None]) -> Callable[..., None]:
        """``subprocess.Popen.__init__`` with the guard before the real programs."""

        def started(popen: object, args: object, *rest: object, **more: object) -> None:
            env = more.get("env")
            given = os.environ if env is None else env
            assert isinstance(given, Mapping)
            path = str(given.get("PATH", os.defpath))
            found = [
                name
                for name, real in self.real.items()
                if _is(_which(name, path=path), real)
            ]
            if found:
                more["env"] = {**given, "PATH": self.before(path, found)}
            if (
                isinstance(args, Sequence)
                and not isinstance(args, str | bytes)
                and args
            ):
                first = os.fspath(args[0])
                for name, real in self.real.items():
                    if (
                        os.sep in str(first)
                        and Path(str(first)).exists()
                        and _is(str(first), real)
                    ):
                        args = [str(self.stand_in(name)), *args[1:]]
            start(popen, args, *rest, **more)

        return started

    def require_first_on_path(self, found: str | None) -> None:
        """Stop a test before it calls anything when ``docker`` is not this guard."""
        assert found == str(self.program), (
            f"the stack guard is not the docker on PATH (found {found}); "
            "nothing was called"
        )

    def take_refusals(self) -> list[str]:
        """What was refused so far, cleared."""
        if not self.record.exists():
            return []
        refused = self.record.read_text(encoding="utf-8").splitlines()
        self.record.unlink()
        return refused


@pytest.fixture(autouse=True)
def shipped_stack_guard(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ShippedStackGuard]:
    """No test here starts or changes the shipped stack on the machine that runs it
    (OMN-26620). A test that asks is refused and fails: it must fake compose
    (``cli_stack.run_compose``). Another PATH does not take the guard away."""
    guard = ShippedStackGuard(tmp_path_factory.mktemp("stack-guard"))
    guard.write()
    monkeypatch.setenv("PATH", guard.before(os.environ["PATH"]))
    monkeypatch.setattr(
        subprocess.Popen,
        "__init__",
        guard.before_the_real_ones(subprocess.Popen.__init__),
    )
    yield guard
    refused = guard.take_refusals()
    assert not refused, (
        "this test asked docker to start or change the shipped onex-self-hosted stack; "
        f"fake cli_stack.run_compose in it: {refused}"
    )
