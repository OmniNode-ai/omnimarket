# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list-only folder read takes its settings by the node's own road, and both handlers ask one reading for them.

Every host row, process table and folder here is fixture data under a temporary folder.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_folder_read import (
    HandlerHostFolderRead,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadRequest,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    make_ports,
    overlay_file,
    scratch_class,
)

pytestmark = pytest.mark.unit

_NODE = "node_host_retention_effect"
_PIN = "ONEX_HOST_RETENTION_OVERLAY"
_ROOTS = "ONEX_SKILL_OVERLAY_ROOTS"


@pytest.fixture(autouse=True)
def only_this_tests_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("ONEX_SETTINGS_STORE") or name in (_PIN, _ROOTS):
            monkeypatch.delenv(name)
    for name in ("HOME", "ONEX_STATE_DIR", "OMNI_HOME", "OMNIBASE_PATH"):
        folder = tmp_path / "env" / name
        folder.mkdir(parents=True)
        monkeypatch.setenv(name, str(folder))


def _scratch(tmp_path: Path, name: str = "a") -> Path:
    root = tmp_path.resolve() / name / "scratch"
    (root / "old").mkdir(parents=True)
    return root


def _settings(tmp_path: Path, folder: str, **fields: Any) -> str:
    at = tmp_path / folder
    at.mkdir(parents=True, exist_ok=True)
    return overlay_file(at, **fields)


def _read(overlay: str = "", parents: tuple[str, ...] = (), **args: Any) -> Any:
    args.setdefault("ports", make_ports())
    handler = HandlerHostFolderRead(references=ProcessReferences, **args)
    return handler.handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=overlay,
            parents=parents,
            class_budget_seconds=0,
        )
    )


def _paths(result: Any) -> list[str]:
    return [folder.path for folder in result.folders]


def test_unused_folder_list_only_finds_settings_by_the_environment_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scratch(tmp_path)
    monkeypatch.setenv(
        _PIN, _settings(tmp_path, "pin", age_classes=[scratch_class(root)])
    )

    result = _read()

    assert (result.status, result.refusals) == ("ok", ())
    assert _paths(result) == [str(root)]


def test_unused_folder_list_only_finds_settings_under_an_overlay_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scratch(tmp_path)
    roots = tmp_path / "roots"
    written = _settings(tmp_path, f"roots/{_NODE}", age_classes=[scratch_class(root)])
    Path(written).rename(roots / _NODE / "overlay.yaml")
    monkeypatch.setenv(_ROOTS, str(roots))

    result = _read()

    assert (result.status, result.refusals) == ("ok", ())
    assert _paths(result) == [str(root)]


def test_unused_folder_list_only_refuses_an_absent_setting_by_name(
    tmp_path: Path,
) -> None:
    result = _read(parents=(str(tmp_path),))

    assert result.status == "refused"
    assert _NODE in result.refusals[0]
    assert result.folders == ()
    assert result.parents == ()


def test_unused_folder_list_only_reads_the_pinned_file_before_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named, other = _scratch(tmp_path, "named"), _scratch(tmp_path, "other")
    monkeypatch.setenv(
        _PIN, _settings(tmp_path, "pin", age_classes=[scratch_class(other)])
    )

    result = _read(_settings(tmp_path, "given", age_classes=[scratch_class(named)]))

    assert _paths(result) == [str(named)]


_HOME_ROWS: dict[str, dict[str, Any]] = {
    "age-root": {"age_classes": [scratch_class(Path("~/w/scratch"))]},
    "lane-run-root": {"lane_run_roots": ["~/w/runs"]},
    "receipt-root": {"receipt_roots": ["~/w/receipts"]},
    "unit-root": {"unit_roots": ["~/w/units"]},
    "uv-cache": {
        "uv_caches": [
            {
                "path": "~/w/uv-cache",
                "uv_binary": "uv",
                "min_gib": 1,
                "timeout_seconds": 5,
            }
        ]
    },
}


@pytest.mark.parametrize("road", ["pinned", "environment"])
@pytest.mark.parametrize("name", sorted(_HOME_ROWS))
def test_unused_folder_list_only_refuses_a_home_path_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, road: str
) -> None:
    fields = {"age_classes": [scratch_class(_scratch(tmp_path))], **_HOME_ROWS[name]}
    written = _settings(tmp_path, "given", **fields)
    if road == "environment":
        monkeypatch.setenv(_PIN, written)

    result = _read(written if road == "pinned" else "")

    assert result.status == "refused"
    assert "'~/w/" in result.refusals[0]
    assert result.folders == ()


def test_unused_folder_list_only_ignores_a_home_path_of_another_host(
    tmp_path: Path,
) -> None:
    root = _scratch(tmp_path)
    path = Path(_settings(tmp_path, "given", age_classes=[scratch_class(root)]))
    document = yaml.safe_load(path.read_text())
    document["hosts"].append(
        {
            "name": "pool-b",
            "docker_timeout_seconds": 5,
            "age_classes": [scratch_class(Path("~/w/scratch"))],
            "unit_roots": ["~/units"],
        }
    )
    path.write_text(yaml.safe_dump(document))

    result = _read(str(path))

    assert (result.status, _paths(result)) == ("ok", [str(root)])


@pytest.mark.parametrize("field", ["lane_run_roots", "receipt_roots", "unit_roots"])
def test_unused_folder_list_only_refuses_an_unset_variable_in_a_use_root(
    tmp_path: Path, field: str
) -> None:
    written = _settings(
        tmp_path,
        "given",
        age_classes=[scratch_class(_scratch(tmp_path))],
        **{field: ["$UNSET_HOSTLOAD/runs"]},
    )

    result = _read(written)

    assert result.status == "refused"
    assert "$UNSET_HOSTLOAD/runs" in result.refusals[0]


class _Recording:
    """A container that answers one protocol with a reading that records each request and then really reads."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.requests: list[Any] = []

    def get_service(self, protocol_type: type) -> Any:
        self.asked.append(protocol_type.__name__)
        return self

    def handle(self, request: Any) -> Any:
        from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
            HandlerHostRetentionSettings,
        )

        self.requests.append(request)
        return HandlerHostRetentionSettings().handle(request)


def test_unused_folder_list_only_asks_the_container_for_its_settings(
    tmp_path: Path,
) -> None:
    root = _scratch(tmp_path)
    written = _settings(tmp_path, "given", age_classes=[scratch_class(root)])
    container = _Recording()

    result = HandlerHostFolderRead(
        container, references=ProcessReferences, ports=make_ports()
    ).handle(
        ModelHostFolderReadRequest(
            host_name="pool-a", overlay_file=written, class_budget_seconds=0
        )
    )

    assert set(container.asked) == {"ProtocolHostRetentionSettings"}
    assert [one.overlay_file for one in container.requests if one.overlay_file] == [
        written
    ]
    assert _paths(result) == [str(root)]


def test_unused_folder_list_only_shares_the_reading_with_the_retention_pass(
    tmp_path: Path,
) -> None:
    root = _scratch(tmp_path)
    written = _settings(tmp_path, "given", age_classes=[scratch_class(root)])
    container = _Recording()

    result = HandlerHostRetention(
        container, references=ProcessReferences, ports=make_ports()
    ).handle(
        ModelHostRetentionRequest(
            host_name="pool-a", overlay_file=written, dry_run=True
        )
    )

    assert result.status != "refused"
    assert set(container.asked) == {"ProtocolHostRetentionSettings"}
    assert container.requests[0].overlay_file == written
    assert any(one.declared_paths_of is not None for one in container.requests)


def test_unused_folder_list_only_resolves_the_reading_from_a_real_container(
    tmp_path: Path,
) -> None:
    from omnibase_core.container import ModelONEXContainer
    from omnibase_core.utils.util_run_coro_sync import run_coro_sync

    from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
        HandlerHostRetentionSettings,
    )
    from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
        SETTINGS_PROTOCOL,
    )

    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=SETTINGS_PROTOCOL, instance=HandlerHostRetentionSettings()
        )
    )
    root = _scratch(tmp_path)
    written = _settings(tmp_path, "given", age_classes=[scratch_class(root)])

    result = _read(written, container=container)

    assert (result.status, _paths(result)) == ("ok", [str(root)])


def test_unused_folder_list_only_binds_one_service_in_the_composition_root() -> None:
    from omnimarket.nodes.node_host_retention_effect.container.container_host_retention import (
        HOST_RETENTION_SERVICES,
    )
    from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_retention_settings import (
        SETTINGS_PROTOCOL,
    )

    reading = HOST_RETENTION_SERVICES.get_service(SETTINGS_PROTOCOL)

    assert type(reading).__name__ == "HandlerHostRetentionSettings"
    with pytest.raises(KeyError):
        HOST_RETENTION_SERVICES.get_service(dict)


class _Ticks:
    """A clock that moves only when the test moves it: one second for each entry the walk counts."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("budget", [40, 80])
def test_unused_folder_list_only_cuts_one_huge_folder_at_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: int
) -> None:
    from omnimarket.nodes.node_host_retention_effect.handlers import (
        handler_host_folder_read as reading,
    )

    base = tmp_path.resolve() / "vol"
    huge = base / "huge"
    outside = tmp_path.resolve() / "outside"
    huge.mkdir(parents=True)
    outside.mkdir()
    for number in range(400):
        (huge / f"f{number:03d}").write_bytes(b"x")
        os.link(huge / f"f{number:03d}", outside / f"f{number:03d}")
    counted: list[Any] = []
    ticks = _Ticks()
    real = reading._Walk.count

    def count(walk: Any, info: os.stat_result) -> None:
        real(walk, info)
        counted.append(walk)
        ticks.now += 1.0

    monkeypatch.setattr(reading._Walk, "count", count)
    written = _settings(
        tmp_path, "given", age_classes=[scratch_class(_scratch(tmp_path))]
    )

    result = HandlerHostFolderRead(
        references=ProcessReferences, ports=make_ports(), clock=ticks
    ).handle(
        ModelHostFolderReadRequest(
            host_name="pool-a",
            overlay_file=written,
            parents=(str(base),),
            class_budget_seconds=budget,
        )
    )

    (folder,) = result.folders
    assert len(counted) == budget
    assert len(counted[0].links) == budget - 1
    assert (folder.result, folder.reason) == ("not_seen", "survey_cut_off")
    assert folder.bytes_apparent is None
    assert folder.signature is None


def test_unused_folder_list_only_finds_each_home_path_a_row_writes() -> None:
    from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention_settings import (
        home_written_paths,
    )

    host = {
        "name": "~not-a-path",
        "age_classes": [{"root": "~/a"}, {"root": "/b"}],
        "runner_groups": [
            {"mounts": [{"host_root_template": "~/m/{id}", "container_root": "~/no"}]}
        ],
        "uv_caches": [{"path": "~/c", "uv_binary": "~/bin/uv"}],
        "cold_store": {"archive_target": "~/t", "sources": [{"glob": "~/g/*"}]},
        "superseded_caches": [{"path": "~/s"}],
        "lane_run_roots": ["~/r", "/x", "$HOME/y", "/z/~"],
        "receipt_roots": ["~other/y"],
        "unit_roots": ["~/u"],
    }

    assert home_written_paths(host) == (
        "~/a",
        "~/m/{id}",
        "~/c",
        "~/t",
        "~/s",
        "~/r",
        "~other/y",
        "~/u",
    )
    assert home_written_paths({"name": "h", "cold_store": None}) == ()


_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_host_retention_effect/overlay.example.yaml"
)


@pytest.mark.parametrize("host", ["pool-a", "pool-mac"])
def test_unused_folder_list_only_reads_the_shipped_example_without_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setenv("HOST_OWNER_HOME", str(tmp_path.resolve() / "owner"))
    parent = _scratch(tmp_path)
    handler = HandlerHostFolderRead(
        ports=make_ports(),
        references=ProcessReferences,
        proc_root=str(tmp_path / "proc"),
    )

    result = handler.handle(
        ModelHostFolderReadRequest(
            host_name=host,
            overlay_file=str(_EXAMPLE),
            parents=(str(parent),),
            class_budget_seconds=0,
        )
    )

    assert (result.status, result.refusals) == ("ok", ())
    assert _paths(result) == [str(parent / "old")]


@pytest.mark.parametrize("host", ["pool-a", "pool-mac"])
def test_unused_folder_list_only_refuses_the_example_while_its_owner_is_unnamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.delenv("HOST_OWNER_HOME", raising=False)
    handler = HandlerHostFolderRead(ports=make_ports(), references=ProcessReferences)

    result = handler.handle(
        ModelHostFolderReadRequest(
            host_name=host,
            overlay_file=str(_EXAMPLE),
            parents=(str(tmp_path),),
            class_budget_seconds=0,
        )
    )

    assert result.status == "refused"
    assert "HOST_OWNER_HOME" in result.refusals[0]
    assert result.folders == ()
