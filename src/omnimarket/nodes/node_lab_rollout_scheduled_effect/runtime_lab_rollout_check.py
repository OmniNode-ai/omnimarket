# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sign-in and answer check after a lab roll, the command the check port runs (OMN-27589).

``... runtime_lab_rollout_check --smoke-script PATH NAMESPACE`` prints one ``ModelRolloutCheck`` as JSON. It runs with
the deploy kubeconfig in ``KUBECONFIG`` (the check port sets it).

With ``--overlay-clone CLONE --ref REF`` the smoke script is the one committed at ``REF``, unpacked with the whole tree
of ``REF`` from the clone's objects into a folder of this run's own, so every file the script calls is there. The
clone's checked-out files are never read: a clone with local changes stops following its branch, and the check then
runs an old script against a new build (OMN-28151).

* ``signin_ok``: the sign-in server and onex-api finished their rollout, so their readiness probes (onex-api
  ``/health``) pass, and the smoke script's workflow submission with the lane's own API key reached 202.
* ``answer_ok``: the runtime finished its rollout (``/ready``) and the delegation the smoke script submitted has its
  ``delegation_events`` row under the same correlation id: the runtime answered and the projection recorded it.

A step that cannot run is a false field with the reason in ``detail``; the command itself exits 0 so the port reads
the JSON.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelRolloutCheck,
)

SIGNIN_DEPLOYMENTS: tuple[str, ...] = ("keycloak", "onex-api")
ANSWER_DEPLOYMENTS: tuple[str, ...] = ("omninode-runtime",)
_CORRELATION = re.compile(r"^== delegation_events row for correlation (\S+) ==$")

Run = Callable[
    [Sequence[str], dict[str, str] | None], "subprocess.CompletedProcess[str]"
]


def _run(
    argv: Sequence[str], env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        env={**host_store_environment(), **(env or {})},
        timeout=900,
        check=False,
    )


def answered(smoke_stdout: str) -> bool:
    """True when the smoke output shows a delegation_events row for the correlation id it submitted."""
    lines = smoke_stdout.splitlines()
    for index, line in enumerate(lines):
        match = _CORRELATION.match(line.strip())
        if match is None:
            continue
        correlation = match.group(1)
        for row in lines[index + 1 :]:
            if row.startswith("=="):
                break
            if row.strip().startswith(correlation):
                return True
    return False


def seed_complete(
    namespace: str, rollout_timeout: str, run: Run, notes: list[str]
) -> bool:
    """Wait for the newest seed Job of this namespace to complete: the smoke signs in with the key that Job seeds.

    The apply creates the seed Job and returns; a smoke submitted before it completes is refused for a key that is not
    there yet. A namespace with no seed Job has nothing to wait for.
    """
    listing = run(
        (
            "kubectl",
            "--namespace",
            namespace,
            "get",
            "jobs",
            "--sort-by=.metadata.creationTimestamp",
            "--output",
            "name",
        ),
        None,
    )
    if listing.returncode != 0:
        notes.append(
            f"the Jobs could not be listed: kubectl exited {listing.returncode}"
        )
        return False
    seeds = [ln.strip() for ln in listing.stdout.splitlines() if "seed" in ln]
    if not seeds:
        return True
    job = seeds[-1]
    done = run(
        (
            "kubectl",
            "--namespace",
            namespace,
            "wait",
            "--for=condition=complete",
            job,
            f"--timeout={rollout_timeout}",
        ),
        None,
    )
    if done.returncode != 0:
        notes.append(f"seed job {job} did not complete")
        return False
    return True


def check(
    namespace: str, smoke_script: Path, rollout_timeout: str, run: Run = _run
) -> ModelRolloutCheck:
    notes: list[str] = []

    def rolled(deployments: Sequence[str]) -> bool:
        ok = True
        for name in deployments:
            done = run(
                (
                    "kubectl",
                    "--namespace",
                    namespace,
                    "rollout",
                    "status",
                    f"deployment/{name}",
                    f"--timeout={rollout_timeout}",
                ),
                None,
            )
            if done.returncode != 0:
                ok = False
                notes.append(f"{name} not rolled out")
        return ok

    signin_ready = rolled(SIGNIN_DEPLOYMENTS)
    answer_ready = rolled(ANSWER_DEPLOYMENTS)
    seeded = seed_complete(namespace, rollout_timeout, run, notes)
    if seeded:
        smoke = run(("bash", str(smoke_script)), {"NAMESPACE": namespace})
        submitted = smoke.returncode == 0
        if not submitted:
            notes.append(
                f"smoke exited {smoke.returncode}: {smoke.stderr.strip()[-200:]}"
            )
    else:
        smoke = subprocess.CompletedProcess([], 1, "", "")
        submitted = False
    recorded = submitted and answered(smoke.stdout)
    if submitted and not recorded:
        notes.append("the submitted delegation has no delegation_events row")
    return ModelRolloutCheck(
        signin_ok=signin_ready and submitted,
        answer_ok=answer_ready and recorded,
        detail="; ".join(notes),
    )


def check_at_ref(
    namespace: str,
    overlay_clone: Path,
    ref: str,
    smoke_script: Path,
    rollout_timeout: str,
    run: Run = _run,
) -> ModelRolloutCheck:
    """:func:`check` with the smoke script as committed at ``ref``; a script that cannot be read passes nothing.

    The script is run from the whole tree of ``ref``, not alone: it calls the program beside it, which reads a file
    of the config folder, and a script run alone then fails every build (OMN-27589).
    """
    with tempfile.TemporaryDirectory(prefix="lab-rollout-check-") as scratch:
        packed = Path(scratch) / "tree.tar"
        tree = Path(scratch) / "tree"
        done = run(
            (
                "git",
                "-C",
                str(overlay_clone),
                "archive",
                "--format=tar",
                f"--output={packed}",
                ref,
            ),
            None,
        )
        if done.returncode == 0:
            with tarfile.open(packed) as archive:
                archive.extractall(tree, filter="data")
        script = tree / smoke_script
        if not script.is_file() or not script.read_text(encoding="utf-8").strip():
            return ModelRolloutCheck(
                signin_ok=False,
                answer_ok=False,
                detail=f"the smoke script {smoke_script} could not be read at {ref}: git exited {done.returncode}",
            )
        return check(namespace, script, rollout_timeout, run)


def main(argv: list[str] | None = None, *, run: Run = _run) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_check",
        description=__doc__,
    )
    parser.add_argument("--smoke-script", required=True, type=Path)
    parser.add_argument("--overlay-clone", type=Path)
    parser.add_argument("--ref")
    parser.add_argument("--rollout-timeout", required=True)
    parser.add_argument("namespace")
    args = parser.parse_args(argv)
    if (args.overlay_clone is None) != (args.ref is None):
        parser.error("--overlay-clone and --ref are given together or not at all")
    if args.overlay_clone is None:
        result = check(args.namespace, args.smoke_script, args.rollout_timeout, run)
    else:
        result = check_at_ref(
            args.namespace,
            args.overlay_clone,
            args.ref,
            args.smoke_script,
            args.rollout_timeout,
            run,
        )
    sys.stdout.write(json.dumps(result.model_dump()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
