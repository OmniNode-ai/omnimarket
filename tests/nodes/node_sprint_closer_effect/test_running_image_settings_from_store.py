"""The closer takes what it reads the running image with from the settings store (OMN-26906, AC4).

Every name below is invented. The cases drive ``live_sources_from_env``, the closer's real construction, with the
settings store, the cluster command and the registry replaced at their seams.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers import delegation_scenario_settings
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    ModelRecordedRunSettings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_running_build_read import (
    HandlerRunningBuildRead,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelTicketSelection,
)
from tests.nodes.node_sprint_closer_effect import closeout_seam, closer_seam
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

RECORD = "sprint_closer_running_image"
ADDRESS_NAME = "LAB_ROLLOUT_REGISTRY_URL"
RETIRED_NAMES = (
    "ONEX_SPRINT_CLOSER_KUBECTL",
    "ONEX_SPRINT_CLOSER_REGISTRY_URL",
    "ONEX_SPRINT_CLOSER_RUNTIME_NAMESPACE",
)
ADDRESS = "http://registry.invented.test:5000"
BASE_COMMIT = "a" * 40
LABELS = {
    "org.opencontainers.image.revision": BASE_COMMIT,
    "org.opencontainers.image.version": f"invented-{BASE_COMMIT}",
}


def _record(**changed: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "namespace": "invented-space",
        "cluster_command": "invented-cluster-read",
        "expected_workloads": [
            {"deployment": "invented-api.example", "containers": ["server", "proxy"]},
            {"deployment": "invented-worker", "containers": ["server"]},
        ],
    }
    document.update(changed)
    return document


# The list calls of one read: the three kinds, then the three again after the labels.
CLUSTER_READS = [
    ["invented-cluster-read", "get", kind, "-n", "invented-space", "-o", "json"]
    for kind in ("pods", "deployments", "replicasets") * 2
]


def _workloads(*rows: tuple[str, list[str]]) -> list[dict[str, Any]]:
    return [{"deployment": name, "containers": names} for name, names in rows]


class _Store:
    """The settings store at its seam: one document per setting, or no answer."""

    def __init__(self) -> None:
        self.documents: dict[str, Any] = {
            RECORD: _record(),
            "node_image_labels_read_effect": {"registry_call_timeout_seconds": 1},
        }
        self.address: str | None = ADDRESS
        self.broken = False

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.broken:
            raise ConnectionError("no answer")
        if overlay_id not in self.documents:
            return None
        return {"document": self.documents[overlay_id]}


def _listed(record: dict[str, Any], kind: str, image_id: str) -> list[dict[str, Any]]:
    """A healthy, finished roll of every workload the stored record expects."""
    items: list[dict[str, Any]] = []
    for row in record["expected_workloads"]:
        name = row["deployment"]
        meta = {
            "name": name,
            "uid": f"d-{name}",
            "generation": 1,
            "annotations": {"deployment.kubernetes.io/revision": "1"},
        }
        if kind == "deployments":
            status = {
                "observedGeneration": 1,
                "updatedReplicas": 1,
                "readyReplicas": 1,
            }
            items.append({"metadata": meta, "spec": {"replicas": 1}, "status": status})
            continue
        owner = "Deployment" if kind == "replicasets" else "ReplicaSet"
        uid = f"d-{name}" if kind == "replicasets" else f"r-{name}"
        meta = {
            **meta,
            "uid": f"{'r' if kind == 'replicasets' else 'p'}-{name}",
            "ownerReferences": [{"kind": owner, "uid": uid}],
        }
        statuses = [{"name": c, "imageID": image_id} for c in row["containers"]]
        items.append(
            {
                "metadata": meta,
                "status": {"phase": "Running", "containerStatuses": statuses},
            }
        )
    return items


class _Seam:
    """The settings store, the cluster command and the registry, replaced under the closer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = _Store()
        self.commands: list[list[str]] = []
        self.registries: list[str] = []
        self.asked: list[tuple[str, str]] = []
        self.cluster_answers = True
        self.registry_answers = True
        # The source commit the running images name; None until a case states it.
        self.commit: str | None = None
        self.blobs: dict[str, bytes] = {}
        seam = self
        real_run = subprocess.run

        async def read(_reader: object, folder: str, name: str) -> SecretStr | None:
            seam.asked.append((folder, name))
            value = seam.store.address if name == ADDRESS_NAME else None
            return None if value is None else SecretStr(value)

        def put(kind: str, document: dict[str, Any]) -> str:
            data = json.dumps(document).encode()
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            seam.blobs[f"{kind}/{digest}"] = data
            return digest

        def image_id() -> str:
            labels = dict(LABELS)
            if seam.commit is not None:
                labels["com.omninode.omnimarket_vcs_ref"] = seam.commit
            blob = put("blobs", {"config": {"Labels": labels}})
            manifest = put("manifests", {"config": {"digest": blob}})
            return f"invented.test/invented-image@{manifest}"

        def get(url: str, **_options: Any) -> httpx.Response:
            base, _, path = url.partition("/v2/")
            seam.registries.append(base)
            if not seam.registry_answers:
                raise httpx.ConnectError("no answer")
            kind, ref = path.split("/")[-2:]
            return httpx.Response(
                200,
                content=seam.blobs[f"{kind}/{ref}"],
                request=httpx.Request("GET", url),
            )

        def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
            if argv[1:2] != ["get"]:  # the closer's git reads are real
                return real_run(argv, **options)
            seam.commands.append(list(argv))
            if not seam.cluster_answers:
                raise subprocess.TimeoutExpired(argv, 1)
            items = _listed(seam.store.documents[RECORD], argv[2], image_id())
            return subprocess.CompletedProcess(argv, 0, json.dumps({"items": items}))

        monkeypatch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_a, **_k: seam.store,
        )
        monkeypatch.setattr(
            delegation_scenario_settings.SecretStoreSettingsReader, "read", read
        )
        monkeypatch.setattr(httpx, "get", get)
        monkeypatch.setattr(subprocess, "run", run)
        for name in RETIRED_NAMES:
            monkeypatch.delenv(name, raising=False)


class _Reader(_Seam):
    """The running-build reader of ``live_sources_from_env``, with no lab-pass receipt."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        monkeypatch.setattr(
            sprint_closer_sources,
            "build_runtime_receipts",
            lambda _env: _NoLabReceipts(),
        )
        monkeypatch.setenv("OMNI_HOME", str(tmp_path))
        monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path / "state"))
        live = sprint_closer_sources.live_sources_from_env(
            tmp_path,
            closeout_node=object(),
            verifier_receipt=object(),
            running=runtime_sprint_closer.RUNNING_WORKLOADS,
        )
        assert live.closeout is not None
        self.running = live.closeout.running


class _NoLabReceipts:
    def read(self) -> tuple[()]:
        return ()


@pytest.fixture
def seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Reader:
    return _Reader(tmp_path, monkeypatch)


def test_running_image_settings_from_store_are_what_the_cluster_read_uses(
    seam: _Reader, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in RETIRED_NAMES:
        monkeypatch.setenv(name, "http://environment.invented.test")
    assert seam.running.image_labels().labels == LABELS
    assert seam.commands == CLUSTER_READS
    assert set(seam.registries) == {ADDRESS}
    assert {name for _folder, name in seam.asked} == {ADDRESS_NAME}


def test_running_image_settings_from_store_are_read_again_each_time(
    seam: _Reader,
) -> None:
    assert seam.running.image_labels().labels == LABELS
    seam.store.broken = True
    reading = seam.running.read()
    assert seam.commands == CLUSTER_READS
    assert RECORD in reading.reasons["omnibase_infra"]
    assert reading.receipts == ()


def _assert_not_read(seam: _Reader, *named: str) -> None:
    reading = seam.running.read()
    assert reading.receipts == ()
    assert seam.commands == []
    assert seam.registries == []
    for repository in ("omnimarket", "omnibase_infra"):
        reason = reading.reasons[repository]
        assert "not read" in reason, reason
        for word in named:
            assert word in reason, reason


@pytest.mark.parametrize(
    "field", ["namespace", "cluster_command", "expected_workloads"]
)
def test_running_image_settings_from_store_missing_field_is_not_read(
    seam: _Reader, field: str
) -> None:
    document = _record()
    del document[field]
    seam.store.documents[RECORD] = document
    _assert_not_read(seam, RECORD, field)


def test_running_image_settings_from_store_missing_record_is_not_read(
    seam: _Reader,
) -> None:
    seam.store.documents.clear()
    _assert_not_read(seam, RECORD, "namespace")


def test_running_image_settings_from_store_silent_store_is_not_read(
    seam: _Reader,
) -> None:
    seam.store.broken = True
    _assert_not_read(seam, RECORD)


def test_running_image_settings_from_store_no_declared_store_is_not_read(
    seam: _Reader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: None
    )
    _assert_not_read(seam, RECORD)


MALFORMED = {
    "namespace_with_dot": ("namespace", _record(namespace="invented.space")),
    "namespace_upper": ("namespace", _record(namespace="Invented")),
    "namespace_empty": ("namespace", _record(namespace="")),
    "namespace_number": ("namespace", _record(namespace=7)),
    "command_path": ("cluster_command", _record(cluster_command="/usr/bin/read")),
    "command_flag": ("cluster_command", _record(cluster_command="-read")),
    "command_with_flag": ("cluster_command", _record(cluster_command="read --all")),
    "command_login": ("cluster_command", _record(cluster_command="someone@read")),
    "command_newline": ("cluster_command", _record(cluster_command="read\n")),
    "workloads_empty": ("expected_workloads", _record(expected_workloads=[])),
    "deployment_doubled": (
        "expected_workloads",
        _record(
            expected_workloads=_workloads(
                ("invented-api", ["server"]), ("invented-api", ["proxy"])
            )
        ),
    ),
    "deployment_not_dns": (
        "expected_workloads",
        _record(expected_workloads=_workloads(("Invented_Api", ["server"]))),
    ),
    "containers_empty": (
        "containers",
        _record(expected_workloads=_workloads(("invented-api", []))),
    ),
    "container_doubled": (
        "containers",
        _record(expected_workloads=_workloads(("invented-api", ["server", "server"]))),
    ),
    "container_not_label": (
        "containers",
        _record(expected_workloads=_workloads(("invented-api", ["a.b"]))),
    ),
    "unknown_field": ("replicas", _record(replicas=2)),
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_running_image_settings_from_store_malformed_record_is_not_read(
    seam: _Reader, case: str
) -> None:
    field, document = MALFORMED[case]
    seam.store.documents[RECORD] = document
    _assert_not_read(seam, RECORD, field)


def test_running_image_settings_from_store_same_container_in_two_deployments(
    seam: _Reader,
) -> None:
    seam.store.documents[RECORD] = _record(
        expected_workloads=_workloads(
            ("invented-api", ["server"]), ("invented-worker", ["server"])
        )
    )
    assert seam.running.image_labels().labels == LABELS


@pytest.mark.parametrize(
    "address",
    [
        None,
        "",
        "registry.invented.test:5000",
        "ftp://registry.invented.test",
        "http://someone@registry.invented.test",
        "http://someone:word@registry.invented.test",
        "http://registry.invented.test/v2",
        "http://registry.invented.test?a=1",
        "http://registry.invented.test?",
        "http://registry.invented.test#x",
        "http://registry.invented.test:0",
        "http://registry.invented.test:70000",
        "http://registry.invented.test:",
        "http://",
        "http://registry.invented.test\n",
    ],
)
def test_running_image_settings_from_store_bad_address_is_not_read(
    seam: _Reader, address: str | None
) -> None:
    seam.store.address = address
    _assert_not_read(seam, ADDRESS_NAME, "registry_url")


@pytest.mark.parametrize(
    "address",
    ["https://registry.invented.test", "http://registry-two:5000", ADDRESS + "/"],
)
def test_running_image_settings_from_store_good_address_is_read(
    seam: _Reader, address: str
) -> None:
    seam.store.address = address
    assert seam.running.image_labels().labels == LABELS
    assert set(seam.registries) == {address.rstrip("/")}


def test_running_image_settings_from_store_contract_holds_no_value() -> None:
    node = resources.files("omnimarket.nodes.node_sprint_closer_effect")
    text = node.joinpath("contract.yaml").read_text(encoding="utf-8")
    contract = yaml.safe_load(text)
    source = node.joinpath("handlers", "sprint_closer_sources.py").read_text(
        encoding="utf-8"
    )
    for name in RETIRED_NAMES:
        assert name not in contract["env_dependencies"]
        assert name not in source
    for field in ("namespace", "cluster_command", "expected_workloads", "kubectl"):
        assert field not in contract["sprint_closer"]["running_image"]


async def test_running_image_settings_from_store_are_read_inside_an_event_loop(
    seam: _Reader,
) -> None:
    assert seam.running.image_labels().labels == LABELS
    assert set(seam.registries) == {ADDRESS}


def _set(overlay_id: str, key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": key, "value": value, "actor": ACTOR}
    )


async def test_running_image_settings_from_store_set_by_the_settings_command() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer_running_image import (
        ModelSprintCloserRunningImage,
    )

    handler, _bus, loop = build({})
    await handler.handle(
        _set("sprint_closer_recorded_run", "document", {"recorded_run_max_age_s": 77})
    )
    await handler.handle(_set(RECORD, "document", _record()))
    stored = load_store_setting(RECORD, ModelSprintCloserRunningImage, {}, store=loop)
    assert stored.namespace == "invented-space"
    assert [w.deployment for w in stored.expected_workloads] == [
        "invented-api.example",
        "invented-worker",
    ]
    limits = load_store_setting(
        "sprint_closer_recorded_run", ModelRecordedRunSettings, {}, store=loop
    )
    assert limits.recorded_run_max_age_s == 77


@pytest.mark.parametrize("case", sorted(MALFORMED))
async def test_running_image_settings_from_store_setting_command_refuses(
    case: str,
) -> None:
    handler, bus, _loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set(RECORD, "document", MALFORMED[case][1]))
    assert bus.published == []


# Through run_ticket, with a passing lab-pass receipt that covers the merge.

PATHS = ("run_ticket", "scheduled_activity", "run_once")

UNREAD_RECORD = {
    "no_record": lambda seam: seam.store.documents.clear(),
    "store_silent": lambda seam: setattr(seam.store, "broken", True),
    "no_document": lambda seam: seam.store.documents.update({RECORD: None}),
    "no_declared_store": lambda seam: setattr(seam, "store", None),
    **{
        f"missing_{field}": lambda seam, field=field: seam.store.documents[RECORD].pop(
            field
        )
        for field in ("namespace", "cluster_command", "expected_workloads")
    },
    **{
        f"malformed_{case}": lambda seam, document=document: (
            seam.store.documents.update({RECORD: document})
        )
        for case, (_field, document) in MALFORMED.items()
    },
}
UNREAD_ADDRESS = {
    "address_missing": None,
    "address_empty": "",
    "address_no_scheme": "registry.invented.test:5000",
    "address_with_path": "http://registry.invented.test/v2",
}
SITUATIONS = sorted((*UNREAD_RECORD, *UNREAD_ADDRESS))


def _plan() -> ModelSprintCloserPlan:
    return ModelSprintCloserPlan(
        owner_assignees=(closer_seam.OWNER,),
        actor="test (none)",
        dry_run=False,
    )


def _decide(
    path: str,
    world: closeout_seam.World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lab_sha: str | None = None,
) -> tuple[ModelTicketOutcome, closeout_seam.Linear]:
    """One ticket decided by the closer's own wiring, entered the way ``path`` names."""
    linear = closeout_seam.Linear()
    sources = world.sources(linear, live_image=True)
    assert sources.closeout is not None
    reader = sources.closeout.running.image_labels
    assert isinstance(reader.func.__self__, HandlerRunningBuildRead)
    if lab_sha is not None:
        sources.closeout.running.lab_pass = closeout_seam.LabPass(lab_sha)
    ticket = closeout_seam.TICKET
    if path == "run_ticket":
        return sources.run_ticket(_plan(), ticket), linear
    if path == "scheduled_activity":
        activities = SprintCloserActivities(sources, object())
        raw = activities.run_ticket(_plan().model_dump_json(), ticket)
        return ModelTicketOutcome.model_validate_json(raw), linear
    sources.list_tickets = lambda _plan: ModelTicketSelection(ticket_ids=(ticket,))
    sources.publish_readings_owed = lambda _owed: None
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _home: sources)
    monkeypatch.setenv(
        str(runtime_sprint_closer.load_config()["owner_assignees_env"]),
        closer_seam.OWNER,
    )
    capsys.readouterr()
    runtime_sprint_closer.main(
        ["run-once", "--live", "--ticket", ticket, "--omni-home", str(world.home)]
    )
    line = capsys.readouterr().out.strip().splitlines()[0]
    return ModelTicketOutcome.model_validate_json(line), linear


@pytest.fixture
def closer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[closeout_seam.World, _Seam]:
    world = closeout_seam.World(tmp_path, monkeypatch)
    seam = _Seam(monkeypatch)
    seam.commit = world.sha
    return world, seam


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("situation", SITUATIONS)
def test_running_image_settings_from_store_unread_holds_beside_a_lab_receipt(
    closer: tuple[closeout_seam.World, _Seam],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    situation: str,
    path: str,
) -> None:
    world, seam = closer
    if situation in UNREAD_ADDRESS:
        seam.store.address = UNREAD_ADDRESS[situation]
        named = ADDRESS_NAME
    else:
        UNREAD_RECORD[situation](seam)
        named = RECORD
    outcome, linear = _decide(path, world, monkeypatch, capsys)
    closeout_seam.assert_held(outcome, linear, named, "not read")
    assert seam.commands == []


# Settings read, but the workloads or their images were not: the passing lab receipt does not close the ticket.
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("silent", ["cluster_answers", "registry_answers"])
def test_running_image_settings_from_store_unanswered_image_read_holds(
    closer: tuple[closeout_seam.World, _Seam],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    silent: str,
    path: str,
) -> None:
    world, seam = closer
    setattr(seam, silent, False)
    outcome, linear = _decide(path, world, monkeypatch, capsys)
    closeout_seam.assert_held(outcome, linear, "omnimarket: merge", "not")
    assert seam.commands != []


# The closer always binds an image reader; with none bound no setting is read and the lab pass counts as before.
def test_running_image_settings_from_store_no_bound_image_reader_is_as_before(
    closer: tuple[closeout_seam.World, _Seam],
) -> None:
    world, seam = closer
    seam.store.documents.clear()
    linear = closeout_seam.Linear()
    sources = world.sources(linear, live_image=True)
    assert sources.closeout is not None
    sources.closeout.running.image_labels = None
    outcome = sources.run_ticket(_plan(), closeout_seam.TICKET)
    closeout_seam.assert_done(outcome, linear)


# Each retired environment name, holding a plausible value while the stored settings lack it.
RETIRED_VALUES = {
    "ONEX_SPRINT_CLOSER_RUNTIME_NAMESPACE": ("namespace", "invented-space"),
    "ONEX_SPRINT_CLOSER_KUBECTL": ("cluster_command", "invented-cluster-read"),
    "ONEX_SPRINT_CLOSER_REGISTRY_URL": ("address", ADDRESS),
}


@pytest.mark.parametrize("name", sorted(RETIRED_VALUES))
def test_running_image_settings_from_store_never_from_the_environment(
    closer: tuple[closeout_seam.World, _Seam],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    world, seam = closer
    lacking, value = RETIRED_VALUES[name]
    if lacking == "address":
        seam.store.address = None
        named = ADDRESS_NAME
    else:
        del seam.store.documents[RECORD][lacking]
        named = lacking
    monkeypatch.setenv(name, value)
    outcome, linear = _decide("run_ticket", world, monkeypatch, capsys)
    closeout_seam.assert_held(outcome, linear, named, "not read")
    assert seam.commands == []
    assert seam.registries == []


@pytest.mark.parametrize("path", PATHS)
def test_running_image_settings_from_store_read_and_covering_receipt_closes(
    closer: tuple[closeout_seam.World, _Seam],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
) -> None:
    world, seam = closer
    outcome, linear = _decide(path, world, monkeypatch, capsys)
    closeout_seam.assert_done(outcome, linear)
    assert seam.commands != []


@pytest.mark.parametrize("path", PATHS)
def test_running_image_settings_from_store_read_and_lacking_receipt_holds(
    closer: tuple[closeout_seam.World, _Seam],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
) -> None:
    world, seam = closer
    tree = closeout_seam._git(world.clone, "rev-parse", "HEAD^{tree}")
    unrelated = closeout_seam._git(world.clone, "commit-tree", tree, "-m", "unrelated")
    seam.commit = unrelated
    outcome, linear = _decide(path, world, monkeypatch, capsys, lab_sha=unrelated)
    closeout_seam.assert_held(outcome, linear, "lacks the merge")


# Repositories the running image does not speak for: unread settings change nothing.
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("repository", "running_receipt"),
    [("omnimarket", "excused"), ("invented_repo", "lab_pass")],
)
def test_running_image_settings_from_store_other_proof_is_decided_as_before(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repository: str,
    running_receipt: str,
    path: str,
) -> None:
    world = closeout_seam.World(tmp_path, monkeypatch, repository, running_receipt)
    seam = _Seam(monkeypatch)
    seam.store.documents.clear()
    seam.store.address = None
    outcome, linear = _decide(path, world, monkeypatch, capsys)
    closeout_seam.assert_done(outcome, linear)
