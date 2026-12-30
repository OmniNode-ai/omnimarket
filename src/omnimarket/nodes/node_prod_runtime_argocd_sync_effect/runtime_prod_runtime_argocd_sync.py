# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the gated runtime sync from the production deploy workflow (OMN-20068).

The workflow job calls this once, after it has built a kubeconfig for the
production cluster and resolved the staging-green report. It names the digest,
the dispatcher, the report, the checkout and the committed target file in that
checkout. Health, the grant, the checked-out commit, its pins, its pull
request, the live rollback target and the Application are all read here, by
the node's own effects.

Exit codes: 0 synced and read back, 1 refused (nothing synced), 2 usage,
3 the sync started and did not finish cleanly (production was touched).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from omnimarket.inference.secret_store_resolver import resolve_api_key_async
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.adapters import (
    AwsImageTags,
    GitHubMainGrantAnchor,
    GitHubMainReceipts,
    Kubectl,
    KubectlArgoApplication,
    KubectlHealthProbe,
    KubectlLiveRuntime,
    StagingGreenFile,
    SystemClock,
    TreeCheckout,
    load_target,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.handlers import (
    EXIT_USAGE,
    HandlerProdRuntimeArgocdSync,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.models import (
    ModelProdRuntimeSyncRequest,
    ModelProdRuntimeSyncResult,
)


def _secret(ref: str) -> str:
    """A secret (declared in contract.yaml) through the secret store; empty when it does not resolve."""
    try:
        value = asyncio.run(resolve_api_key_async(ref, required=False))
    except (RuntimeError, ValueError):
        return ""
    return value.get_secret_value() if value is not None else ""


def build_parser() -> argparse.ArgumentParser:
    """The whole argv surface. Nothing here can assert health, a revision, a grant or a bypass."""
    parser = argparse.ArgumentParser(
        prog="python -m omnimarket.nodes.node_prod_runtime_argocd_sync_effect.runtime_prod_runtime_argocd_sync",
        description="Gate, then sync, production's runtime Argo CD application (OMN-20068).",
    )
    parser.add_argument(
        "--target-digest",
        required=True,
        help="sha256:<hex> of the runtime image to promote",
    )
    parser.add_argument(
        "--requested-by", required=True, help="the dispatcher (github.actor)"
    )
    parser.add_argument(
        "--initiated-by",
        required=True,
        help="attribution recorded on the Argo CD operation",
    )
    parser.add_argument(
        "--staging-green-report",
        default="",
        help="the resolved staging-green report; empty means absent",
    )
    parser.add_argument(
        "--repo-root", required=True, help="the infrastructure checkout being deployed"
    )
    parser.add_argument(
        "--target-file",
        required=True,
        help="the committed sync target, relative to --repo-root",
    )
    parser.add_argument(
        "--kubeconfig", required=True, help="the job-local production kubeconfig"
    )
    parser.add_argument(
        "--outputs-file",
        default="",
        help="where to append outcome lines (GITHUB_OUTPUT)",
    )
    parser.add_argument(
        "--summary-file",
        default="",
        help="where to append the check table (GITHUB_STEP_SUMMARY)",
    )
    return parser


def _publish(result: ModelProdRuntimeSyncResult, outputs: str, summary: str) -> None:
    if outputs:
        with open(outputs, "a", encoding="utf-8") as handle:
            handle.write(f"outcome={result.outcome.value}\n")
            handle.write(f"rollback_digest={result.rollback_digest or ''}\n")
            handle.write(f"synced_revision={result.synced_revision or ''}\n")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### runtime sync: {result.outcome.value}\n\n")
            for check in result.checks:
                verdict = "PASS" if check.passed else "FAIL"
                handle.write(f"- {verdict} {check.check.value}: {check.detail}\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    kubeconfig = args.kubeconfig
    grant_token = _secret("CROSS_REPO_PAT")
    receipt_token = _secret("GITHUB_TOKEN")
    missing = [
        name
        for name, value in (
            ("--kubeconfig", kubeconfig),
            ("CROSS_REPO_PAT", grant_token),
            ("GITHUB_TOKEN", receipt_token),
        )
        if not value
    ]
    if missing:
        sys.stderr.write(
            f"usage: {missing} must be set; nothing was read and nothing was synced\n"
        )
        return EXIT_USAGE
    repo_root = Path(args.repo_root)
    try:
        target = load_target(repo_root / args.target_file)
    except (OSError, ValueError, ValidationError) as exc:
        sys.stderr.write(
            f"usage: the sync target {args.target_file} is unreadable: {exc}\n"
        )
        return EXIT_USAGE
    kubectl = Kubectl(kubeconfig, timeout_seconds=target.command_timeout_seconds)
    handler = HandlerProdRuntimeArgocdSync(
        clock=SystemClock(),
        health=KubectlHealthProbe(kubectl, target),
        grants=GitHubMainGrantAnchor(grant_token, target),
        staging_green=StagingGreenFile(
            Path(args.staging_green_report) if args.staging_green_report else None
        ),
        checkout=TreeCheckout(repo_root, target),
        receipts=GitHubMainReceipts(receipt_token, target),
        live=KubectlLiveRuntime(kubectl, target),
        image_tags=AwsImageTags(target),
        argo=KubectlArgoApplication(kubectl, target, poll_seconds=target.poll_seconds),
    )
    result = handler.handle(
        ModelProdRuntimeSyncRequest(
            target_digest=args.target_digest,
            requested_by=args.requested_by,
            initiated_by=args.initiated_by,
            target=target,
        )
    )
    sys.stdout.write(json.dumps(result.model_dump(mode="json"), indent=2) + "\n")
    _publish(result, args.outputs_file, args.summary_file)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
