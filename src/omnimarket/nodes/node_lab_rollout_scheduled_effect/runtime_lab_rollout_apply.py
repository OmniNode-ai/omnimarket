# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The apply command of the lab rollout, the command the applier port runs (OMN-27589).

``... runtime_lab_rollout_apply --overlay-clone PATH --ref REF --script PATH --namespace NS <image flags>`` archives
the overlay source at ``REF`` from the clone into a fresh directory, runs the overlay's own apply script there with
``--tier TIER --namespace NS --namespaced-only`` (the shared tier unless the command names another) and the four image flags the port appends, and removes the directory.
The apply script renders credential files into its tree and its work directory, so it never runs in the clone itself
(a clone it ran in is left dirty and stops following its branch). It runs with the deploy kubeconfig in ``KUBECONFIG``,
which the port sets. The exit is the apply script's own; an archive that fails exits 2 and applies nothing.
``--leave-out DIR``, one per recorded member hold, keeps that member's overlay directory out of the copy, so the script
does not apply it (OMN-27589).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from omnimarket.handlers.host_store_environment import host_store_environment

EXIT_ARCHIVE_FAILED = 2

Run = Callable[[Sequence[str], Path | None, Mapping[str, str]], int]


def _run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
    return subprocess.run(argv, cwd=cwd, env=env, check=False).returncode


def apply(
    *,
    overlay_clone: Path,
    ref: str,
    script: str,
    namespace: str,
    image_args: Sequence[str],
    tier: str = "shared",
    leave_out: Sequence[str] = (),
    environ: Mapping[str, str],
    scratch_root: Path | None = None,
    run: Run = _run,
) -> int:
    """Archive ``ref`` of the clone, run the apply script in the archive, remove it; return the script's exit."""
    root = Path(tempfile.mkdtemp(prefix="lab-rollout-apply-", dir=scratch_root))
    try:
        tree = root / "src"
        work = root / "work"
        tree.mkdir()
        work.mkdir()
        tarball = root / "overlay.tar"
        for step in (
            ("git", "-C", str(overlay_clone), "archive", f"--output={tarball}", ref),
            (
                *("tar", "-x", "-f", str(tarball), "-C", str(tree)),
                *(f"--exclude={name}" for name in leave_out),
            ),
        ):
            if run(step, None, environ) != 0:
                sys.stderr.write(f"{step[0]} of {ref} failed\n")
                return EXIT_ARCHIVE_FAILED
        return run(
            (
                "bash",
                str(tree / script),
                *("--tier", tier, "--namespace", namespace, "--namespaced-only"),
                *image_args,
            ),
            tree,
            {**environ, "LAB_WORK_DIR": str(work)},
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None, *, run: Run = _run) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_apply",
        description=__doc__,
    )
    parser.add_argument("--overlay-clone", required=True, type=Path)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--script", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--tier", default="shared")
    parser.add_argument("--scratch-root", type=Path)
    parser.add_argument("--leave-out", action="append", default=[])
    args, image_args = parser.parse_known_args(argv)
    return apply(
        overlay_clone=args.overlay_clone,
        ref=args.ref,
        script=args.script,
        namespace=args.namespace,
        image_args=image_args,
        tier=args.tier,
        leave_out=args.leave_out,
        environ=host_store_environment(),
        scratch_root=args.scratch_root,
        run=run,
    )


if __name__ == "__main__":
    sys.exit(main())
