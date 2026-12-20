# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab branch deploy and the branch pin the scheduled rollout honours (OMN-27589)."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    command_for,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileBranchPin,
    LabRolloutContext,
    ModelCommandResult,
    RollLockBusyError,
    roll_lock,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_branch_deploy_settings,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumBranchDeployVerdict,
    ModelLabBranchPin,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_branch_deploy import (
    EXIT_OK,
    EXIT_REFUSED,
    BranchDeploy,
    branch_tag,
    run,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    BRANCH_PIN_FILE,
    ROLL_LOCK_FILE,
    StoreSettingsReader,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
NEWEST = "20261218T202539Z-1439b3c6"
OLDER = "20261218T140722Z-9f7f4a59"
SHA = "feb5de2da678e0efb8fe122de4b76fc0d62c7a10"
DEV_TIP = "2d33f05417000000000000000000000000000000"
OTHER_SHA = "b4d0dd3490e2b428f496fdd4d368abbe38b0ba20"
REGISTRY = "http://push.example.invalid"
RUNTIME = "registry.example.invalid/team/omninode-runtime"
IMAGES = {
    "image_runtime": RUNTIME,
    "image_api": "registry.example.invalid/team/onex-api",
    "image_infra_migrate": "registry.example.invalid/team/infra-migrate",
    "image_cloud_migrate": "registry.example.invalid/team/cloud-migrate",
}
_KUBECONFIG = base64.b64encode(b"kubeconfig-placeholder").decode()


def _store() -> dict[str, str]:
    keys = load_lab_rollout_keys()
    values = {
        "registry_url": REGISTRY,
        "registry_repository": "team/omninode-runtime",
        "read_kubeconfig": _KUBECONFIG,
        "deploy_kubeconfig": _KUBECONFIG,
        "apply_command": "apply-lab-lane",
        "check_command": "lab-check",
        "status_command": "lab-status",
        "namespace": "lab-dev",
        **IMAGES,
    }
    return {keys[name]: value for name, value in values.items()}


@dataclass
class FakeLab:
    """The registry, the namespace and the tools, answered by argv[0]."""

    tags: dict[str, list[str]] = field(
        default_factory=lambda: {
            "team/omninode-runtime": [OLDER, NEWEST],
            "team/onex-api": [OLDER, NEWEST],
            "team/infra-migrate": [OLDER, NEWEST],
            "team/cloud-migrate": [OLDER, NEWEST],
        }
    )
    running: dict[str, str] = field(
        default_factory=lambda: dict.fromkeys(IMAGES.values(), NEWEST)
    )
    check_json: str = '{"signin_ok": true, "answer_ok": true}'
    ready: str = "200"
    build_rc: int = 0
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def docker(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        """The docker engine node's answer; the call is recorded as the argv it would run."""
        argv = command_for(request)
        self.calls.append(argv)
        if request.operation is EnumDockerEngineOperation.BUILD_IMAGE:
            return ModelDockerEngineResult(
                operation=request.operation, code=self.build_rc
            )
        assert request.reference is not None
        path, _, tag = request.reference.rpartition(":")
        self.tags[path.split("/", 1)[1]].append(tag)
        return ModelDockerEngineResult(operation=request.operation, code=0)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        self.calls.append(argv)
        exe = argv[0]
        if exe == "git":
            answers = {"rev-parse": DEV_TIP, "merge-base": SHA, "rev-list": "0"}
            verb = next((a for a in argv if a in answers), "")
            return ModelCommandResult(returncode=0, stdout=answers.get(verb, "") + "\n")
        if exe == "curl":
            repository = argv[-1].split("/v2/", 1)[1].removesuffix("/tags/list")
            return ModelCommandResult(
                returncode=0, stdout=json.dumps({"tags": self.tags.get(repository, [])})
            )
        if exe == "kubectl" and "exec" in argv:
            return ModelCommandResult(returncode=0, stdout=self.ready + "\n")
        if exe == "kubectl" and "get" in argv:
            items: list[dict[str, Any]] = [
                {
                    "kind": "Deployment",
                    "metadata": {"name": "omninode-runtime"},
                    "spec": {
                        "replicas": 1,
                        "template": {
                            "spec": {
                                "containers": [
                                    {"image": f"{RUNTIME}:{self.running[RUNTIME]}"}
                                ]
                            }
                        },
                    },
                    "status": {"readyReplicas": 1, "updatedReplicas": 1},
                },
                {
                    "kind": "Deployment",
                    "metadata": {"name": "onex-api"},
                    "spec": {
                        "replicas": 1,
                        "template": {
                            "spec": {
                                "containers": [
                                    {
                                        "image": f"{IMAGES['image_api']}:{self.running[IMAGES['image_api']]}"
                                    }
                                ]
                            }
                        },
                    },
                    "status": {"readyReplicas": 1, "updatedReplicas": 1},
                },
            ]
            return ModelCommandResult(returncode=0, stdout=json.dumps({"items": items}))
        if exe == "apply-lab-lane":
            for value in argv[1:]:
                if value.startswith("registry.example.invalid/"):
                    image, _, tag = value.rpartition(":")
                    self.running[image] = tag
            return ModelCommandResult(returncode=0)
        if exe == "lab-check":
            return ModelCommandResult(returncode=0, stdout=self.check_json)
        return ModelCommandResult(returncode=0)

    def applies(self) -> list[dict[str, str]]:
        found = []
        for argv in self.calls:
            if argv[0] == "apply-lab-lane":
                flags = dict(zip(argv[1::2], argv[2::2], strict=False))
                found.append(
                    {flag: ref.rpartition(":")[2] for flag, ref in flags.items()}
                )
        return found


def _deploy(lab: FakeLab, state: Path) -> BranchDeploy:
    keys = load_lab_rollout_keys()
    ctx = LabRolloutContext(StoreSettingsReader(_store()), keys, lab)
    return BranchDeploy(
        ctx,
        lab,
        settings=load_lab_branch_deploy_settings(),
        registry_root=Path("/registry"),
        state_dir=state,
        clock=lambda: T0,
        docker=lab.docker,
    )


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="fixture",
        tick_interval_ms=1000,
    )


def test_branch_tag_is_never_ranked_by_the_rollout_decision() -> None:
    tag = branch_tag(NEWEST, SHA, "mkt")
    assert tag == f"{NEWEST}-mkt-feb5de2da6"
    assert build_time(tag) is None


def test_deploy_builds_on_the_newest_merge_build_pushes_pins_and_applies(
    tmp_path: Path,
) -> None:
    lab = FakeLab()
    result = _deploy(lab, tmp_path).deploy(SHA, 4)
    tag = branch_tag(NEWEST, SHA, "mkt")
    assert result.verdict is EnumBranchDeployVerdict.DEPLOYED, result.detail
    assert (result.from_tag, result.to_tag, result.ready_status) == (NEWEST, tag, 200)
    build = next(c for c in lab.calls if c[:2] == ("docker", "build"))
    assert (
        f"INFRA_RUNTIME_IMAGE=push.example.invalid/team/omninode-runtime:{NEWEST}"
        in build
    )
    assert f"OMNIMARKET_VCS_REF={SHA}" in build
    assert (
        "docker",
        "push",
        f"push.example.invalid/team/omninode-runtime:{tag}",
    ) in lab.calls
    assert lab.applies() == [
        {
            "--runtime-image": tag,
            "--api-image": NEWEST,
            "--infra-migrate-image": NEWEST,
            "--cloud-migrate-image": NEWEST,
        }
    ]
    assert not any(a in c for c in lab.calls for a in ("set", "patch"))
    pin = FileBranchPin(tmp_path / BRANCH_PIN_FILE).read()
    assert pin is not None
    assert (pin.tag, pin.sha, pin.base_tag, pin.until) == (
        tag,
        SHA,
        NEWEST,
        T0 + timedelta(hours=4),
    )


def test_a_failed_check_applies_the_merge_build_again_and_removes_the_pin(
    tmp_path: Path,
) -> None:
    lab = FakeLab(check_json='{"signin_ok": true, "answer_ok": false}')
    result = _deploy(lab, tmp_path).deploy(SHA, 4)
    assert result.verdict is EnumBranchDeployVerdict.ROLLED_BACK
    assert f"rolled back to {NEWEST}" in result.detail
    assert [a["--runtime-image"] for a in lab.applies()] == [
        branch_tag(NEWEST, SHA, "mkt"),
        NEWEST,
    ]
    assert FileBranchPin(tmp_path / BRANCH_PIN_FILE).read() is None


def test_a_runtime_not_ready_rolls_back(tmp_path: Path) -> None:
    lab = FakeLab(ready="503")
    result = _deploy(lab, tmp_path).deploy(SHA, 4)
    assert result.verdict is EnumBranchDeployVerdict.ROLLED_BACK
    assert "/ready answered 503" in result.detail


def test_a_failed_build_applies_nothing(tmp_path: Path) -> None:
    lab = FakeLab(build_rc=1)
    result = _deploy(lab, tmp_path).deploy(SHA, 4)
    assert result.verdict is EnumBranchDeployVerdict.FAILED
    assert lab.applies() == []
    assert FileBranchPin(tmp_path / BRANCH_PIN_FILE).read() is None


def test_another_heads_pin_in_force_refuses(tmp_path: Path) -> None:
    FileBranchPin(tmp_path / BRANCH_PIN_FILE).write(
        ModelLabBranchPin(
            namespace="lab-dev",
            tag=branch_tag(NEWEST, OTHER_SHA, "mkt"),
            sha=OTHER_SHA,
            base_tag=NEWEST,
            pinned_at=T0,
            until=T0 + timedelta(hours=1),
        )
    )
    lab = FakeLab()
    result = _deploy(lab, tmp_path).deploy(SHA, 4)
    assert result.verdict is EnumBranchDeployVerdict.REFUSED
    assert lab.applies() == []


def test_release_applies_the_newest_merge_build_and_removes_the_pin(
    tmp_path: Path,
) -> None:
    lab = FakeLab()
    deploy = _deploy(lab, tmp_path)
    deploy.deploy(SHA, 4)
    result = deploy.release()
    assert result.verdict is EnumBranchDeployVerdict.RELEASED, result.detail
    assert lab.applies()[-1]["--runtime-image"] == NEWEST
    assert FileBranchPin(tmp_path / BRANCH_PIN_FILE).read() is None


def test_run_refuses_a_hold_beyond_the_bound(tmp_path: Path) -> None:
    code, result = run(
        "deploy",
        environ=_store(),
        registry_root=Path("/registry"),
        state_dir=tmp_path,
        sha=SHA,
        hold_hours=48,
        runner=FakeLab(),
    )
    assert code == EXIT_REFUSED
    assert isinstance(result, str)


def test_run_holds_the_roll_lock(tmp_path: Path) -> None:
    lab = FakeLab()
    code, result = run(
        "deploy",
        environ=_store(),
        registry_root=Path("/registry"),
        state_dir=tmp_path,
        sha=SHA,
        hold_hours=2,
        runner=lab,
        docker=lab.docker,
    )
    assert code == EXIT_OK, result
    lock = tmp_path / ROLL_LOCK_FILE
    with roll_lock(lock, 0), pytest.raises(RollLockBusyError), roll_lock(lock, 0):
        pass


def _scheduled(lab: FakeLab, state: Path) -> Any:
    return create_handler(
        reader=StoreSettingsReader(_store()),
        runner=lab,
        pin=FileBranchPin(state / BRANCH_PIN_FILE),
    )


def test_the_scheduled_roll_leaves_a_pinned_namespace(tmp_path: Path) -> None:
    tag = branch_tag(NEWEST, SHA, "mkt")
    FileBranchPin(tmp_path / BRANCH_PIN_FILE).write(
        ModelLabBranchPin(
            namespace="lab-dev",
            tag=tag,
            sha=SHA,
            base_tag=NEWEST,
            pinned_at=T0,
            until=T0 + timedelta(hours=4),
        )
    )
    lab = FakeLab()
    lab.running[RUNTIME] = tag
    event = _scheduled(lab, tmp_path).handle(tick(T0 + timedelta(hours=1)))
    assert event is not None
    assert event.outcome == "completed"
    assert f"branch pin {tag}" in event.detail
    assert lab.applies() == []


def test_a_lapsed_pin_is_removed_and_the_scheduled_roll_returns_to_the_merge_build(
    tmp_path: Path,
) -> None:
    tag = branch_tag(NEWEST, SHA, "mkt")
    FileBranchPin(tmp_path / BRANCH_PIN_FILE).write(
        ModelLabBranchPin(
            namespace="lab-dev",
            tag=tag,
            sha=SHA,
            base_tag=NEWEST,
            pinned_at=T0,
            until=T0 + timedelta(hours=4),
        )
    )
    lab = FakeLab()
    lab.running[RUNTIME] = tag
    lab.tags["team/omninode-runtime"].append(tag)
    event = _scheduled(lab, tmp_path).handle(tick(T0 + timedelta(hours=5)))
    assert event is not None
    assert FileBranchPin(tmp_path / BRANCH_PIN_FILE).read() is None
    assert lab.applies()[0]["--runtime-image"] == NEWEST


def test_docker_engine_node_builds_the_argv_of_a_build_and_a_push() -> None:
    build = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation.BUILD_IMAGE,
        reference="r.example.invalid/t/x:tag",
        dockerfile="/ctx/Dockerfile.runtime",
        context="/ctx",
        build_args=("A=1", "B=2"),
    )
    assert command_for(build) == (
        "docker",
        "build",
        "--file",
        "/ctx/Dockerfile.runtime",
        "--build-arg",
        "A=1",
        "--build-arg",
        "B=2",
        "--tag",
        "r.example.invalid/t/x:tag",
        "/ctx",
    )
    push = ModelDockerEngineRequest(
        operation=EnumDockerEngineOperation.PUSH_IMAGE,
        reference="r.example.invalid/t/x:tag",
    )
    assert command_for(push) == ("docker", "push", "r.example.invalid/t/x:tag")
    with pytest.raises(ValueError, match="push_image needs reference"):
        command_for(
            ModelDockerEngineRequest(operation=EnumDockerEngineOperation.PUSH_IMAGE)
        )


# -- the branch carries every dev merge up to the pin time (OMN-27589, AC6) -----------------------------------------


def _git(repo: Path, *args: str) -> str:
    import subprocess

    done = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent"},
    )
    return done.stdout.strip()


def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", f"add {name}")
    return _git(repo, "rev-parse", "HEAD")


class GitLab(FakeLab):
    """The fake lab with a real git and tar, so the build context is a real tree; the docker build records its files."""

    def __init__(self) -> None:
        super().__init__()
        self.built: dict[str, str] = {}

    def docker(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        if request.operation is EnumDockerEngineOperation.BUILD_IMAGE:
            assert request.context is not None
            root = Path(request.context)
            self.built = {
                str(p.relative_to(root)): p.read_text()
                for p in root.rglob("*")
                if p.is_file() and ".git" not in p.parts
            }
        return super().docker(request)

    def run(
        self, argv: tuple[str, ...], *, env: Mapping[str, str], stdin: str | None = None
    ) -> ModelCommandResult:
        if argv[0] in ("git", "tar"):
            import subprocess

            self.calls.append(argv)
            done = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent"},
            )
            return ModelCommandResult(
                returncode=done.returncode, stdout=done.stdout, stderr=done.stderr
            )
        return super().run(argv, env=env, stdin=stdin)


def _fixture(tmp_path: Path, *, conflict: bool = False) -> tuple[Path, str, str, str]:
    """A registry root whose clone has a head two commits behind a dev tip that adds a file."""
    registry = tmp_path / "registry"
    repo = registry / "omnimarket"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "dev")
    base = _commit(repo, "shared.py", "base\n")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _commit(repo, "feature.py", "head\n")
    _git(repo, "checkout", "-q", "dev")
    if conflict:
        tip = _commit(repo, "feature.py", "dev wrote the same file\n")
    else:
        tip = _commit(repo, "run_steps_from_terminal.py", "dev merge\n")
    _git(repo, "update-ref", "refs/remotes/origin/dev", tip)
    return registry, head, tip, base


def _git_deploy(
    lab: GitLab, state: Path, registry: Path, scratch: Path
) -> BranchDeploy:
    keys = load_lab_rollout_keys()
    ctx = LabRolloutContext(StoreSettingsReader(_store()), keys, lab)
    return BranchDeploy(
        ctx,
        lab,
        settings=load_lab_branch_deploy_settings(),
        registry_root=registry,
        state_dir=state,
        clock=lambda: T0,
        docker=lab.docker,
        scratch_root=scratch,
    )


def test_branch_deploy_dev_tip_context_holds_the_dev_commit_the_head_lacks(
    tmp_path: Path,
) -> None:
    registry, head, tip, base = _fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lab = GitLab()
    result = _git_deploy(lab, tmp_path / "state", registry, scratch).deploy(head, 4)
    assert result.verdict is EnumBranchDeployVerdict.DEPLOYED, result.detail
    assert "run_steps_from_terminal.py" in lab.built
    assert "feature.py" in lab.built
    assert (result.head, result.dev_tip, result.merge_base) == (head, tip, base)
    assert result.dev_commits_absent == 0
    for fact in (head[:12], tip[:12], base[:12], "dev_commits_absent=0"):
        assert fact in result.detail


def test_branch_deploy_dev_tip_conflict_is_refused_naming_the_file(
    tmp_path: Path,
) -> None:
    registry, head, tip, _ = _fixture(tmp_path, conflict=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lab = GitLab()
    result = _git_deploy(lab, tmp_path / "state", registry, scratch).deploy(head, 4)
    assert result.verdict is EnumBranchDeployVerdict.REFUSED
    assert "feature.py" in result.detail
    assert result.dev_tip == tip
    assert lab.applies() == []
    assert FileBranchPin(tmp_path / "state" / BRANCH_PIN_FILE).read() is None
