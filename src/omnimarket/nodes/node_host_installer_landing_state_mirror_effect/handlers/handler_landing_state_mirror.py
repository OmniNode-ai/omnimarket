# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pull the lab landing controller's state files to the path the Mac readers read (OMN-27594).

Since the landing controller runs on the lab Temporal host, its state lives there, and the Mac readers of
``~/.local/state/omni/landing`` (the throughput tick, queue-status, the snapshot cutover, landing metrics) read a stopped
copy. This keeps that path equal to the lab copy, so every reader reads the live controller and none changes.

One run reads the lab copy once over ssh (which declared files exist, their sizes, and a hash of the last whole block of
the local copy of each append-only file as the lab holds it), then pulls:

* ``ticks.jsonl``, ``decisions.jsonl`` and ``cost.jsonl`` are append-only: only the bytes past the local end are fetched
  (``rsync --append``). A lab file shorter than the local one, or whose bytes differ at the local end, is a diverged
  history: refused by name, never overwritten.
* ``state.json``, ``last-facts.json`` and ``sidecar.json`` are replaced whole when their bytes differ (rsync compares
  checksums, writes a temporary file and renames it). The last two are what the snapshot cutover reads as the controller's
  facts and memory; a copy the pull does not carry freezes at the tick the stopped Mac controller last wrote.
* ``installed-revision.json`` is replaced whole when the lab has one. When the lab has none (a temporal install records its
  revision in ``landing_install.json``) the old local file is moved aside once, so a reader says "install unread" and never
  reports the stopped controller's old revision as behind main.

The lab controller is the only writer of this state: a loaded Mac controller agent refuses the pull (exit 3).
"""

from __future__ import annotations

import hashlib
import shlex
import subprocess
from collections.abc import Callable, Sequence
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.nodes.node_host_installer_landing_state_mirror_effect.models.model_landing_state_mirror import (
    ModelLandingStateMirrorRequest,
    ModelLandingStateMirrorResult,
    ProtocolLandingStateRunner,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# A Protocol is the container's service key; it is never instantiated here.
RUNNER_PROTOCOL: type[Any] = ProtocolLandingStateRunner

APPEND_FILES = ("ticks.jsonl", "decisions.jsonl", "cost.jsonl")
REPLACE_FILES = ("state.json", "last-facts.json", "sidecar.json")
REVISION_FILE = "installed-revision.json"
_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_host_installer_landing_state_mirror_effect")
        / "contract.yaml"
    ).read_text(encoding="utf-8")
)["pull_bounds"]
ANCHOR_BYTES: int = _BOUNDS["anchor_bytes"]
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")

# The one ssh read. Arguments: the directory, then ``name size`` pairs of the local append files. It prints
# ``name <present|absent> <size> <anchor>`` for every declared file; the anchor is the sha1 of the last whole 4096-byte
# block inside the first <size> bytes (the first <size> bytes when fewer), or ``-`` when the lab file is shorter.
REMOTE_READ = r"""
cd "$1" || exit 70
shift
anchor() {
  if [ "$2" -ge 4096 ]; then
    dd if="$1" bs=4096 skip=$(( ($2 - 4096) / 4096 )) count=1 2>/dev/null | sha1sum | cut -d' ' -f1
  else
    head -c "$2" "$1" | sha1sum | cut -d' ' -f1
  fi
}
for f in @REPLACED@ installed-revision.json; do
  if [ -f "$f" ]; then echo "$f present $(stat -c%s "$f") -"; else echo "$f absent 0 -"; fi
done
while [ $# -ge 2 ]; do
  f="$1"; local_size="$2"; shift 2
  if [ ! -f "$f" ]; then echo "$f absent 0 -"; continue; fi
  size=$(stat -c%s "$f")
  if [ "$size" -ge "$local_size" ] && [ "$local_size" -gt 0 ]; then
    echo "$f present $size $(anchor "$f" "$local_size")"
  else
    echo "$f present $size -"
  fi
done
"""
REMOTE_READ = REMOTE_READ.replace("@REPLACED@", " ".join(REPLACE_FILES))

Runner = Callable[[Sequence[str], int], subprocess.CompletedProcess[str]]
Seen = dict[str, tuple[bool, int, str]]


def run_command(argv: Sequence[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout, check=False
    )


def local_anchor(path: Path, size: int) -> str:
    """The anchor of the first ``size`` bytes of ``path``, as the lab read computes it."""
    if size <= 0:
        return "-"
    with path.open("rb") as fh:
        if size >= ANCHOR_BYTES:
            fh.seek(((size - ANCHOR_BYTES) // ANCHOR_BYTES) * ANCHOR_BYTES)
            data = fh.read(ANCHOR_BYTES)
        else:
            data = fh.read(size)
    return hashlib.sha1(data).hexdigest()  # an integrity probe, not a secret


def parse_source(raw: str) -> tuple[str, str] | None:
    host, sep, directory = raw.strip().partition(":")
    if not sep or not host or not directory or " " in host:
        return None
    return host, directory


class HandlerLandingStateMirror:
    """One pull. The command runner is the container's service for ProtocolLandingStateRunner, so a test needs no ssh."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _run(self) -> Runner:
        runner: Runner = self._container.get_service(RUNNER_PROTOCOL)
        return runner

    def handle(
        self, request: ModelLandingStateMirrorRequest
    ) -> ModelLandingStateMirrorResult:
        parsed = parse_source(request.source)
        if parsed is None:
            return ModelLandingStateMirrorResult(
                exit_code=2,
                reason=f"the source must be '<ssh host>:<directory>', got {request.source!r}",
            )
        if request.controller_loaded:
            return ModelLandingStateMirrorResult(
                exit_code=3,
                reason="a landing controller agent is loaded on this Mac: two writers of one state; "
                "the lab controller is the only owner",
            )
        host, directory = parsed
        dest = Path(request.destination)
        dest.mkdir(parents=True, exist_ok=True)
        read = self._read_remote(host, directory, dest, request.read_timeout_seconds)
        if isinstance(read, ModelLandingStateMirrorResult):
            return read
        bad = self._diverged(dest, read)
        if bad:
            return ModelLandingStateMirrorResult(
                exit_code=4,
                reason=f"{', '.join(bad)} on the lab is shorter than the copy here or differs at its end: "
                "a diverged history is never overwritten",
            )
        return self._pull(host, directory, dest, read, request.pull_timeout_seconds)

    def _read_remote(
        self, host: str, directory: str, dest: Path, timeout: int
    ) -> Seen | ModelLandingStateMirrorResult:
        sizes: list[str] = []
        for name in APPEND_FILES:
            path = dest / name
            sizes += [name, str(path.stat().st_size if path.is_file() else 0)]
        argv = [
            "ssh",
            *SSH_OPTIONS,
            host,
            "sh",
            "-c",
            shlex.quote(REMOTE_READ),
            "sh",
            directory,
            *sizes,
        ]
        result = self._run(argv, timeout)
        if result.returncode != 0:
            return ModelLandingStateMirrorResult(
                exit_code=1,
                reason=f"the one remote read of {host}:{directory} exited {result.returncode}: "
                f"{result.stderr.strip()[:200]}",
            )
        seen: Seen = {}
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 4 and parts[1] in ("present", "absent"):
                seen[parts[0]] = (parts[1] == "present", int(parts[2]), parts[3])
        return seen

    @staticmethod
    def _diverged(dest: Path, seen: Seen) -> list[str]:
        names: list[str] = []
        for name in APPEND_FILES:
            path = dest / name
            if not path.is_file() or path.stat().st_size == 0:
                continue
            mine = path.stat().st_size
            present, size, anchor = seen.get(name, (False, 0, "-"))
            if not present or size < mine or anchor != local_anchor(path, mine):
                names.append(name)
        return names

    def _pull(
        self, host: str, directory: str, dest: Path, seen: Seen, timeout: int
    ) -> ModelLandingStateMirrorResult:
        done: dict[str, str] = {}
        rsh = "ssh " + " ".join(SSH_OPTIONS)
        for name in (*APPEND_FILES, *REPLACE_FILES, REVISION_FILE):
            if not seen.get(name, (False, 0, "-"))[0]:
                done[name] = self._absent_on_lab(dest, name)
                continue
            flags = ["--append"] if name in APPEND_FILES else ["--checksum"]
            result = self._run(
                [
                    "rsync",
                    "-a",
                    *flags,
                    "-e",
                    rsh,
                    f"{host}:{directory}/{name}",
                    f"{dest}/",
                ],
                timeout,
            )
            if result.returncode != 0:
                return ModelLandingStateMirrorResult(
                    exit_code=1,
                    reason=f"rsync {name} exited {result.returncode}: {result.stderr.strip()[:200]}",
                    files=done,
                )
            done[name] = "appended" if name in APPEND_FILES else "replaced"
        return ModelLandingStateMirrorResult(
            exit_code=0, lab_tick=self._newest_tick(dest), files=done
        )

    @staticmethod
    def _absent_on_lab(dest: Path, name: str) -> str:
        stale = dest / name
        if name != REVISION_FILE or not stale.is_file():
            return "absent on the lab"
        aside = dest / f"{name}.pre-lab-mirror"
        if aside.exists():
            stale.unlink()
            return "absent on the lab; the old copy removed"
        stale.rename(aside)
        return f"absent on the lab; the old copy moved to {aside.name}"

    @staticmethod
    def _newest_tick(dest: Path) -> int | None:
        """The tick number of the last readable line of the pulled ticks.jsonl."""
        import json

        try:
            with (dest / "ticks.jsonl").open("rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 4_000_000))
                lines = fh.read().splitlines()
        except OSError:
            return None
        for raw in reversed(lines):
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("tick"), int):
                return int(row["tick"])
        return None
