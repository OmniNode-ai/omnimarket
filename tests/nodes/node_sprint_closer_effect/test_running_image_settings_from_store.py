"""The closer takes what it reads the running image with from the settings store (OMN-26906, AC4).

Every name below is invented. The cases drive ``live_sources_from_env``, the closer's real construction, with the
settings store, the cluster command and the registry replaced at their seams.
"""

from __future__ import annotations

import json
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers import delegation_scenario_settings, lab_dev_build_reads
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
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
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


def _workloads(*rows: tuple[str, list[str]]) -> list[dict[str, Any]]:
    return [{"deployment": name, "containers": names} for name, names in rows]


class _Store:
    """The settings store at its seam: one document per setting, or no answer."""

    def __init__(self) -> None:
        self.documents: dict[str, Any] = {RECORD: _record()}
        self.address: str | None = ADDRESS
        self.broken = False

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.broken:
            raise ConnectionError("no answer")
        if overlay_id not in self.documents:
            return None
        return {"document": self.documents[overlay_id]}


class _Seam:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = _Store()
        self.commands: list[list[str]] = []
        self.registries: list[str] = []
        self.asked: list[tuple[str, str]] = []
        seam = self

        async def read(_reader: object, folder: str, name: str) -> SecretStr | None:
            seam.asked.append((folder, name))
            value = seam.store.address if name == ADDRESS_NAME else None
            return None if value is None else SecretStr(value)

        def image_labels(source: Any, repository: str, digest: str) -> dict[str, str]:
            seam.registries.append(source._base)
            return dict(LABELS)

        def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            seam.commands.append(list(argv))
            pod = {
                "metadata": {"ownerReferences": [{"name": "omninode-runtime-abc123"}]},
                "status": {
                    "conditions": [{"type": "Ready", "status": "True"}],
                    "containerStatuses": [
                        {
                            "name": "omninode-runtime",
                            "imageID": "invented.test/invented-image@sha256:"
                            + "0" * 64,
                        }
                    ],
                },
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps({"items": [pod]}))

        monkeypatch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_a, **_k: seam.store,
        )
        monkeypatch.setattr(
            delegation_scenario_settings.SecretStoreSettingsReader, "read", read
        )
        monkeypatch.setattr(
            lab_dev_build_reads.HttpImageTagSource, "image_labels", image_labels
        )
        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(
            sprint_closer_sources,
            "build_runtime_receipts",
            lambda _env: _NoLabReceipts(),
        )
        monkeypatch.setenv("OMNI_HOME", str(tmp_path))
        monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path / "state"))
        for name in RETIRED_NAMES:
            monkeypatch.delenv(name, raising=False)
        live = sprint_closer_sources.live_sources_from_env(
            tmp_path,
            closeout_node=object(),
            verifier_receipt=object(),
        )
        assert live.closeout is not None
        self.running = live.closeout.running


class _NoLabReceipts:
    def read(self) -> tuple[()]:
        return ()


@pytest.fixture
def seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Seam:
    return _Seam(tmp_path, monkeypatch)


def test_running_image_settings_from_store_are_what_the_cluster_read_uses(
    seam: _Seam, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in RETIRED_NAMES:
        monkeypatch.setenv(name, "http://environment.invented.test")
    assert seam.running.image_labels() == LABELS
    assert seam.commands == [
        ["invented-cluster-read", "get", "pods", "-n", "invented-space", "-o", "json"]
    ]
    assert seam.registries == [ADDRESS]
    assert {name for _folder, name in seam.asked} == {ADDRESS_NAME}


def test_running_image_settings_from_store_are_read_again_each_time(
    seam: _Seam,
) -> None:
    assert seam.running.image_labels() == LABELS
    seam.store.broken = True
    reading = seam.running.read()
    assert len(seam.commands) == 1
    assert RECORD in reading.reasons["omnibase_infra"]
    assert reading.receipts == ()


def _assert_not_read(seam: _Seam, *named: str) -> None:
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
    seam: _Seam, field: str
) -> None:
    document = _record()
    del document[field]
    seam.store.documents[RECORD] = document
    _assert_not_read(seam, RECORD, field)


def test_running_image_settings_from_store_missing_record_is_not_read(
    seam: _Seam,
) -> None:
    seam.store.documents.clear()
    _assert_not_read(seam, RECORD, "namespace")


def test_running_image_settings_from_store_silent_store_is_not_read(
    seam: _Seam,
) -> None:
    seam.store.broken = True
    _assert_not_read(seam, RECORD)


def test_running_image_settings_from_store_no_declared_store_is_not_read(
    seam: _Seam, monkeypatch: pytest.MonkeyPatch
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
    seam: _Seam, case: str
) -> None:
    field, document = MALFORMED[case]
    seam.store.documents[RECORD] = document
    _assert_not_read(seam, RECORD, field)


def test_running_image_settings_from_store_same_container_in_two_deployments(
    seam: _Seam,
) -> None:
    seam.store.documents[RECORD] = _record(
        expected_workloads=_workloads(
            ("invented-api", ["server"]), ("invented-worker", ["server"])
        )
    )
    assert seam.running.image_labels() == LABELS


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
    seam: _Seam, address: str | None
) -> None:
    seam.store.address = address
    _assert_not_read(seam, ADDRESS_NAME, "registry_url")


@pytest.mark.parametrize(
    "address",
    ["https://registry.invented.test", "http://registry-two:5000", ADDRESS + "/"],
)
def test_running_image_settings_from_store_good_address_is_read(
    seam: _Seam, address: str
) -> None:
    seam.store.address = address
    assert seam.running.image_labels() == LABELS
    assert seam.registries == [address.rstrip("/")]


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
    seam: _Seam,
) -> None:
    assert seam.running.image_labels() == LABELS
    assert seam.registries == [ADDRESS]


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
