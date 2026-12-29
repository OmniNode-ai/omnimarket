# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The apply command of the lab rollout, the command the applier port runs (OMN-27589).

``... runtime_lab_rollout_apply --overlay-clone PATH --ref REF --script PATH --namespace NS <image flags>`` archives
the overlay source at ``REF`` from the clone into a fresh directory, runs the overlay's own apply script there with
``--tier TIER --namespace NS --namespaced-only`` (the shared tier unless the command names another) and the four image flags the port appends, and removes the directory.
The apply script renders credential files into its tree and its work directory, so it never runs in the clone itself
(a clone it ran in is left dirty and stops following its branch). It runs with the deploy kubeconfig in ``KUBECONFIG``,
which the port sets. The exit is the apply script's own; an archive that fails exits 2 and applies nothing.
A word the node contract does not name exits 2 before anything runs; ``--dry-run`` anywhere prints and runs nothing.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_apply_words import (
    HandlerApplyWords,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import ModelApplyWords

EXIT_ARCHIVE_FAILED = 2

Run = Callable[[Sequence[str], Path | None, Mapping[str, str]], int]


def _run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
    return subprocess.run(list(argv), cwd=cwd, env=dict(env), check=False).returncode


def apply(
    *,
    overlay_clone: Path,
    ref: str,
    script: str,
    namespace: str,
    image_args: Sequence[str],
    tier: str = "shared",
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
        archived = run(
            (
                "git",
                "-C",
                str(overlay_clone),
                "archive",
                "--format=tar",
                f"--output={tarball}",
                ref,
            ),
            None,
            environ,
        )
        if archived != 0:
            sys.stderr.write(
                f"git archive of {ref} in {overlay_clone} exited {archived}\n"
            )
            return EXIT_ARCHIVE_FAILED
        if run(("tar", "-x", "-f", str(tarball), "-C", str(tree)), None, environ) != 0:
            sys.stderr.write(f"extracting the {ref} archive failed\n")
            return EXIT_ARCHIVE_FAILED
        argv = (
            "bash",
            str(tree / script),
            "--tier",
            tier,
            "--namespace",
            namespace,
            "--namespaced-only",
            *image_args,
        )
        return run(argv, tree, {**environ, "LAB_WORK_DIR": str(work)})
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None, *, run: Run = _run) -> int:
    handler = HandlerApplyWords()
    words = handler.handle(
        ModelApplyWords(words=tuple(sys.argv[1:] if argv is None else argv))
    )
    if words.exit_code is not None:
        sys.stdout.write(words.output)
        sys.stderr.write(words.error)
        return words.exit_code
    return apply(
        overlay_clone=Path(words.overlay_clone),
        ref=words.ref,
        script=words.script,
        namespace=words.namespace,
        image_args=words.passed,
        tier=words.tier,
        environ=host_store_environment(),
        scratch_root=Path(words.scratch_root) if words.scratch_root else None,
        run=run,
    )


if __name__ == "__main__":
    sys.exit(main())
