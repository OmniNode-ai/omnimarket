# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Approved-folder write guard and stray detector (OMN-27167): refuse a write outside the approved list, report strays."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.models.model_approved_folder_settings import (
    ApprovedFolderSettingsUnavailableError,
    SettingStoreFolderSettings,
)
from omnimarket.models.model_approved_folder_write import (
    ModelStrayFileDetectRequest,
    ModelStrayFileDetectResult,
    ModelWritePathGuardRequest,
    ModelWritePathGuardResult,
)
from omnimarket.nodes.node_approved_folder_write_guard_compute.handlers.handler_write_path_guard import (
    HandlerWritePathGuard,
)
from omnimarket.nodes.node_stray_file_detector_effect.handlers.handler_stray_file_detector import (
    HandlerStrayFileDetector,
)

pytestmark = pytest.mark.unit


class FakeFolders:
    def __init__(self, approved: list[Path], forbidden: list[Path]) -> None:
        self._approved = tuple(str(p) for p in approved)
        self._forbidden = tuple(str(p) for p in forbidden)

    def approved_folders(self) -> tuple[str, ...]:
        return self._approved

    def forbidden_roots(self) -> tuple[str, ...]:
        return self._forbidden


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    drive = tmp_path / "Drive"
    ok = drive / "agents"
    ok.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    return {"drive": drive, "ok": ok, "base": tmp_path}


def test_write_outside_approved_list_is_refused_with_reason(
    world: dict[str, Path],
) -> None:
    handler = HandlerWritePathGuard(FakeFolders([world["ok"]], [world["drive"]]))
    result = handler.handle(
        ModelWritePathGuardRequest(path=str(world["drive"] / "loose.md"))
    )
    assert isinstance(result, ModelWritePathGuardResult)
    assert result.allowed is False
    assert "outside every approved folder" in result.reason
    assert "2026-12-10T14:20:16Z" in result.reason
    assert str(world["drive"] / "loose.md") in result.reason


def test_write_inside_approved_folder_is_allowed(world: dict[str, Path]) -> None:
    handler = HandlerWritePathGuard(FakeFolders([world["ok"]], [world["drive"]]))
    result = handler.handle(
        ModelWritePathGuardRequest(path=str(world["ok"] / "a" / "b.md"))
    )
    assert result.allowed is True


def test_dotdot_and_symlink_escapes_are_refused(world: dict[str, Path]) -> None:
    handler = HandlerWritePathGuard(FakeFolders([world["ok"]], [world["drive"]]))
    assert not handler.handle(
        ModelWritePathGuardRequest(path=str(world["ok"] / ".." / "x.md"))
    ).allowed
    link = world["ok"] / "escape"
    link.symlink_to(world["base"] / "elsewhere")
    assert not handler.handle(
        ModelWritePathGuardRequest(path=str(link / "x.md"))
    ).allowed


def test_relative_path_resolves_against_cwd(world: dict[str, Path]) -> None:
    handler = HandlerWritePathGuard(FakeFolders([world["ok"]], [world["drive"]]))
    assert handler.handle(
        ModelWritePathGuardRequest(path="n.md", cwd=str(world["ok"]))
    ).allowed
    assert not handler.handle(
        ModelWritePathGuardRequest(path="n.md", cwd=str(world["drive"]))
    ).allowed


def test_unreadable_setting_refuses_and_names_it() -> None:
    class Broken:
        def approved_folders(self) -> tuple[str, ...]:
            raise ApprovedFolderSettingsUnavailableError("approved_folders is not set")

        def forbidden_roots(self) -> tuple[str, ...]:
            return ()

    result = HandlerWritePathGuard(Broken()).handle(
        ModelWritePathGuardRequest(path="/x/y")
    )
    assert result.allowed is False
    assert "approved_folders is not set" in result.reason


def test_seeded_stray_is_reported_and_approved_file_is_not(
    world: dict[str, Path],
) -> None:
    (world["drive"] / "stray.md").write_text("x")
    (world["ok"] / "fine.md").write_text("x")
    result = HandlerStrayFileDetector(
        FakeFolders([world["ok"]], [world["drive"]])
    ).handle(ModelStrayFileDetectRequest())
    assert isinstance(result, ModelStrayFileDetectResult)
    assert result.stray_paths == (str(world["drive"] / "stray.md"),)
    assert result.stray_count == 1


def test_clean_roots_report_no_strays(world: dict[str, Path]) -> None:
    (world["ok"] / "fine.md").write_text("x")
    result = HandlerStrayFileDetector(
        FakeFolders([world["ok"]], [world["drive"]])
    ).handle(ModelStrayFileDetectRequest())
    assert result.stray_count == 0
    assert result.stray_paths == ()


def test_detector_reports_unreadable_settings() -> None:
    class Broken:
        def approved_folders(self) -> tuple[str, ...]:
            return ()

        def forbidden_roots(self) -> tuple[str, ...]:
            raise ApprovedFolderSettingsUnavailableError("forbidden_roots is not set")

    result = HandlerStrayFileDetector(Broken()).handle(ModelStrayFileDetectRequest())
    assert result.settings_error is not None
    assert "forbidden_roots" in result.settings_error


class FakeStore:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    async def read(self, folder: str, name: str) -> SecretStr | None:
        assert folder == "agent-write-guard"
        v = self.values.get(name)
        return None if v is None else SecretStr(v)


def test_folders_come_from_the_settings_store_not_a_code_list() -> None:
    s = SettingStoreFolderSettings(
        FakeStore({"approved_folders": '["/a","/b"]', "forbidden_roots": '["/d"]'})
    )
    assert s.approved_folders() == ("/a", "/b")
    assert s.forbidden_roots() == ("/d",)
    with pytest.raises(ApprovedFolderSettingsUnavailableError):
        SettingStoreFolderSettings(FakeStore({})).approved_folders()
    with pytest.raises(ApprovedFolderSettingsUnavailableError):
        SettingStoreFolderSettings(
            FakeStore({"approved_folders": "not json"})
        ).approved_folders()


@pytest.mark.parametrize(
    "node",
    ["node_approved_folder_write_guard_compute", "node_stray_file_detector_effect"],
)
def test_contracts_declare_topics_and_handler(node: str) -> None:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{node}").joinpath("contract.yaml").read_text()
    )
    assert contract["name"] == node
    assert contract["event_bus"]["subscribe_topics"]
    assert contract["event_bus"]["publish_topics"]
    assert contract["settings"]["folder"] == "agent-write-guard"


WRITE_CHECKED_TOPIC = "onex.evt.omnimarket.write-path-checked.v1"
STRAYS_DETECTED_TOPIC = "onex.evt.omnimarket.stray-files-detected.v1"


@pytest.mark.parametrize(
    ("node", "topic"),
    [
        ("node_approved_folder_write_guard_compute", WRITE_CHECKED_TOPIC),
        ("node_stray_file_detector_effect", STRAYS_DETECTED_TOPIC),
    ],
)
def test_contract_publishes_the_terminal_topic(node: str, topic: str) -> None:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{node}").joinpath("contract.yaml").read_text()
    )
    assert topic in contract["event_bus"]["publish_topics"]
    assert contract["terminal_event"] == topic


@pytest.mark.parametrize(
    "node",
    ["node_approved_folder_write_guard_compute", "node_stray_file_detector_effect"],
)
def test_contract_routes_by_handler_routing(node: str) -> None:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{node}").joinpath("contract.yaml").read_text()
    )
    assert "handler" not in contract
    routing = contract["handler_routing"]
    assert routing["routing_strategy"] == "operation_match"
    assert routing["handlers"][0]["handler"]["module"].startswith(
        f"omnimarket.nodes.{node}.handlers."
    )


def test_detector_declares_the_effects_runtime_profile() -> None:
    contract = yaml.safe_load(
        files("omnimarket.nodes.node_stray_file_detector_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    assert "effects" in contract["descriptor"]["runtime_profiles"]


def test_handlers_build_with_no_arguments_for_auto_wiring() -> None:
    assert HandlerWritePathGuard() is not None
    assert HandlerStrayFileDetector() is not None
