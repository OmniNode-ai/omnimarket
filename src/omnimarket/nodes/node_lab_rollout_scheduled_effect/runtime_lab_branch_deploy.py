# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deploy one omnimarket head to the lab Kubernetes namespace before it merges, and release it (OMN-27589).

``... runtime_lab_branch_deploy deploy --sha SHA --registry-root ROOT --state-dir DIR [--hold-hours N]`` runs on the host
the lab rollout unit runs on, started through the host store reader with the rollout's declared settings-store keys
(the registry, the four images, the namespace, the apply, check and status commands, both kubeconfigs), so it reads no
value from a file and names no host. One deploy:

1. takes the state directory's roll lock, so the scheduled rollout never applies while it does;
2. refuses when another head's pin is in force (``release`` ends it first);
3. builds the runtime image the way a composed runtime is built: the head merged with the registry's dev tip at deploy
   time (a temporary merge in the build context, never pushed; a conflict is a refusal naming the files), its own
   ``Dockerfile.runtime`` layered on the newest merge build's runtime image (the registry's newest stamped tag), with
   the head as ``OMNIMARKET_VCS_REF``;
4. pushes it to the lab registry under the branch tag ``<merge build tag>-mkt-<sha10>``, which the rollout decision
   never ranks, and reads the tag back from the registry;
5. pins the namespace to it for the hold, so the scheduled rollout rolls nothing until the pin lapses;
6. applies the overlay through the declared apply command with the branch tag for the runtime and the merge build's
   own tag for onex-api and the two migrate bundles (never an in-place verb);
7. runs the declared check (sign-in and a delegation answered), reads every Deployment that runs the runtime image
   ready on the branch tag, and reads the runtime's ``/ready`` inside its pod;
8. on any failure applies the merge build's tags the same way, removes the pin and says so.

``release`` takes the lock, applies the newest merge build's tags, checks, and removes the pin. Each run writes one
STATUS row through the declared status command and prints one ``ModelLabBranchDeployResult`` as JSON. Exit 0 is a
deploy or a release that held, 1 a deploy that was rolled back or failed, 2 a refusal.
"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    IMAGE_FLAGS,
    DeclaredApplier,
    DeclaredCheck,
    DeclaredStatusWriter,
    FileBranchPin,
    ImageTagReader,
    LabRolloutContext,
    ProtocolCommandRunner,
    RollLockBusyError,
    RuntimeDeploymentReader,
    WorkloadReader,
    repository_of,
    roll_lock,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_branch_deploy_settings,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumBranchDeployVerdict,
    EnumRolloutVerdict,
    ModelLabBranchDeployResult,
    ModelLabBranchPin,
    ModelLabBranchWorkload,
    ModelRolloutStatusRow,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    BRANCH_PIN_FILE,
    ROLL_LOCK_FILE,
    StoreSettingsReader,
    SubprocessCommandPort,
)

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2

_GIT_IDENTITY = (
    "-c",
    "user.name=lab-branch-deploy",
    "-c",
    "user.email=lab@example.invalid",
)


class DevMergeConflictError(RuntimeError):
    """The head does not merge with the dev tip; ``files`` are the paths in conflict."""

    def __init__(self, files: tuple[str, ...], dev_tip: str, merge_base: str) -> None:
        self.files = files
        self.dev_tip = dev_tip
        self.merge_base = merge_base
        super().__init__(
            f"the head conflicts with the dev tip {dev_tip[:12]} in: {', '.join(files) or 'unknown files'}"
        )


@dataclass(frozen=True)
class DevMerge:
    """What the build context holds: the head, the dev tip, their merge base and the dev commits the context lacks."""

    head: str
    dev_tip: str
    merge_base: str
    dev_commits_absent: int

    def facts(self) -> str:
        return (
            f"head={self.head[:12]} dev_tip={self.dev_tip[:12]} merge_base={self.merge_base[:12]} "
            f"dev_commits_absent={self.dev_commits_absent}"
        )


def branch_tag(base_tag: str, sha: str, infix: str) -> str:
    """The branch tag: the merge build it was layered on, the infix and the head's first ten hex characters."""
    return f"{base_tag}-{infix}-{sha[:10]}"


def newest_stamped(tags: tuple[str, ...]) -> str | None:
    """The newest merge build tag by its stamp, or ``None`` when the registry lists none."""
    stamped = [(stamp, tag) for tag in tags if (stamp := build_time(tag)) is not None]
    return max(stamped)[1] if stamped else None


class BranchDeploy:
    """One deploy or release over the rollout's declared ports."""

    def __init__(
        self,
        ctx: LabRolloutContext,
        runner: ProtocolCommandRunner,
        *,
        settings: Mapping[str, Any],
        registry_root: Path,
        state_dir: Path,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        scratch_root: Path | None = None,
        docker: Callable[[ModelDockerEngineRequest], ModelDockerEngineResult]
        | None = None,
        unit: str | None = None,
    ) -> None:
        self._unit = unit
        self._docker_call = docker or HandlerDockerEngine().handle
        self._ctx = ctx
        self._runner = runner
        self._settings = settings
        self._registry_root = registry_root
        self._state_dir = state_dir
        self._clock = clock
        self._scratch_root = scratch_root
        self._tags = ImageTagReader(ctx)
        self._workloads = WorkloadReader(ctx)
        self._applier = DeclaredApplier(ctx, self._tags, self._workloads)
        self._check = DeclaredCheck(ctx)
        self._status = DeclaredStatusWriter(ctx)
        self._deployments = RuntimeDeploymentReader(ctx)
        self._pin = FileBranchPin(state_dir / BRANCH_PIN_FILE)

    # -- the steps -------------------------------------------------------------------------------------------------

    def _docker(self, request: ModelDockerEngineRequest) -> None:
        result = self._docker_call(request)
        if result.code != 0:
            raise RuntimeError(
                f"docker {request.operation.value} failed with exit {result.code}: {result.detail}"
            )

    def _namespace(self) -> str:
        return self._ctx.value("namespace")

    def _merge_tags(self, base_tag: str) -> dict[str, str]:
        """The tag of each declared image the merge build ``base_tag`` gives the overlay."""
        return {
            logical: self._applier.resolve(logical, base_tag)
            for _, logical in IMAGE_FLAGS
        }

    def _push_reference(self, tag: str) -> str:
        host = urlparse(self._ctx.value("registry_url")).netloc
        repository = repository_of(self._ctx.value("image_runtime"))
        return f"{host}/{repository}:{tag}"

    def _require_commit(self, source: Path, sha: str) -> None:
        present = self._runner.run(
            ("git", "-C", str(source), "cat-file", "-e", f"{sha}^{{commit}}"), env={}
        )
        if present.returncode != 0:
            raise RuntimeError(
                f"the registry clone at {source} does not hold {sha}; refresh it before deploying the branch"
            )

    def _merge_dev(self, source: Path, sha: str, work: Path) -> tuple[Path, DevMerge]:
        """Merge the head with the registry's dev tip in a throwaway clone of the registry clone; nothing is pushed."""
        dev_ref = str(self._settings["dev_ref"])
        dev_tip = self._ctx.run(
            ("git", "-C", str(source), "rev-parse", "--verify", f"{dev_ref}^{{commit}}")
        ).strip()
        if not dev_tip:
            raise RuntimeError(f"the registry clone at {source} holds no {dev_ref}")
        clone = work / "merge"
        # --shared reads the registry clone's objects by alternates, so the head and the tip are present by sha.
        self._ctx.run(
            (
                "git",
                "clone",
                "--quiet",
                "--shared",
                "--no-checkout",
                str(source),
                str(clone),
            )
        )
        git = ("git", "-C", str(clone), *_GIT_IDENTITY)
        self._ctx.run((*git, "checkout", "--quiet", "--detach", sha))
        merge_base = self._ctx.run((*git, "merge-base", sha, dev_tip)).strip()
        merged = self._runner.run(
            (*git, "merge", "--quiet", "--no-edit", "--no-ff", dev_tip), env={}
        )
        if merged.returncode != 0:
            listed = self._runner.run(
                (*git, "diff", "--name-only", "--diff-filter=U"), env={}
            )
            files = tuple(line for line in listed.stdout.splitlines() if line.strip())
            raise DevMergeConflictError(files, dev_tip, merge_base)
        commit = self._ctx.run((*git, "rev-parse", "HEAD")).strip()
        absent = int(
            self._ctx.run((*git, "rev-list", "--count", dev_tip, f"^{commit}")).strip()
            or "0"
        )
        return clone, DevMerge(sha, dev_tip, merge_base, absent)

    def build_and_push(self, sha: str, base_tag: str, tag: str) -> DevMerge:
        """Build the head merged with the dev tip on the merge build's image and push it under the branch tag."""
        source = self._registry_root / "omnimarket"
        self._require_commit(source, sha)
        root = Path(
            tempfile.mkdtemp(prefix="lab-branch-build-", dir=self._scratch_root)
        )
        try:
            tree = root / "ctx"
            tree.mkdir()
            tarball = root / "head.tar"
            clone, merge = self._merge_dev(source, sha, root)
            self._ctx.run(
                (
                    "git",
                    "-C",
                    str(clone),
                    "archive",
                    "--format=tar",
                    f"--output={tarball}",
                    "HEAD",
                )
            )
            self._ctx.run(("tar", "-x", "-f", str(tarball), "-C", str(tree)))
            target = self._push_reference(tag)
            self._docker(
                ModelDockerEngineRequest(
                    operation=EnumDockerEngineOperation.BUILD_IMAGE,
                    reference=target,
                    dockerfile=str(tree / str(self._settings["dockerfile"])),
                    context=str(tree),
                    build_args=(
                        f"{self._settings['base_image_build_arg']}={self._push_reference(base_tag)}",
                        f"{self._settings['revision_build_arg']}={sha}",
                    ),
                    timeout_s=3600,
                )
            )
            self._docker(
                ModelDockerEngineRequest(
                    operation=EnumDockerEngineOperation.PUSH_IMAGE,
                    reference=target,
                    timeout_s=3600,
                )
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)
        listed = self._tags.read_repository_tags(
            repository_of(self._ctx.value("image_runtime"))
        )
        if tag not in listed:
            raise RuntimeError(f"the registry does not list {tag} after the push")
        return merge

    def _read_back(
        self, namespace: str, tag: str
    ) -> tuple[tuple[ModelLabBranchWorkload, ...], int, list[str]]:
        """Every runtime Deployment and the ``/ready`` answer; the problems that make the deploy fail."""
        workloads = self._deployments.read(namespace)
        problems: list[str] = []
        on_tag = [w for w in workloads if w.tag == tag]
        if not on_tag:
            problems.append(f"no Deployment runs {tag}")
        for workload in on_tag:
            if (
                workload.ready < workload.replicas
                or workload.updated < workload.replicas
            ):
                problems.append(
                    f"{workload.name} ready {workload.ready}/{workload.replicas}"
                )
        status = self._deployments.ready_status(
            namespace,
            str(self._settings["runtime_deployment"]),
            int(self._settings["ready_port"]),
            str(self._settings["ready_path"]),
        )
        if status != 200:
            problems.append(f"{self._settings['ready_path']} answered {status}")
        return workloads, status, problems

    def _unit_environment(self) -> dict[str, str]:
        """The environment the unit declares, so a hand run and the unit's tick write the same row."""
        if self._unit is None:
            return {}
        declared = self._ctx.run(
            ("systemctl", "--user", "show", "-p", "Environment", "--value", self._unit)
        )
        pairs = (token.partition("=") for token in shlex.split(declared))
        return {name: value for name, sep, value in pairs if sep and name}

    def _row(
        self,
        namespace: str,
        from_tag: str,
        to_tag: str,
        verdict: EnumRolloutVerdict,
        detail: str,
    ) -> dict[str, str]:
        """Write the STATUS row; the result says whether it landed and, when not, ``<type>: <first line>``."""
        try:
            self._status.write(
                ModelRolloutStatusRow(
                    namespace=namespace,
                    from_tag=from_tag,
                    to_tag=to_tag,
                    verdict=verdict,
                    at=self._clock(),
                    detail=detail,
                ),
                env=self._unit_environment(),
            )
        except Exception as exc:
            lines = str(exc).strip().splitlines()
            why = f"{type(exc).__name__}: {lines[0] if lines else ''}"
            sys.stderr.write(f"the STATUS row was not written: {why}\n")
            return {"status_row": "not-written", "status_row_error": why}
        return {"status_row": "written", "status_row_error": ""}

    # -- the two verbs -----------------------------------------------------------------------------------------------

    def deploy(self, sha: str, hold_hours: int) -> ModelLabBranchDeployResult:
        namespace = self._namespace()
        now = self._clock()
        held = self._pin.read()
        if held is not None and held.until > now and held.sha != sha:
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.REFUSED,
                namespace=namespace,
                to_tag=held.tag,
                sha=held.sha,
                until=held.until,
                detail=f"{held.tag} holds {namespace} until {held.until.isoformat()}; release it first",
            )
        base_tag = newest_stamped(self._tags.read_tags())
        if base_tag is None:
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.REFUSED,
                namespace=namespace,
                sha=sha,
                detail="the registry lists no merge build to layer the head on",
            )
        tag = branch_tag(base_tag, sha, str(self._settings["tag_infix"]))
        before = self._merge_tags(base_tag)
        try:
            merge = self.build_and_push(sha, base_tag, tag)
        except DevMergeConflictError as exc:
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.REFUSED,
                namespace=namespace,
                from_tag=base_tag,
                sha=sha,
                head=sha,
                dev_tip=exc.dev_tip,
                merge_base=exc.merge_base,
                detail=f"{exc}; head={sha[:12]} dev_tip={exc.dev_tip[:12]} merge_base={exc.merge_base[:12]}",
            )
        except Exception as exc:
            detail = f"the branch image was not built or pushed: {type(exc).__name__}: {str(exc)[:300]}"
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.FAILED,
                namespace=namespace,
                from_tag=base_tag,
                to_tag=tag,
                sha=sha,
                head=sha,
                detail=detail,
            )
        facts = {
            "head": sha,
            "dev_tip": merge.dev_tip,
            "merge_base": merge.merge_base,
            "dev_commits_absent": merge.dev_commits_absent,
        }
        until = now + timedelta(hours=hold_hours)
        self._pin.write(
            ModelLabBranchPin(
                namespace=namespace,
                tag=tag,
                sha=sha,
                base_tag=base_tag,
                pinned_at=now,
                until=until,
            )
        )
        problems: list[str] = []
        workloads: tuple[ModelLabBranchWorkload, ...] = ()
        status: int | None = None
        try:
            self._applier.apply_tags({**before, "image_runtime": tag})
            check = self._check.check(namespace)
            if not (check.signin_ok and check.answer_ok):
                problems.append(
                    f"check signin_ok={check.signin_ok} answer_ok={check.answer_ok} {check.detail}".strip()
                )
            workloads, status, read = self._read_back(namespace, tag)
            problems.extend(read)
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc)[:300]}")
        if not problems:
            outside = sorted({w.name for w in workloads if w.tag != tag})
            detail = f"branch {sha[:12]} on {tag} until {until.strftime('%Y-%m-%dT%H:%M:%SZ')}; {merge.facts()}"
            if outside:
                detail += f"; outside the overlay, still on their own tag: {','.join(outside)}"
            row = self._row(namespace, base_tag, tag, EnumRolloutVerdict.ROLLED, detail)
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.DEPLOYED,
                namespace=namespace,
                from_tag=base_tag,
                to_tag=tag,
                sha=sha,
                **facts,
                until=until,
                workloads=workloads,
                ready_status=status,
                detail=detail,
                **row,
            )
        detail = "; ".join(problems) + f"; {merge.facts()}"
        try:
            self._applier.apply_tags(before)
            self._pin.write(None)
            verdict = EnumBranchDeployVerdict.ROLLED_BACK
            detail += f"; rolled back to {base_tag}"
            row_verdict = EnumRolloutVerdict.ROLLED_BACK
        except Exception as exc:
            verdict = EnumBranchDeployVerdict.FAILED
            detail += f"; the rollback failed: {type(exc).__name__}"
            row_verdict = EnumRolloutVerdict.FAILED
        row = self._row(namespace, base_tag, tag, row_verdict, detail)
        return ModelLabBranchDeployResult(
            verdict=verdict,
            namespace=namespace,
            from_tag=base_tag,
            to_tag=tag,
            sha=sha,
            **facts,
            workloads=workloads,
            ready_status=status,
            detail=detail,
            **row,
        )

    def release(self) -> ModelLabBranchDeployResult:
        namespace = self._namespace()
        held = self._pin.read()
        base_tag = newest_stamped(self._tags.read_tags())
        if base_tag is None:
            return ModelLabBranchDeployResult(
                verdict=EnumBranchDeployVerdict.REFUSED,
                namespace=namespace,
                detail="the registry lists no merge build to release to",
            )
        from_tag = held.tag if held is not None else "unknown"
        problems: list[str] = []
        workloads: tuple[ModelLabBranchWorkload, ...] = ()
        status: int | None = None
        try:
            self._applier.apply_tags(self._merge_tags(base_tag))
            self._pin.write(None)
            check = self._check.check(namespace)
            if not (check.signin_ok and check.answer_ok):
                problems.append(
                    f"check signin_ok={check.signin_ok} answer_ok={check.answer_ok} {check.detail}".strip()
                )
            workloads, status, read = self._read_back(namespace, base_tag)
            problems.extend(read)
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {str(exc)[:300]}")
        verdict = (
            EnumBranchDeployVerdict.FAILED
            if problems
            else EnumBranchDeployVerdict.RELEASED
        )
        detail = (
            "; ".join(problems) or f"released {from_tag}; {namespace} on {base_tag}"
        )
        row = self._row(
            namespace,
            from_tag,
            base_tag,
            EnumRolloutVerdict.FAILED if problems else EnumRolloutVerdict.ROLLED,
            detail,
        )
        return ModelLabBranchDeployResult(
            verdict=verdict,
            namespace=namespace,
            from_tag=from_tag,
            to_tag=base_tag,
            workloads=workloads,
            ready_status=status,
            detail=detail,
            **row,
        )


def run(
    verb: str,
    *,
    environ: Mapping[str, str],
    registry_root: Path,
    state_dir: Path,
    sha: str | None,
    hold_hours: int | None,
    runner: ProtocolCommandRunner | None = None,
    scratch_root: Path | None = None,
    docker: Callable[[ModelDockerEngineRequest], ModelDockerEngineResult] | None = None,
    unit: str | None = None,
) -> tuple[int, ModelLabBranchDeployResult | str]:
    """One verb under the roll lock: the exit code and the result (or the refusal's reason)."""
    settings = load_lab_branch_deploy_settings()
    keys = load_lab_rollout_keys()
    values = {key: environ[key] for key in keys.values() if key in environ}
    port = runner or SubprocessCommandPort(
        int(settings["command_timeout_seconds"]),
        {k: v for k, v in environ.items() if k not in set(keys.values())},
    )
    ctx = LabRolloutContext(StoreSettingsReader(values), keys, port)
    deploy = BranchDeploy(
        ctx,
        port,
        settings=settings,
        registry_root=registry_root,
        state_dir=state_dir,
        scratch_root=scratch_root,
        docker=docker,
        unit=unit,
    )
    hours = hold_hours if hold_hours is not None else int(settings["hold_hours"])
    if not 1 <= hours <= int(settings["max_hold_hours"]):
        return EXIT_REFUSED, f"--hold-hours must be 1 to {settings['max_hold_hours']}"
    if verb == "deploy" and (sha is None or len(sha) != 40):
        return EXIT_REFUSED, "deploy needs --sha, the head's 40-character commit"
    try:
        with roll_lock(
            state_dir / ROLL_LOCK_FILE, float(settings["lock_wait_seconds"])
        ):
            result = (
                deploy.deploy(str(sha), hours) if verb == "deploy" else deploy.release()
            )
    except RollLockBusyError as exc:
        return EXIT_REFUSED, str(exc)
    if result.verdict in (
        EnumBranchDeployVerdict.DEPLOYED,
        EnumBranchDeployVerdict.RELEASED,
    ):
        return EXIT_OK, result
    if result.verdict is EnumBranchDeployVerdict.REFUSED:
        return EXIT_REFUSED, result
    return EXIT_FAILED, result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_branch_deploy",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("verb", choices=("deploy", "release"))
    parser.add_argument("--sha")
    parser.add_argument("--hold-hours", type=int)
    parser.add_argument("--registry-root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--scratch-root", type=Path)
    parser.add_argument(
        "--unit",
        help="the host unit whose declared Environment the status command takes, so a hand run writes the unit's row",
    )
    args = parser.parse_args(argv)
    code, result = run(
        args.verb,
        environ=host_store_environment(),
        registry_root=args.registry_root,
        state_dir=args.state_dir,
        sha=args.sha,
        hold_hours=args.hold_hours,
        scratch_root=args.scratch_root,
        unit=args.unit,
    )
    if isinstance(result, str):
        sys.stdout.write(json.dumps({"verdict": "refused", "detail": result}) + "\n")
    else:
        sys.stdout.write(result.model_dump_json() + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())


__all__: list[str] = [
    "BranchDeploy",
    "DevMerge",
    "DevMergeConflictError",
    "branch_tag",
    "main",
    "newest_stamped",
    "run",
]
