# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real effects of the gated runtime sync: kubectl against the job's own
kubeconfig, the GitHub REST API, and the image registry through the aws CLI.

Every adapter fails closed. A command that exits non-zero, times out or prints
something unparseable yields None, UNKNOWN or FactUnavailableError, which the
handler refuses on. None of them turns an unread fact into a passing one. Every
name they read (Application, namespaces, pin files, grant anchor) comes from the
committed ``ModelSyncTarget``.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.handlers.handler_prod_runtime_argocd_sync import (
    split_image,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.models import (
    EnumProdHealth,
    ModelCheckoutFacts,
    ModelMainMergeReceipt,
    ModelStagingGreenReport,
    ModelSyncTarget,
    ModelSyncWait,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.protocols import (
    FactUnavailableError,
)

SEED_IMAGE_PATH = "/spec/template/spec/containers/0/image"
_BAD_POD_REASONS = ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "Error")
_BAR_REVISION = re.compile(r'^BAR_REVISION\s*=\s*"([^"]+)"', re.MULTILINE)


def read_sync_state(status: Mapping[str, Any], revision: str) -> ModelSyncWait:
    """Classify one Argo application status into a settled verdict.

    Argo reports an application OutOfSync while any tracked resource is absent
    from the declared tree and awaits pruning. A superseded resource never
    prunes itself, so an application-level ``Synced`` can be permanently out of
    reach and waiting on it fails a rollout that in fact landed (OMN-28219).
    The deployed set is what matters: a resource that is out of sync only
    because it awaits pruning is recorded and does not block.
    """
    operation: Any = status.get("operationState") or {}
    phase = operation.get("phase")
    sync: Any = status.get("sync") or {}
    sync_status = sync.get("status")
    health_status = (status.get("health") or {}).get("status")
    synced_revision = (operation.get("syncResult") or {}).get("revision")

    blocking: list[str] = []
    prunable: list[str] = []
    for resource in status.get("resources") or []:
        if not isinstance(resource, Mapping):
            continue
        if resource.get("status") == "Synced":
            continue
        if resource.get("status") is None:
            continue
        name = f"{resource.get('kind') or '?'}/{resource.get('name') or '?'}"
        if resource.get("requiresPruning"):
            prunable.append(name)
        else:
            blocking.append(name)

    settled = (
        phase == "Succeeded"
        and synced_revision == revision
        and health_status == "Healthy"
        and not blocking
    )
    return ModelSyncWait(
        settled=settled,
        phase=phase,
        sync_status=sync_status,
        health_status=health_status,
        synced_revision=synced_revision,
        blocking=tuple(blocking),
        prunable=tuple(prunable),
    )


def run_command(args: Sequence[str], *, timeout: int) -> tuple[int, str]:
    """Run one command; ``(returncode, stdout)``. Every failure is a non-zero code."""
    try:
        completed = subprocess.run(
            list(args), capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return completed.returncode, completed.stdout


def load_target(path: Path) -> ModelSyncTarget:
    """The committed sync target. An unreadable or incomplete file raises; the caller refuses."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelSyncTarget.model_validate(document)


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class Kubectl:
    """kubectl bound to one kubeconfig: the cluster the sync mutates is the one every read probes."""

    def __init__(self, kubeconfig: str, *, timeout_seconds: int) -> None:
        self._kubeconfig = kubeconfig
        self._timeout = timeout_seconds

    def _base(self, namespace: str) -> list[str]:
        return [
            "kubectl",
            "--kubeconfig",
            self._kubeconfig,
            "-n",
            namespace,
            f"--request-timeout={self._timeout}s",
        ]

    def json(self, namespace: str, *args: str) -> Any | None:
        rc, out = run_command(
            [*self._base(namespace), *args, "-o", "json"], timeout=self._timeout
        )
        if rc != 0:
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return None

    def run(self, namespace: str, *args: str) -> bool:
        rc, _ = run_command([*self._base(namespace), *args], timeout=self._timeout)
        return rc == 0


class KubectlHealthProbe:
    """Production namespace health from its Deployments and pods. UNKNOWN unless the cluster answered."""

    def __init__(self, kubectl: Kubectl, target: ModelSyncTarget) -> None:
        self._kubectl = kubectl
        self._namespace = target.destination_namespace

    def probe(self) -> EnumProdHealth:
        deployments = self._kubectl.json(self._namespace, "get", "deployments")
        pods = self._kubectl.json(self._namespace, "get", "pods")
        if not isinstance(deployments, Mapping) or not isinstance(pods, Mapping):
            return EnumProdHealth.UNKNOWN
        items = deployments.get("items") or []
        if not items:
            return EnumProdHealth.UNKNOWN
        for deployment in items:
            conditions = (deployment.get("status") or {}).get("conditions") or []
            available = [c for c in conditions if c.get("type") == "Available"]
            if not available or available[0].get("status") != "True":
                return EnumProdHealth.UNHEALTHY
        for pod in pods.get("items") or []:
            for status in (pod.get("status") or {}).get("containerStatuses") or []:
                reason = ((status.get("state") or {}).get("waiting") or {}).get(
                    "reason"
                )
                if reason in _BAD_POD_REASONS:
                    return EnumProdHealth.UNHEALTHY
        return EnumProdHealth.HEALTHY


def _github_get(url: str, token: str, accept: str, timeout: int) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body: bytes = response.read()
            return body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FactUnavailableError(f"GET {url}: {exc}") from exc


class GitHubMainGrantAnchor:
    """The grant registry at the deploy branch through the contents API, never the checkout."""

    def __init__(self, token: str, target: ModelSyncTarget) -> None:
        self._token = token
        self._timeout = target.command_timeout_seconds
        self._url = (
            f"{target.github_api_url}/repos/{target.grant_repository}/contents/{target.grant_path}"
            f"?ref={target.grant_ref}"
        )

    def fetch(self) -> bytes:
        return _github_get(
            self._url, self._token, "application/vnd.github.raw+json", self._timeout
        )


class GitHubMainReceipts:
    """The merged pull request behind a deploy-branch commit, and who approved it at its last review."""

    def __init__(self, token: str, target: ModelSyncTarget) -> None:
        self._token = token
        self._timeout = target.command_timeout_seconds
        self._base = f"{target.github_api_url}/repos/{target.source_repository}"

    def _json(self, path: str) -> Any:
        raw = _github_get(
            f"{self._base}/{path}",
            self._token,
            "application/vnd.github+json",
            self._timeout,
        )
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FactUnavailableError(f"{path}: not JSON") from exc

    def read(self, revision: str) -> ModelMainMergeReceipt:
        pulls = self._json(f"commits/{revision}/pulls")
        if not isinstance(pulls, list):
            raise FactUnavailableError(f"commits/{revision}/pulls: not a list")
        merged = [
            p
            for p in pulls
            if isinstance(p, Mapping) and p.get("merge_commit_sha") == revision
        ]
        if len(merged) != 1:
            raise FactUnavailableError(
                f"{len(merged)} pull requests merged as {revision}, expected exactly one"
            )
        pull = merged[0]
        number = int(pull["number"])
        reviews = self._json(f"pulls/{number}/reviews?per_page=100")
        if not isinstance(reviews, list):
            raise FactUnavailableError(f"pulls/{number}/reviews: not a list")
        latest: dict[str, str] = {}
        for review in reviews:
            login = str((review.get("user") or {}).get("login") or "")
            state = str(review.get("state") or "")
            if login and state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                latest[login] = state
        return ModelMainMergeReceipt(
            number=number,
            base=str((pull.get("base") or {}).get("ref") or ""),
            merged=bool(pull.get("merged_at")),
            author=str((pull.get("user") or {}).get("login") or ""),
            body=str(pull.get("body") or ""),
            approvers=tuple(
                sorted(login for login, state in latest.items() if state == "APPROVED")
            ),
        )


class StagingGreenFile:
    """The report the workflow resolved from the staging-green bar run. None when absent or unreadable."""

    def __init__(self, path: Path | None) -> None:
        self._path = path

    def report(self) -> ModelStagingGreenReport | None:
        if self._path is None or not self._path.is_file():
            return None
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            return ModelStagingGreenReport.model_validate(payload)
        except (OSError, ValueError):
            return None


def _load_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None


def _seed_job_digest(document: Any, seed_job: str) -> str | None:
    """The digest the seed Job patch replaces the container image with."""
    if not isinstance(document, Mapping):
        return None
    for patch in document.get("patches") or []:
        if (
            not isinstance(patch, Mapping)
            or (patch.get("target") or {}).get("name") != seed_job
        ):
            continue
        try:
            ops = yaml.safe_load(str(patch.get("patch") or ""))
        except yaml.YAMLError:
            continue
        for op in ops if isinstance(ops, list) else []:
            if (
                isinstance(op, Mapping)
                and op.get("op") == "replace"
                and op.get("path") == SEED_IMAGE_PATH
            ):
                parsed = split_image(str(op.get("value") or ""))
                return parsed[1] if parsed else None
    return None


class TreeCheckout:
    """Facts read from the checked-out infrastructure tree the sync deploys."""

    def __init__(self, repo_root: Path, target: ModelSyncTarget) -> None:
        self._root = repo_root
        self._target = target

    def facts(self) -> ModelCheckoutFacts:
        target = self._target
        rc, out = run_command(
            ["git", "-C", str(self._root), "rev-parse", "HEAD"],
            timeout=target.command_timeout_seconds,
        )
        revision = out.strip() if rc == 0 else None
        common = _load_yaml(self._root / target.common_kustomization)
        common_digest = None
        if isinstance(common, Mapping):
            for image in common.get("images") or []:
                if isinstance(image, Mapping) and str(image.get("name", "")).endswith(
                    target.runtime_repository_suffix
                ):
                    common_digest = str(image.get("digest") or "") or None
        try:
            engine = (self._root / target.bar_engine).read_text(encoding="utf-8")
            match = _BAR_REVISION.search(engine)
            bar_revision = match.group(1) if match else None
        except OSError:
            bar_revision = None
        return ModelCheckoutFacts(
            revision=revision,
            common_runtime_digest=common_digest,
            seed_job_runtime_digest=_seed_job_digest(
                _load_yaml(self._root / target.runtime_kustomization), target.seed_job
            ),
            bar_revision=bar_revision,
        )


class KubectlLiveRuntime:
    def __init__(self, kubectl: Kubectl, target: ModelSyncTarget) -> None:
        self._kubectl = kubectl
        self._namespace = target.destination_namespace
        self._deployment = target.runtime_deployment
        self._marker = target.runtime_repository_suffix + "@"

    def live_runtime_image(self) -> str | None:
        deployment = self._kubectl.json(
            self._namespace, "get", f"deployment/{self._deployment}"
        )
        if not isinstance(deployment, Mapping):
            return None
        template = (deployment.get("spec") or {}).get("template") or {}
        containers = (template.get("spec") or {}).get("containers") or []
        images = {
            str(c.get("image"))
            for c in containers
            if self._marker in str(c.get("image"))
        }
        return images.pop() if len(images) == 1 else None

    def runtime_pod_images(self) -> list[str] | None:
        pods = self._kubectl.json(self._namespace, "get", "pods")
        if not isinstance(pods, Mapping):
            return None
        images: list[str] = []
        for pod in pods.get("items") or []:
            metadata = pod.get("metadata") or {}
            if (
                metadata.get("deletionTimestamp")
                or (pod.get("status") or {}).get("phase") != "Running"
            ):
                continue
            for container in (pod.get("spec") or {}).get("containers") or []:
                image = str(container.get("image") or "")
                if self._marker in image:
                    images.append(image)
        return images


class AwsImageTags:
    """Registry tags of one digest, through ``aws ecr describe-images`` in the repository's own registry."""

    def __init__(self, target: ModelSyncTarget) -> None:
        self._timeout = target.command_timeout_seconds

    def tags(self, repository: str, digest: str) -> list[str] | None:
        host, _, name = repository.partition("/")
        registry_id = host.split(".", 1)[0]
        if not registry_id.isdigit() or not name:
            return None
        rc, out = run_command(
            [
                "aws",
                "ecr",
                "describe-images",
                "--registry-id",
                registry_id,
                "--repository-name",
                name,
                "--image-ids",
                f"imageDigest={digest}",
                "--output",
                "json",
            ],
            timeout=self._timeout,
        )
        if rc != 0:
            return None
        try:
            details = json.loads(out).get("imageDetails") or []
        except (json.JSONDecodeError, AttributeError):
            return None
        if len(details) != 1:
            return None
        return [str(tag) for tag in details[0].get("imageTags") or []]


class KubectlArgoApplication:
    """The runtime Application CR. A sync is an ``operation`` set on it, as Argo CD's own CLI sets it."""

    def __init__(
        self, kubectl: Kubectl, target: ModelSyncTarget, *, poll_seconds: int
    ) -> None:
        self._kubectl = kubectl
        self._namespace = target.application_namespace
        self._name = f"application/{target.application}"
        self._poll = poll_seconds

    def read_application(self) -> Mapping[str, Any] | None:
        application = self._kubectl.json(self._namespace, "get", self._name)
        return application if isinstance(application, Mapping) else None

    def start_sync(self, revision: str, initiated_by: str) -> bool:
        operation = {
            "operation": {
                "initiatedBy": {"username": initiated_by},
                "sync": {"revision": revision, "prune": False},
            }
        }
        return self._kubectl.run(
            self._namespace,
            "patch",
            self._name,
            "--type",
            "merge",
            "-p",
            json.dumps(operation),
        )

    def wait_synced(self, revision: str, timeout_seconds: int) -> ModelSyncWait:
        deadline = time.monotonic() + timeout_seconds
        reading = ModelSyncWait(settled=False)
        while time.monotonic() < deadline:
            status: Any = (self.read_application() or {}).get("status") or {}
            reading = read_sync_state(status, revision)
            if reading.phase in {"Failed", "Error"}:
                return reading
            if reading.settled:
                return reading
            time.sleep(self._poll)
        return reading


__all__ = [
    "AwsImageTags",
    "GitHubMainGrantAnchor",
    "GitHubMainReceipts",
    "Kubectl",
    "KubectlArgoApplication",
    "KubectlHealthProbe",
    "KubectlLiveRuntime",
    "StagingGreenFile",
    "SystemClock",
    "TreeCheckout",
    "load_target",
    "read_sync_state",
    "run_command",
]
