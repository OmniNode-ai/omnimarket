# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first step of the lab dev build: poll the dev head, read the registry, decide, write the answer (OMN-27641).

``python -m omnimarket.nodes.node_lab_dev_build_decision_compute.runtime_lab_dev_build_decide`` reads the head of the dev branch over HTTPS, the runtime
and onex-api tags (and the build labels of the runtime tags) from the lab registry, and the pinned commits from the
extras file, asks the node's decision and writes the answer as a shell-sourceable file for the later steps. The CronJob
declares the addresses, repositories and read timeout. The command prints
one JSON line. Exit 0 is build, skip or wait, 3 is hold, 2 is a read or declaration that cannot be used (no answer
file). The four ``--infra-*`` arguments come together: with them the answer is wait while the infra dev head has no
runtime base in the registry and is younger than the declared wait. Scheduled polls omit --build-request.
For an early build pass --build-request '{"source":"lab-update","head":"<40 hex>"}' or use the source
"runtime-image-change". A request for a different head cannot expedite the current one.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from omnimarket.handlers.lab_dev_build_decision import (
    LabDevBuildError,
    parse_extras,
)
from omnimarket.handlers.lab_dev_build_reads import (
    Fetch,
    HttpImageTagSource,
    ProtocolRegistryReader,
    fetch_commit_time,
    fetch_dev_head,
    make_fetch,
    read_registry,
    render_env,
)
from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelInfraBaseReading,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDemand,
)
from omnimarket.nodes.node_lab_dev_build_decision_compute.handlers.handler_lab_dev_build_decision import (
    decide_lab_dev_build,
)

EXIT_REFUSED = 2
EXIT_HOLD = 3


_OPEN_READ = argparse.FileType("r", encoding="utf-8")
_OPEN_WRITE = argparse.FileType("w", encoding="utf-8")


def _read(path: str) -> str:
    with _OPEN_READ(path) as handle:
        text: str = handle.read()
    return text


def _write(path: str, text: str) -> None:
    with _OPEN_WRITE(path) as handle:
        handle.write(text)


def _now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch_head: Callable[..., str] = fetch_dev_head,
    fetch_committed_at: Callable[..., datetime] = fetch_commit_time,
    registry_factory: Callable[
        [str, Fetch], ProtocolRegistryReader
    ] = HttpImageTagSource,
    clock: Callable[[], datetime] = _now,
    write: Callable[[str], object] = sys.stdout.write,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--git-url",
        required=True,
        help="the smart HTTP git-upload-pack address of the repository",
    )
    parser.add_argument("--branch", required=True)
    parser.add_argument("--registry-url", required=True)
    parser.add_argument("--runtime-repository", required=True)
    parser.add_argument("--api-repository", required=True)
    parser.add_argument("--extras-file", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--timeout-seconds", type=int, required=True)
    parser.add_argument(
        "--build-request",
        type=ModelLabDevBuildDemand.model_validate_json,
        help="JSON with source (lab-update or runtime-image-change) and the requested full dev head",
    )
    parser.add_argument("--infra-git-url")
    parser.add_argument("--infra-branch")
    parser.add_argument("--infra-base-repository")
    parser.add_argument("--infra-base-wait-seconds", type=int)
    args = parser.parse_args(argv)
    infra_args = (
        args.infra_git_url,
        args.infra_branch,
        args.infra_base_repository,
        args.infra_base_wait_seconds,
    )
    if 0 < infra_args.count(None) < len(infra_args):
        parser.error("the four --infra-* arguments come together")

    now = clock()
    fetch = make_fetch(args.timeout_seconds)
    try:
        extras_text = _read(args.extras_file)
        extras = parse_extras(extras_text, now)
        registry = registry_factory(args.registry_url, fetch)
        head = fetch_head(args.branch, url=args.git_url, fetch=fetch)
        reading = read_registry(registry, args.runtime_repository)
        infra = None
        if args.infra_git_url is not None:
            infra_head = fetch_head(
                args.infra_branch, url=args.infra_git_url, fetch=fetch
            )
            infra = ModelInfraBaseReading(
                head=infra_head,
                head_committed_at=fetch_committed_at(
                    infra_head, url=args.infra_git_url, fetch=fetch
                ),
                base_tags=registry.tags(args.infra_base_repository),
                wait_seconds=args.infra_base_wait_seconds,
            )
        decision = decide_lab_dev_build(
            ModelLabDevBuildDecisionRequest(
                head=head,
                extras=extras,
                base_tag=reading.base_tag,
                newest_build=reading.newest_build,
                api_tags=registry.tags(args.api_repository),
                now=now,
                infra=infra,
                demand=args.build_request,
            )
        )
    except LabDevBuildError as error:
        sys.stderr.write(f"lab-dev-build: {error}\n")
        return EXIT_REFUSED
    _write(args.out, render_env(decision))
    write(
        json.dumps(
            {
                "action": decision.action.value,
                "reason": decision.reason,
                "head": decision.head,
                "tag": decision.tag,
                "base": decision.base_tag,
                "extras": list(decision.extras),
            }
        )
        + "\n"
    )
    return EXIT_HOLD if decision.action is EnumDevBuildAction.HOLD else 0


__all__: list[str] = ["EXIT_HOLD", "EXIT_REFUSED", "main"]

if __name__ == "__main__":
    sys.exit(main())
