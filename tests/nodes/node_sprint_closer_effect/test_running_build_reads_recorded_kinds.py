"""A StatefulSet, a Job and a second container nobody recorded hold the running-build answer (OMN-28772).

Every name below is invented. The reading is the closer's own reader over invented list answers and the closer's own
decision handler; the settings record is validated by its real model.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from typing import Any, cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.models.image_labels.model_image_labels import ModelImageRead
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    handler_running_build_read as reader,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_decision import (
    HandlerRunningBuildDecision,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelImageCommit,
    ModelRunningBuildDecisionRequest,
    ModelRunningBuildReadRequest,
    ModelRunningBuildVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer_running_image import (
    ModelSprintCloserRunningImage,
)

pytestmark = pytest.mark.unit

_COMMIT = "c" * 40
_IMAGE = "registry.invented.test/invented/runtime@sha256:" + "1" * 64
_FOREIGN = "registry.invented.test/invented/other@sha256:" + "2" * 64

_RECORD: list[dict[str, Any]] = [
    {"deployment": "invented-api", "containers": ["server"]},
    {"deployment": "invented-db", "kind": "StatefulSet", "containers": ["server"]},
    {"deployment": "invented-worker", "kind": "Job", "containers": ["server"]},
]


def _owner(kind: str, name: str) -> list[dict[str, str]]:
    return [{"kind": kind, "name": name, "uid": f"{kind}-{name}"}]


def _pod(kind: str, name: str, images: dict[str, str]) -> dict[str, Any]:
    owned = f"{name}-rs" if kind == "ReplicaSet" else name
    return {
        "metadata": {
            "name": f"{name}-pod",
            "uid": f"p-{kind}-{name}",
            "labels": {"controller-revision-hash": f"{name}-2"},
            "ownerReferences": _owner(kind, owned),
        },
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {"name": c, "imageID": image} for c, image in images.items()
            ],
        },
    }


def _meta(kind: str, name: str) -> dict[str, Any]:
    return {"name": name, "uid": f"{kind}-{name}", "generation": 1}


def _cluster() -> dict[str, dict[str, Any]]:
    """A healthy Deployment, StatefulSet and Job, each with one serving pod."""
    revision = {"deployment.kubernetes.io/revision": "1"}
    documents: dict[str, list[dict[str, Any]]] = {
        "pods": [
            _pod("ReplicaSet", "invented-api", {"server": _IMAGE}),
            _pod("StatefulSet", "invented-db", {"server": _IMAGE}),
            _pod("Job", "invented-worker", {"server": _IMAGE}),
        ],
        "deployments": [
            {
                "metadata": {
                    **_meta("Deployment", "invented-api"),
                    "annotations": revision,
                },
                "spec": {"replicas": 1},
                "status": {
                    "observedGeneration": 1,
                    "updatedReplicas": 1,
                    "readyReplicas": 1,
                },
            }
        ],
        "replicasets": [
            {
                "metadata": {
                    **_meta("ReplicaSet", "invented-api-rs"),
                    "annotations": revision,
                    "ownerReferences": _owner("Deployment", "invented-api"),
                }
            }
        ],
        "statefulsets": [
            {
                "metadata": _meta("StatefulSet", "invented-db"),
                "spec": {"replicas": 1},
                "status": {
                    "observedGeneration": 1,
                    "updatedReplicas": 1,
                    "readyReplicas": 1,
                    "updateRevision": "invented-db-2",
                },
            }
        ],
        "jobs": [
            {
                "metadata": _meta("Job", "invented-worker"),
                "spec": {"parallelism": 1},
                "status": {"active": 1, "ready": 1},
            }
        ],
    }
    return {kind: {"items": items} for kind, items in documents.items()}


def _verdict(
    monkeypatch: pytest.MonkeyPatch,
    documents: dict[str, dict[str, Any]],
    record: list[dict[str, Any]] = _RECORD,
) -> ModelRunningBuildVerdict:
    settings = ModelSprintCloserRunningImage.model_validate(
        {
            "namespace": "invented-space",
            "cluster_command": "invented-cluster-read",
            "expected_workloads": record,
        }
    )

    def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, json.dumps(documents[argv[2]]), "")

    monkeypatch.setattr(reader, "read_running_image_settings", lambda: settings)
    monkeypatch.setattr(reader, "read_registry_address", lambda *_: "invented")
    monkeypatch.setattr(reader.subprocess, "run", run)
    labels = SimpleNamespace(handle=lambda request: ModelImageRead(image=request.image))
    container = SimpleNamespace(get_service=lambda _key: labels)
    observation = reader.HandlerRunningBuildRead(
        cast(ModelONEXContainer, container)
    ).handle(
        ModelRunningBuildReadRequest(
            timeout_seconds=1,
            registry_setting_name="INVENTED",
            registry_setting_folder="/invented",
        )
    )
    return HandlerRunningBuildDecision().handle(
        ModelRunningBuildDecisionRequest(
            observation=observation,
            # The reading names an image by repository and digest, without the registry host.
            commits={_IMAGE.partition("/")[2]: ModelImageCommit(commit=_COMMIT)},
            contains={_COMMIT: True},
        )
    )


@pytest.mark.parametrize(
    ("kind", "name"),
    [("StatefulSet", "invented-extra"), ("Job", "invented-once")],
)
def test_unrecorded_workload_holds_statefulset_and_job(
    monkeypatch: pytest.MonkeyPatch, kind: str, name: str
) -> None:
    documents = _cluster()
    documents["pods"]["items"].append(_pod(kind, name, {"server": _IMAGE}))
    verdict = _verdict(monkeypatch, documents)
    assert not verdict.running
    assert verdict.reasons == (
        f"{kind.lower()} {name}: container server serves an image of the runtime's "
        "repository and is not in the settings record",
    )


@pytest.mark.parametrize(
    ("pod", "workload"),
    [
        (0, "deployment invented-api"),
        (1, "statefulset invented-db"),
        (2, "job invented-worker"),
    ],
)
def test_unrecorded_workload_holds_second_container(
    monkeypatch: pytest.MonkeyPatch, pod: int, workload: str
) -> None:
    documents = _cluster()
    documents["pods"]["items"][pod]["status"]["containerStatuses"].append(
        {"name": "invented-side", "imageID": _IMAGE}
    )
    verdict = _verdict(monkeypatch, documents)
    assert verdict.reasons == (
        f"{workload}: container invented-side serves an image of the runtime's "
        "repository and is not in the settings record",
    )


def test_unrecorded_workload_holds_when_a_name_is_recorded_as_another_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = _cluster()
    documents["pods"]["items"].append(
        _pod("StatefulSet", "invented-api", {"server": _IMAGE})
    )
    verdict = _verdict(monkeypatch, documents)
    assert verdict.reasons == (
        "statefulset invented-api: container server serves an image of the runtime's "
        "repository and is not in the settings record",
    )


def test_recorded_workloads_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    documents = _cluster()
    documents["pods"]["items"][0]["status"]["containerStatuses"].append(
        {"name": "invented-foreign-side", "imageID": _FOREIGN}
    )
    documents["pods"]["items"].append(
        _pod("StatefulSet", "invented-foreign", {"server": _FOREIGN})
    )
    ended = _pod("Job", "invented-ended", {"server": _IMAGE})
    ended["status"]["phase"] = "Succeeded"
    documents["pods"]["items"].append(ended)
    assert _verdict(monkeypatch, documents) == ModelRunningBuildVerdict(running=True)


@pytest.mark.parametrize(
    "kind", ["pods", "deployments", "replicasets", "statefulsets", "jobs"]
)
@pytest.mark.parametrize("cut", [{"continue": "more"}, {"remainingItemCount": 1}])
def test_recorded_workloads_pass_never_from_a_cut_list(
    monkeypatch: pytest.MonkeyPatch, kind: str, cut: dict[str, Any]
) -> None:
    documents = _cluster()
    documents[kind]["metadata"] = cut
    verdict = _verdict(monkeypatch, documents)
    assert not verdict.running
    assert f"the list of {kind} is cut or malformed" in verdict.reasons[0]


def test_recorded_workloads_pass_only_at_the_statefulset_update_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = _cluster()
    documents["pods"]["items"][1]["metadata"]["labels"] = {
        "controller-revision-hash": "invented-db-1"
    }
    verdict = _verdict(monkeypatch, documents)
    assert verdict.reasons == ("statefulset invented-db: an old pod still serves",)
