# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a dev runtime change whose hand-off names no branch-deploy receipt at its head.

The pull request's head comes from ``--head-sha``, its body from ``--body-file`` and later hand-off comments from
``--comments-file``. With no ``--head-sha`` (a push, a local hook run) there is no hand-off to judge.
Changed files come from ``--changed-files`` (one path per line) or, with ``--base-ref``, ``git diff --name-only``.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .handlers.handler_branch_deploy_receipt_check import (
    HandlerBranchDeployReceiptCheck,
)
from .models.model_branch_deploy_receipt_check import (
    ModelBranchDeployReceiptCheckRequest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changed-files", help="file with one changed path per line")
    parser.add_argument("--base-ref", default="origin/dev")
    parser.add_argument("--head-sha", default="", help="the pull request head, 40 hex")
    parser.add_argument("--body-file", help="file with the pull request body")
    parser.add_argument("--comments-file", help="file with the PR's hand-off comments")
    args = parser.parse_args(argv)
    head_sha = args.head_sha
    if not head_sha:
        sys.stdout.write("no pull request head: no hand-off to judge\n")
        return 0
    if args.changed_files:
        changed = Path(args.changed_files).read_text(encoding="utf-8").split()
    else:
        changed = subprocess.run(
            ["git", "diff", "--name-only", f"{args.base_ref}...{head_sha}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
    texts = [Path(args.body_file).read_text(encoding="utf-8")] if args.body_file else []
    if args.comments_file:
        texts.append(Path(args.comments_file).read_text(encoding="utf-8"))
    result = HandlerBranchDeployReceiptCheck().handle(
        ModelBranchDeployReceiptCheckRequest(
            changed_files=tuple(changed),
            hand_off_texts=tuple(texts),
            head_sha=head_sha,
        )
    )
    for line in result.output_lines:
        sys.stdout.write(line + "\n")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
