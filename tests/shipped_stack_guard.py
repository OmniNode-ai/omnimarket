# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep a test run off the shipped ``onex-self-hosted`` stack (OMN-26620).

The onex setup tests run the real ``onex stack`` commands in-process, so a test that fakes
nothing reaches ``docker compose`` on the machine that runs it. A program named ``docker`` is
put first on PATH for those tests: it refuses every command that starts or changes the shipped
stack or Docker Desktop itself, records the refusal, and hands every other command to the docker that PATH held before.
The fixture that installs it fails the test that asked.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

_PROGRAM = """#!/bin/sh
shipped=0
changes=0
for arg in "$@"; do
  case "$arg" in
    */node_onex_setup_effect/stack/compose.yaml|onex-self-hosted|onex-self-hosted[-_]*|*=onex-self-hosted|desktop) shipped=1 ;;
    up|create|run|start|restart|stop|down|rm|kill|pause|unpause|scale) changes=1 ;;
  esac
done
if [ "$shipped" = 1 ] && [ "$changes" = 1 ]; then
  printf '%s\\n' "$*" >> {record}
  echo "refused: a test run never starts or changes the shipped onex-self-hosted stack or Docker" >&2
  exit 1
fi
if [ -z "${env}" ]; then
  echo "docker: command not found" >&2
  exit 127
fi
exec "${env}" "$@"
"""


@dataclass(frozen=True)
class ShippedStackGuard:
    """The installed guard: its folder on PATH and what it refused."""

    folder: Path
    real_docker_env: str = "ONEX_TEST_REAL_DOCKER"

    @property
    def program(self) -> Path:
        return self.folder / "docker"

    @property
    def record(self) -> Path:
        return self.folder / "refused.log"

    def write(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.program.write_text(
            _PROGRAM.replace("{record}", shlex.quote(str(self.record))).replace(
                "{env}", "{" + self.real_docker_env + "}"
            ),
            encoding="utf-8",
        )
        self.program.chmod(0o755)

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
