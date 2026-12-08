# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI entry point for node_github_repo_gateway_effect — the typed status reader.

Runs one read operation against a repo (and optionally a PR) and prints ONE
small typed JSON object to stdout — a compact, structured replacement for
``gh pr checks/view --json`` in a verify-before-accept loop.

Usage::

    python -m omnimarket.nodes.node_github_repo_gateway_effect \
        --operation pr_status --repo OmniNode-ai/omnimarket --pr 1683

    python -m omnimarket.nodes.node_github_repo_gateway_effect \
        --operation open_prs_list --repo OmniNode-ai/omnimarket

The GitHub token is resolved from the contract-declared ``secrets.GITHUB_TOKEN``
ref via the canonical secret-store resolver — no raw env read, no ``gh`` shell.
"""

from __future__ import annotations

import argparse
import json
import sys

from omnimarket.models.github_landing.model_transport_error import GitHubNotFoundError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch
from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_github_repo_gateway import (
    not_found_result,
)
from omnimarket.nodes.node_github_repo_gateway_effect.token_resolver import (
    resolve_github_token,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    RealGitHubReadTransport,
)

_OPERATIONS = [op.value for op in EnumGithubGatewayOperation]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="node_github_repo_gateway_effect",
        description="Typed GitHub repo status reader — one small typed object out.",
    )
    parser.add_argument(
        "--operation",
        required=True,
        choices=_OPERATIONS,
        help="Which read operation to run.",
    )
    parser.add_argument("--repo", required=True, help="GitHub repo slug (org/name).")
    parser.add_argument(
        "--pr",
        type=int,
        default=None,
        help="PR number (required for PR-scoped operations).",
    )
    parser.add_argument("--run-id", type=int, default=None, help="Workflow run id.")
    parser.add_argument("--job-id", type=int, default=None, help="Job id.")
    parser.add_argument(
        "--artifact-id", type=int, default=None, help="Artifact to fetch (bounded)."
    )
    parser.add_argument("--branch", default=None, help="workflow_runs: branch.")
    parser.add_argument(
        "--head-sha", default=None, help="Head sha (required for commit_check_runs)."
    )
    parser.add_argument(
        "--check-name",
        default=None,
        help="commit_check_runs: keep checks of this name.",
    )
    parser.add_argument("--workflow", default=None, help="workflow_runs: workflow.")
    parser.add_argument("--event", default=None, help="workflow_runs: event.")
    parser.add_argument("--status", default=None, help="workflow_runs: status.")
    parser.add_argument("--limit", type=int, default=None, help="List read limit.")
    parser.add_argument(
        "--tail-bytes", type=int, default=None, help="job_log_tail: bytes kept."
    )
    parser.add_argument(
        "--offset-bytes", type=int, default=None, help="job_log_tail: window start."
    )
    parser.add_argument(
        "--length-bytes", type=int, default=None, help="job_log_tail: window size."
    )
    parser.add_argument(
        "--step", default=None, help="job_log_tail: one step's lines, by name."
    )
    parser.add_argument(
        "--max-bytes", type=int, default=None, help="artifacts: archive size cap."
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print the JSON (default: compact one line).",
    )
    args = parser.parse_args(argv)

    optional = {
        "run_id": args.run_id,
        "job_id": args.job_id,
        "artifact_id": args.artifact_id,
        "branch": args.branch,
        "head_sha": args.head_sha,
        "check_name": args.check_name,
        "workflow": args.workflow,
        "event": args.event,
        "status": args.status,
        "limit": args.limit,
        "tail_bytes": args.tail_bytes,
        "offset_bytes": args.offset_bytes,
        "length_bytes": args.length_bytes,
        "step": args.step,
        "max_bytes": args.max_bytes,
    }
    request = ModelGithubGatewayRequest.model_validate(
        {
            "operation": EnumGithubGatewayOperation(args.operation),
            "repo": args.repo,
            "pr_number": args.pr,
            **{k: v for k, v in optional.items() if v is not None},
        }
    )

    token = resolve_github_token()
    transport = RealGitHubReadTransport(token)
    try:
        result = dispatch(request, transport)
    except GitHubNotFoundError as exc:
        result = not_found_result(request, exc)

    payload = result.model_dump(mode="json")
    if args.pretty:
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
