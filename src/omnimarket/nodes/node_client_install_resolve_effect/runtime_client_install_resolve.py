# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_client_install_resolve_effect.runtime_client_install_resolve`` (OMN-27909).

Exit 0 only on ``pass`` or ``resume``; 1 on every refusal. Inside GitHub
Actions it appends ``decision=pass`` or ``decision=resume`` to the step output
(nothing on a refusal) and one line per receipt to the step summary.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from omnimarket.nodes.node_client_install_resolve_effect.container.container_client_install import (
    create_client_install_container,
)
from omnimarket.nodes.node_client_install_resolve_effect.handlers.handler_client_install_resolve import (
    HandlerClientInstallResolve,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    EnumInstallMode,
    ModelClientInstallRequest,
    ModelClientInstallResult,
)
from omnimarket.nodes.node_client_install_resolve_effect.protocols.client_install_runtime import (
    SubprocessClientInstallRuntime,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="client-install-resolve")
    parser.add_argument(
        "--mode", required=True, choices=[m.value for m in EnumInstallMode]
    )
    parser.add_argument("--tag", default="")
    parser.add_argument("--pyproject", default="")
    parser.add_argument("--dist", default="")
    parser.add_argument("--receipts", default="")
    parser.add_argument("--pull-request", type=int, default=None)
    parser.add_argument("--source-sha", default="")
    parser.add_argument("--expected-version", default="")
    parser.add_argument("--index-cutoff", default="")
    return parser


def build_request(
    argv: Sequence[str] | None, env: Mapping[str, str]
) -> ModelClientInstallRequest:
    parser = _parser()
    args = parser.parse_args(argv)
    mode = EnumInstallMode(args.mode)
    required = {
        EnumInstallMode.RELEASE: ("tag", "pyproject", "dist", "receipts"),
        EnumInstallMode.PULL_REQUEST: ("pull_request",),
        EnumInstallMode.REPLAY: ("source_sha", "expected_version", "index_cutoff"),
    }[mode]
    missing = [name for name in required if not getattr(args, name)]
    if missing:
        parser.error(f"--mode {mode.value} needs: {', '.join(missing)}")
    if mode is not EnumInstallMode.RELEASE and args.receipts:
        parser.error("--receipts is for release mode only")
    return ModelClientInstallRequest(
        mode=mode,
        repo_root=str(Path.cwd()),
        home_dir=env.get("HOME", ""),
        tag=args.tag,
        pyproject_path=args.pyproject,
        dist_dir=args.dist,
        receipts_dir=args.receipts,
        pull_request_number=args.pull_request,
        source_sha=args.source_sha,
        expected_version=args.expected_version,
        index_cutoff=args.index_cutoff,
        lab_work_unit_id=env.get("LAB_WORK_UNIT_ID", ""),
        lab_work_sha=env.get("LAB_WORK_SHA", ""),
    )


def report(result: ModelClientInstallResult, env: Mapping[str, str]) -> None:
    line = f"client-install-check: {result.answer.value} {result.detail}".strip()
    stream = sys.stdout if result.exit_code == 0 else sys.stderr
    stream.write(f"{line}\nreceipts: {result.receipts_dir or 'none written'}\n")
    output = env.get("GITHUB_OUTPUT")
    if output and result.exit_code == 0:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"decision={result.answer.value}\n")
    summary = env.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    rows = [line]
    groups: dict[str, list[str]] = {}
    for record in result.attempts:
        verdict = record.verdict.value if record.verdict else "not_run"
        key = f"py{record.interpreter}-{record.installer.value}"
        groups.setdefault(key, []).append(f"{record.role.value}={verdict}")
    rows += [f"| {key} | {' '.join(value)} |" for key, value in groups.items()]
    with open(summary, "a", encoding="utf-8") as handle:
        handle.write("\n".join(rows) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    runtime = SubprocessClientInstallRuntime()
    env = runtime.environment()
    handler = HandlerClientInstallResolve(create_client_install_container(runtime))
    result = handler.handle(build_request(argv, env))
    report(result, env)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
