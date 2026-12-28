"""A merge counts as running only when every expected workload serves an image that contains it (OMN-26906, AC5).

Every name below is invented. The closer cases drive the closer's real construction and its ``run_ticket`` over an
invented cluster and registry; the settings store, the list calls and the registry's HTTP answers are replaced. A
passing lab receipt that covers the merge is always bound, so a held ticket is held beside that receipt. The decision
cases give the typed observation to the decision handler; their expected lines were written before the function.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omnimarket.handlers import delegation_scenario_settings
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.nodes.node_sprint_closer_effect.models import ModelSprintCloserPlan
from tests.nodes.node_sprint_closer_effect import (
    closeout_seam,
    closer_seam,
)

pytestmark = pytest.mark.unit

ADDRESS = "http://registry.invented.test:5000"
REPOSITORY = "invented/runtime"
BASE_COMMIT = "a" * 40
# The first is the one the closer used to look at alone; the faults go into the last.
RUNTIME = "omninode-runtime"
API = "invented-api"
EFFECTS = "invented-effects"
WORKLOADS = {RUNTIME: (RUNTIME,), API: ("server",), EFFECTS: ("server", "proxy")}
MEDIA = "application/vnd.oci.image.manifest.v1+json"
INDEX = "application/vnd.oci.image.index.v1+json"


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class _Registry:
    """Images held as the bytes a registry answers, each under the digest of those bytes."""

    def __init__(self) -> None:
        self.answers: dict[str, bytes] = {}

    def _put(self, kind: str, document: dict[str, Any]) -> str:
        data = json.dumps(document).encode()
        self.answers[f"{kind}/{_sha(data)}"] = data
        return _sha(data)

    def image(self, labels: dict[str, str]) -> str:
        blob = self._put("blobs", {"config": {"Labels": labels}})
        return self._put(
            "manifests",
            {"schemaVersion": 2, "mediaType": MEDIA, "config": {"digest": blob}},
        )

    def index(self, *children: str) -> str:
        return self._put(
            "manifests",
            {
                "schemaVersion": 2,
                "mediaType": INDEX,
                "manifests": [{"digest": child} for child in children],
            },
        )

    def get(self, url: str, **_options: Any) -> httpx.Response:
        kind, ref = url.split("/")[-2:]
        return httpx.Response(
            200,
            content=self.answers[f"{kind}/{ref}"],
            request=httpx.Request("GET", url),
        )


def _labels(commit: str | None) -> dict[str, str]:
    labels = {
        "org.opencontainers.image.revision": BASE_COMMIT,
        "com.omninode.dev_build.runtime_base": f"invented-{BASE_COMMIT}",
    }
    if commit is not None:
        labels["com.omninode.omnimarket_vcs_ref"] = commit
    return labels


def _reference(digest: str) -> str:
    return f"registry.invented.test:5000/{REPOSITORY}@{digest}"


class _Cluster:
    """What the three list calls answer: healthy until a case changes it."""

    def __init__(self, image_id: str) -> None:
        self.deployments: dict[str, dict[str, Any]] = {}
        self.replicasets: list[dict[str, Any]] = []
        self.pods: list[dict[str, Any]] = []
        self.commands: list[list[str]] = []
        self.answers = True
        self.after_first: list[dict[str, Any]] | None = None
        self.deployments_after_first: list[dict[str, Any]] | None = None
        for name, containers in WORKLOADS.items():
            self.deployments[name] = {
                "metadata": {
                    "name": name,
                    "uid": f"d-{name}",
                    "generation": 3,
                    "annotations": {"deployment.kubernetes.io/revision": "2"},
                },
                "spec": {"replicas": 1},
                "status": {
                    "observedGeneration": 3,
                    "updatedReplicas": 1,
                    "readyReplicas": 1,
                },
            }
            self.replicaset(name, "new", "2")
            self.replicaset(name, "old", "1")
            self.pod(name, "new", "a", dict.fromkeys(containers, image_id))

    def replicaset(self, deployment: str, age: str, revision: str) -> None:
        self.replicasets.append(
            {
                "metadata": {
                    "name": f"{deployment}-{age}1",
                    "uid": f"r-{deployment}-{age}",
                    "annotations": {"deployment.kubernetes.io/revision": revision},
                    "ownerReferences": [
                        {
                            "kind": "Deployment",
                            "name": deployment,
                            "uid": f"d-{deployment}",
                        }
                    ],
                }
            }
        )

    def pod(
        self,
        deployment: str,
        age: str,
        suffix: str,
        images: dict[str, str],
        ready: bool = True,
    ) -> dict[str, Any]:
        pod = {
            "metadata": {
                "uid": f"p-{deployment}-{age}-{suffix}",
                "ownerReferences": [
                    {
                        "kind": "ReplicaSet",
                        "name": f"{deployment}-{age}1",
                        "uid": f"r-{deployment}-{age}",
                    }
                ],
            },
            "status": {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": str(ready)}],
                "containerStatuses": [
                    {"name": name, "imageID": image} for name, image in images.items()
                ],
            },
        }
        self.pods.append(pod)
        return pod

    def pod_of(self, deployment: str) -> dict[str, Any]:
        return next(
            p
            for p in self.pods
            if p["metadata"]["uid"].startswith(f"p-{deployment}-new")
        )

    def set_image(self, deployment: str, container: str, image_id: str) -> None:
        for status in self.pod_of(deployment)["status"]["containerStatuses"]:
            if status["name"] == container:
                status["imageID"] = image_id

    def listing(self, kind: str) -> list[dict[str, Any]]:
        if kind == "deployments":
            seen = sum(1 for argv in self.commands if argv[2] == "deployments")
            if seen > 1 and self.deployments_after_first is not None:
                return self.deployments_after_first
            return list(self.deployments.values())
        if kind == "replicasets":
            return self.replicasets
        reads = sum(1 for argv in self.commands if argv[2] == "pods")
        if reads > 1 and self.after_first is not None:
            return self.after_first
        return self.pods


class _Store:
    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if overlay_id == "node_image_labels_read_effect":
            return {"document": {"registry_call_timeout_seconds": 1}}
        if overlay_id != "sprint_closer_running_image":
            return None
        return {
            "document": {
                "namespace": "invented-space",
                "cluster_command": "invented-cluster-read",
                "expected_workloads": [
                    {"deployment": name, "containers": list(containers)}
                    for name, containers in WORKLOADS.items()
                ],
            }
        }


class _World:
    """The closer's own wiring over the invented cluster, registry and a real clone with the ticket's merge."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.closeout = closeout_seam.World(root, monkeypatch)
        clone = self.closeout.clone
        tree = closeout_seam._git(clone, "rev-parse", "HEAD^{tree}")
        self.old = closeout_seam._git(clone, "commit-tree", tree, "-m", "before")
        self.merge = self.closeout.sha
        self.registry = _Registry()
        self.good = self.registry.image(_labels(self.merge))
        self.cluster = _Cluster(_reference(self.good))
        store = _Store()
        real_run = subprocess.run
        cluster = self.cluster

        def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            if argv[0] != "invented-cluster-read":  # the closer's git reads are real
                return real_run(argv, **options)
            cluster.commands.append(list(argv))
            if not cluster.answers:
                raise subprocess.CalledProcessError(1, argv, stderr="refused")
            body = {"items": cluster.listing(argv[2])}
            return subprocess.CompletedProcess(argv, 0, json.dumps(body))

        async def secret(_reader: object, _folder: str, _name: str) -> SecretStr:
            return SecretStr(ADDRESS)

        monkeypatch.setattr(
            declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: store
        )
        monkeypatch.setattr(
            delegation_scenario_settings.SecretStoreSettingsReader, "read", secret
        )
        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(httpx, "get", self.registry.get)

    def image(self, commit: str | None) -> str:
        return _reference(self.registry.image(_labels(commit)))

    def decide(self) -> tuple[Any, closeout_seam.Linear]:
        linear = closeout_seam.Linear()
        sources = self.closeout.sources(linear, live_image=True)
        plan = ModelSprintCloserPlan(
            project_id="p",
            owner_assignees=(closer_seam.OWNER,),
            actor="test (none)",
            dry_run=False,
        )
        return sources.run_ticket(plan, closeout_seam.TICKET), linear


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(tmp_path, monkeypatch)


def _closes(world: _World) -> None:
    outcome, linear = world.decide()
    closeout_seam.assert_done(outcome, linear)


def _holds(world: _World, *named: str) -> None:
    outcome, linear = world.decide()
    closeout_seam.assert_held(outcome, linear, *named)


def test_running_build_covers_every_workload_healthy_set_closes(world: _World) -> None:
    _closes(world)
    listed = [argv[1:3] for argv in world.cluster.commands]
    assert listed == [
        ["get", kind] for kind in ("pods", "deployments", "replicasets") * 2
    ]


def _missing_workload(world: _World) -> None:
    del world.cluster.deployments[EFFECTS]


def _zero_copies(world: _World) -> None:
    deployment = world.cluster.deployments[EFFECTS]
    deployment["spec"]["replicas"] = 0
    deployment["status"] = {"observedGeneration": 3}
    world.cluster.pods.remove(world.cluster.pod_of(EFFECTS))


def _older_image(world: _World) -> None:
    world.cluster.set_image(EFFECTS, "server", world.image(world.old))
    world.cluster.set_image(EFFECTS, "proxy", world.image(world.old))


def _roll_old_pod_ready(world: _World) -> None:
    """A surge: the new pod is not ready yet and the old one still is."""
    world.cluster.pod_of(EFFECTS)["status"]["conditions"][0]["status"] = "False"
    world.cluster.deployments[EFFECTS]["status"]["readyReplicas"] = 0
    old = world.image(world.old)
    world.cluster.pod(EFFECTS, "old", "a", {"server": old, "proxy": old})


def _old_pod_outside_new_set(world: _World) -> None:
    """The counts read complete and a pod of the earlier ReplicaSet still runs."""
    good = _reference(world.good)
    world.cluster.pod(EFFECTS, "old", "a", {"server": good, "proxy": good})


def _pod_without_container(world: _World) -> None:
    statuses = world.cluster.pod_of(EFFECTS)["status"]["containerStatuses"]
    del statuses[1]


def _two_images(world: _World) -> None:
    deployment = world.cluster.deployments[EFFECTS]
    deployment["spec"]["replicas"] = 2
    deployment["status"].update(updatedReplicas=2, readyReplicas=2)
    other = _reference(
        world.registry.image({**_labels(world.merge), "invented": "rebuilt"})
    )
    world.cluster.pod(EFFECTS, "new", "b", {"server": other, "proxy": other})


def _index(world: _World, second: str) -> None:
    first = world.registry.image(_labels(world.merge))
    other = world.registry.image({**_labels(second), "invented": "other platform"})
    reference = _reference(world.registry.index(first, other))
    world.cluster.set_image(EFFECTS, "server", reference)
    world.cluster.set_image(EFFECTS, "proxy", reference)


def _index_two_commits(world: _World) -> None:
    _index(world, world.old)


def _tag_without_digest(world: _World) -> None:
    world.cluster.set_image(EFFECTS, "server", f"registry.invented.test/{REPOSITORY}:1")


def _label_missing(world: _World) -> None:
    world.cluster.set_image(EFFECTS, "server", world.image(None))
    world.cluster.set_image(EFFECTS, "proxy", world.image(None))


def _label_no_commit(world: _World) -> None:
    short = world.image(world.merge[:12])
    world.cluster.set_image(EFFECTS, "server", short)
    world.cluster.set_image(EFFECTS, "proxy", short)


def _digest_not_its_bytes(world: _World) -> None:
    claimed = _sha(b"invented")
    world.registry.answers[f"manifests/{claimed}"] = world.registry.answers[
        f"manifests/{world.good}"
    ]
    world.cluster.set_image(EFFECTS, "server", _reference(claimed))
    world.cluster.set_image(EFFECTS, "proxy", _reference(claimed))


def _changed_between_reads(world: _World) -> None:
    after = json.loads(json.dumps(world.cluster.pods))
    after[-1]["metadata"]["uid"] = f"p-{EFFECTS}-new-z"
    world.cluster.after_first = after


def _only_generation_changed_between_reads(world: _World) -> None:
    after = json.loads(json.dumps(list(world.cluster.deployments.values())))
    after[-1]["metadata"]["generation"] = 4
    world.cluster.deployments_after_first = after


def _only_image_changed_between_reads(world: _World) -> None:
    """The same pod under the same id serves another image on the second read."""
    after = json.loads(json.dumps(world.cluster.pods))
    after[-1]["status"]["containerStatuses"][0]["imageID"] = world.image(world.old)
    world.cluster.after_first = after


def _marked_for_deletion(world: _World) -> None:
    """Its pod still serves the merged image and the status has not moved yet."""
    metadata = world.cluster.deployments[EFFECTS]["metadata"]
    metadata["deletionTimestamp"] = "2026-01-01T00:00:00Z"


def _cluster_unread(world: _World) -> None:
    world.cluster.answers = False


def _generation_unobserved(world: _World) -> None:
    world.cluster.deployments[EFFECTS]["status"]["observedGeneration"] = 2


def _count_unread(world: _World) -> None:
    del world.cluster.deployments[EFFECTS]["status"]["updatedReplicas"]


def _pod_missing(world: _World) -> None:
    world.cluster.pods.remove(world.cluster.pod_of(EFFECTS))


# case -> (the fault, words the hold names)
FAULTS: dict[str, tuple[Any, tuple[str, ...]]] = {
    "missing_workload": (_missing_workload, (f"{EFFECTS}: not found",)),
    "zero_copies": (_zero_copies, (f"{EFFECTS}: no copy is wanted",)),
    "older_image": (_older_image, (f"{EFFECTS}: ", "lacks the merge")),
    "roll_old_pod_ready": (_roll_old_pod_ready, (f"{EFFECTS}: an old pod",)),
    "old_pod_outside_new_set": (
        _old_pod_outside_new_set,
        (f"{EFFECTS}: an old pod",),
    ),
    "pod_without_container": (
        _pod_without_container,
        (f"{EFFECTS}: a pod runs no container proxy",),
    ),
    "two_images": (_two_images, (f"{EFFECTS}: container server has more than one",)),
    "index_two_commits": (_index_two_commits, (f"{EFFECTS}: ", "two commits")),
    "tag_without_digest": (_tag_without_digest, (f"{EFFECTS}: ", "no image digest")),
    "label_missing": (_label_missing, (f"{EFFECTS}: ", "no full source commit")),
    "label_no_commit": (_label_no_commit, (f"{EFFECTS}: ", "no full source commit")),
    "digest_not_its_bytes": (_digest_not_its_bytes, (f"{EFFECTS}: ", "mismatch")),
    "changed_between_reads": (_changed_between_reads, ("changed between two reads",)),
    "cluster_unread": (_cluster_unread, ("the cluster was not read",)),
    "only_generation_changed": (
        _only_generation_changed_between_reads,
        ("changed between two reads",),
    ),
    "only_image_changed": (
        _only_image_changed_between_reads,
        ("changed between two reads",),
    ),
    "marked_for_deletion": (_marked_for_deletion, (f"{EFFECTS}: not found",)),
    "generation_unobserved": (
        _generation_unobserved,
        (f"{EFFECTS}: the observed generation",),
    ),
    "count_unread": (_count_unread, (f"{EFFECTS}: not every wanted copy",)),
    "pod_missing": (_pod_missing, (f"{EFFECTS}: the serving pods",)),
}


@pytest.mark.parametrize("case", sorted(FAULTS))
def test_running_build_covers_every_workload_holds_beside_a_passing_lab_receipt(
    world: _World, case: str
) -> None:
    fault, named = FAULTS[case]
    fault(world)
    _holds(world, *named)


def test_running_build_covers_every_workload_index_of_one_commit_closes(
    world: _World,
) -> None:
    _index(world, world.merge)
    _closes(world)


def test_running_build_covers_every_workload_two_new_copies_close(
    world: _World,
) -> None:
    deployment = world.cluster.deployments[EFFECTS]
    deployment["spec"]["replicas"] = 2
    deployment["status"].update(updatedReplicas=2, readyReplicas=2)
    good = _reference(world.good)
    world.cluster.pod(EFFECTS, "new", "b", {"server": good, "proxy": good})
    _closes(world)


def test_running_build_covers_every_workload_ended_and_foreign_pods_are_not_serving(
    world: _World,
) -> None:
    """A finished pod of the old ReplicaSet and a pod of another owner that only shares a name prefix."""
    old = world.image(world.old)
    ended = world.cluster.pod(EFFECTS, "old", "a", {"server": old, "proxy": old})
    ended["status"]["phase"] = "Failed"
    foreign = world.cluster.pod(RUNTIME, "new", "f", {RUNTIME: old})
    foreign["metadata"]["ownerReferences"][0]["uid"] = "r-of-another-deployment"
    _closes(world)


def test_running_build_covers_every_workload_cluster_answering_again_closes(
    world: _World,
) -> None:
    world.cluster.answers = False
    _holds(world, "the cluster was not read")
    world.cluster.answers = True
    _closes(world)


def _named_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if "not in the settings record" in r.getMessage()
    ]


def test_running_build_covers_every_workload_names_an_unrecorded_deployment(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """It serves an older image of the same repository; it is named and the verdict stands."""
    cluster = world.cluster
    for name, image in (
        ("invented-extra", world.image(world.old)),
        ("invented-unrelated", f"registry.invented.test/invented/other@{_sha(b'o')}"),
    ):
        cluster.deployments[name] = {"metadata": {"name": name, "uid": f"d-{name}"}}
        cluster.replicaset(name, "new", "1")
        cluster.pod(name, "new", "a", {"server": image})
    _closes(world)
    assert _named_lines(caplog) == [
        "deployment invented-extra serves an image of the runtime's repository "
        "and is not in the settings record"
    ]


def test_running_build_covers_every_workload_names_a_pod_without_an_owner(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    pod = world.cluster.pod(RUNTIME, "new", "bare", {RUNTIME: world.image(world.old)})
    pod["metadata"].update(name="invented-bare", ownerReferences=[])
    ended = world.cluster.pod(
        RUNTIME, "new", "ended", {RUNTIME: world.image(world.old)}
    )
    ended["metadata"].update(name="invented-ended", ownerReferences=[])
    ended["status"]["phase"] = "Succeeded"
    _closes(world)
    assert _named_lines(caplog) == [
        "pod invented-bare serves an image of the runtime's repository "
        "and is not in the settings record"
    ]


# The decision alone: typed observation and containment answers in, verdict out.

MERGED, BEHIND, UNKNOWN = "1" * 40, "2" * 40, "3" * 40


def _pod(current: bool = True, **images: str) -> dict[str, Any]:
    return {"pod_id": "p", "current": current, "images": images or {"server": "i1"}}


def _row(name: str, **changed: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "deployment": name,
        "containers": ["server"],
        "found": True,
        "generation_wanted": 4,
        "generation_observed": 4,
        "copies_wanted": 1,
        "copies_updated": 1,
        "copies_ready": 1,
        "pods": [_pod()],
    }
    row.update(changed)
    return row


def _decide(*rows: dict[str, Any], **changed: Any) -> tuple[bool, list[str]]:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_decision import (
        HandlerRunningBuildDecision,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
        ModelRunningBuildDecisionRequest,
    )

    request = {
        "observation": {
            "workloads": list(rows),
            "first_read": ["x"],
            "second_read": ["x"],
            **changed.pop("observation", {}),
        },
        "commits": {
            "i1": {"commit": MERGED},
            "i2": {"commit": MERGED},
            "behind": {"commit": BEHIND},
            "unknown": {"commit": UNKNOWN},
            "short": {"commit": "abc123"},
            "unread": {"reason": "no image digest"},
        },
        "contains": {MERGED: True, BEHIND: False, UNKNOWN: None},
    }
    request.update(changed)
    verdict = HandlerRunningBuildDecision().handle(
        ModelRunningBuildDecisionRequest.model_validate(request)
    )
    return verdict.running, list(verdict.reasons)


DECISIONS: dict[str, tuple[list[dict[str, Any]], dict[str, Any], list[str]]] = {
    "healthy": ([_row("a"), _row("b")], {}, []),
    "unread": (
        [],
        {"observation": {"unread": "the cluster was not read: x"}},
        ["not read: the cluster was not read: x"],
    ),
    "no_workload": ([], {}, ["no expected workload was read"]),
    "changed": (
        [_row("a")],
        {"observation": {"second_read": ["y"]}},
        ["the set of serving pods changed between two reads"],
    ),
    "not_found": (
        [_row("a", found=False, pods=[], copies_wanted=None)],
        {},
        ["a: not found"],
    ),
    "generation": (
        [_row("a", generation_observed=3)],
        {},
        ["a: the observed generation is not the wanted one"],
    ),
    "generation_unread": (
        [_row("a", generation_wanted=None, generation_observed=None)],
        {},
        ["a: the observed generation is not the wanted one"],
    ),
    "wanted_zero": (
        [_row("a", copies_wanted=0, copies_updated=None, copies_ready=None, pods=[])],
        {},
        ["a: no copy is wanted"],
    ),
    "wanted_unread": ([_row("a", copies_wanted=None)], {}, ["a: no copy is wanted"]),
    "updated": (
        [_row("a", copies_updated=0)],
        {},
        ["a: not every wanted copy is updated and ready"],
    ),
    "ready_unread": (
        [_row("a", copies_ready=None)],
        {},
        ["a: not every wanted copy is updated and ready"],
    ),
    "old_pod": (
        [_row("a", pods=[_pod(current=False)])],
        {},
        ["a: an old pod still serves"],
    ),
    "no_pod": (
        [_row("a", pods=[])],
        {},
        ["a: the serving pods are not the wanted number"],
    ),
    "extra_pod": (
        [_row("a", pods=[_pod(), _pod()])],
        {},
        ["a: the serving pods are not the wanted number"],
    ),
    "no_container": (
        [_row("a", containers=["server", "proxy"])],
        {},
        ["a: a pod runs no container proxy"],
    ),
    "two_images": (
        [
            _row(
                "a",
                copies_wanted=2,
                copies_updated=2,
                copies_ready=2,
                pods=[_pod(server="i1"), _pod(server="i2")],
            )
        ],
        {},
        ["a: container server has more than one image"],
    ),
    "image_unread": (
        [_row("a", pods=[_pod(server="unread")])],
        {},
        ["a: an image has no full source commit (no image digest)"],
    ),
    "image_unknown_to_commits": (
        [_row("a", pods=[_pod(server="other")])],
        {},
        ["a: an image has no full source commit (not read)"],
    ),
    "commit_short": (
        [_row("a", pods=[_pod(server="short")])],
        {},
        ["a: an image has no full source commit (abc123)"],
    ),
    "containment_unread": (
        [_row("a", pods=[_pod(server="unknown")])],
        {},
        [f"a: whether {UNKNOWN[:12]} contains the merge was not read"],
    ),
    "containment_absent": (
        [_row("a")],
        {"contains": {}},
        [f"a: whether {MERGED[:12]} contains the merge was not read"],
    ),
    "lacks": (
        [_row("a", pods=[_pod(server="behind")])],
        {},
        [f"a: {BEHIND[:12]} lacks the merge"],
    ),
    "two_rules_at_once": (
        [_row("a", generation_observed=3, pods=[_pod(current=False, server="behind")])],
        {},
        [
            "a: the observed generation is not the wanted one",
            "a: an old pod still serves",
            f"a: {BEHIND[:12]} lacks the merge",
        ],
    ),
    "fault_in_the_last_of_three": (
        [_row("a"), _row("b"), _row("c", pods=[_pod(server="behind")])],
        {},
        [f"c: {BEHIND[:12]} lacks the merge"],
    ),
    "order_of_the_record": (
        [_row("z", found=False), _row("a", found=False)],
        {"observation": {"second_read": []}},
        [
            "the set of serving pods changed between two reads",
            "z: not found",
            "a: not found",
        ],
    ),
}


@pytest.mark.parametrize("case", sorted(DECISIONS))
def test_running_build_covers_every_workload_decision(case: str) -> None:
    rows, changed, expected = DECISIONS[case]
    running, reasons = _decide(*rows, **json.loads(json.dumps(changed)))
    assert reasons == expected
    assert running is (not expected)


# A merge into a repository the image is built on: the receipts come from one image and would pass, so only the
# decision over every workload holds it.


def _built_on_holds(
    tmp_path: Path, repository: str, second_is_new: bool, decision: Any = None
) -> list[str]:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
        RunningBuildReader,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
        ModelRunningBuildObservation,
    )
    from tests.nodes.node_sprint_closer_effect import (
        test_sprint_closer_running_proof as proof_cases,
    )

    core, spi = tmp_path / "omnibase_core", tmp_path / "omnibase_spi"
    infra = tmp_path / "omnibase_infra"
    core_old, core_new = proof_cases._commit(core, "a"), proof_cases._commit(core, "b")
    proof_cases._commit(spi, "a")
    proof_cases._git(spi, "tag", "v1.0.0")
    spi_new = proof_cases._commit(spi, "b")
    proof_cases._git(spi, "tag", "v1.0.1")
    infra_old = proof_cases._commit(
        infra, "a", {"uv.lock": proof_cases._lock(core_old, "1.0.0")}
    )
    infra_new = proof_cases._commit(
        infra, "b", {"uv.lock": proof_cases._lock(core_new, "1.0.1")}
    )
    merges = {
        "omnibase_infra": (infra, infra_new),
        "omnibase_core": (core, core_new),
        "omnibase_spi": (spi, spi_new),
    }
    new_labels = proof_cases._labels(infra_new)
    second = new_labels if second_is_new else proof_cases._labels(infra_old)
    images = {"new@sha256:1": new_labels, "second@sha256:2": second}
    observation = ModelRunningBuildObservation.model_validate(
        {
            "workloads": [
                _row("a", pods=[_pod(server="new@sha256:1")]),
                _row("b", pods=[_pod(server="second@sha256:2")]),
            ],
            "images": [{"image": k, "labels": [v]} for k, v in images.items()],
            "first_read": ["x"],
            "second_read": ["x"],
        }
    )
    overlay = proof_cases._overlay()
    reading = RunningBuildReader(
        tmp_path, overlay, lab_pass=None, image_labels=lambda: new_labels
    ).read()
    return list(
        _ticket_holds(tmp_path, overlay, decision)(
            {repository: (str(merges[repository][0]), merges[repository][1])},
            reading.model_copy(update={"observation": observation}),
        )
    )


def _ticket_holds(home: Path, overlay: Any, decision: Any = None) -> Any:
    """The holds as the closer is given them: the decision is registered in a container and asked for there."""
    from omnimarket.nodes.node_image_labels_read_effect.handlers.handler_image_labels_read import (
        HandlerImageLabelsRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers import (
        handler_running_build_decision as handlers,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
        HandlerRunningBuildRead,
    )

    declared = {"timeout_seconds": 1, "registry_setting_folder": "/invented"}
    return handlers.running_workloads(
        HandlerRunningBuildRead,
        HandlerImageLabelsRead,
        decision or handlers.HandlerRunningBuildDecision,
        handlers.HandlerRunningBuildHolds,
        declared,
        "INVENTED_ADDRESS",
        home,
        overlay,
    )["running_holds"]


def test_running_build_covers_every_workload_asks_the_container_for_the_decision(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
        ModelRunningBuildVerdict,
    )

    class _Registered:
        def handle(self, _request: Any) -> ModelRunningBuildVerdict:
            return ModelRunningBuildVerdict(running=False, reasons=("invented",))

    holds = _built_on_holds(
        tmp_path, "omnibase_infra", second_is_new=True, decision=_Registered
    )
    assert [line.rsplit(": ", 1)[1] for line in holds] == ["invented"]


@pytest.mark.parametrize(
    "repository", ["omnibase_infra", "omnibase_core", "omnibase_spi"]
)
def test_running_build_covers_every_workload_built_on_merge_behind_in_one_workload_holds(
    tmp_path: Path, repository: str
) -> None:
    holds = _built_on_holds(tmp_path, repository, second_is_new=False)
    assert [line for line in holds if "b: " in line and "lacks the merge" in line], (
        holds
    )


@pytest.mark.parametrize(
    "repository", ["omnibase_infra", "omnibase_core", "omnibase_spi"]
)
def test_running_build_covers_every_workload_built_on_merge_in_every_workload_runs(
    tmp_path: Path, repository: str
) -> None:
    assert _built_on_holds(tmp_path, repository, second_is_new=True) == []


def _labels_answering(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    """The labels effect answers as it did, with ``change`` applied to what it passes on."""
    from omnimarket.nodes.node_image_labels_read_effect.handlers.handler_image_labels_read import (
        HandlerImageLabelsRead,
    )

    real = HandlerImageLabelsRead.handle

    def answer(handler: Any, request: Any) -> Any:
        return real(handler, request).model_copy(update=change)

    monkeypatch.setattr(HandlerImageLabelsRead, "handle", answer)


@pytest.mark.parametrize(
    "image",
    [
        f"{REPOSITORY}@{_sha(b'another digest')}",
        f"invented/other@{_sha(b'another repository')}",
    ],
    ids=["wrong_digest", "another_repository"],
)
def test_running_build_covers_every_workload_holds_on_labels_of_another_image(
    world: _World, monkeypatch: pytest.MonkeyPatch, image: str
) -> None:
    _labels_answering(monkeypatch, {"image": image})
    _holds(world, "names another image")


@pytest.mark.parametrize(
    ("answer", "named"),
    [
        (httpx.RemoteProtocolError("peer closed connection"), "cannot read"),
        (503, "cannot read"),
        (b'{"schemaVersion": 2', "mismatch"),
    ],
    ids=["cut", "refused", "short_body"],
)
def test_running_build_covers_every_workload_holds_on_an_unreadable_registry_answer(
    world: _World, monkeypatch: pytest.MonkeyPatch, answer: Any, named: str
) -> None:
    def get(url: str, **_options: Any) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        status, body = (answer, b"") if isinstance(answer, int) else (200, answer)
        return httpx.Response(status, content=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    _holds(world, named)


@pytest.mark.parametrize("container", ["none", "empty"])
def test_running_build_covers_every_workload_is_unread_without_the_labels_effect(
    world: _World, container: str
) -> None:
    from omnibase_core.container import ModelONEXContainer

    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
        HandlerRunningBuildRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
        ModelRunningBuildReadRequest,
    )

    handler = HandlerRunningBuildRead(
        None if container == "none" else ModelONEXContainer()
    )
    observed = handler.handle(
        ModelRunningBuildReadRequest(
            timeout_seconds=1,
            registry_setting_name="INVENTED_ADDRESS",
            registry_setting_folder="/invented",
        )
    )
    assert "ProtocolImageLabels" in (observed.unread or "")
    assert (observed.labels, observed.workloads, observed.images) == (None, (), ())
    assert world.cluster.commands == []


def test_running_build_covers_every_workload_reads_with_the_handed_in_labels_effect(
    world: _World,
) -> None:
    from omnibase_core.container import ModelONEXContainer
    from omnibase_core.utils.util_run_coro_sync import run_coro_sync

    from omnimarket.nodes.node_image_labels_read_effect.handlers.handler_image_labels_read import (
        HandlerImageLabelsRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
        HandlerRunningBuildRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
        ModelRunningBuildReadRequest,
    )
    from omnimarket.protocols.protocol_image_labels import (
        ProtocolImageLabels,
    )

    container = ModelONEXContainer()
    key: Any = ProtocolImageLabels
    run_coro_sync(
        container.service_registry.register_instance(
            interface=key, instance=HandlerImageLabelsRead()
        )
    )
    observed = HandlerRunningBuildRead(container).handle(
        ModelRunningBuildReadRequest(
            timeout_seconds=1,
            registry_setting_name="INVENTED_ADDRESS",
            registry_setting_folder="/invented",
        )
    )
    assert not observed.unread
    assert observed.labels == _labels(world.merge)


def test_running_build_covers_every_workload_index_attestation_entry_is_left_out(
    world: _World,
) -> None:
    attestation = {
        "digest": _sha(b"never stored"),
        "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
    }
    index = world.registry._put(
        "manifests",
        {
            "schemaVersion": 2,
            "mediaType": INDEX,
            "manifests": [{"digest": world.good}, attestation],
        },
    )
    for container in ("server", "proxy"):
        world.cluster.set_image(EFFECTS, container, _reference(index))
    _closes(world)
