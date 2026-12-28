# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118 AC5: trace ticket dispatch without executing either caller."""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from importlib import metadata
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_proof_judge_compute.runtime_lab_proof_judge import main

_ROOT = Path(__file__).resolve().parents[4]
_SKILL = "src/omnimarket/nodes/node_create_ticket/contract.yaml"
_CLI = "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"
_SOURCE = "src/omnimarket/handlers/ticket/ticket_cli.py"
_SEND = "src/omnimarket/handlers/scm/handler_scm_dispatch.py"


@pytest.fixture
def ticket_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the real dispatch paths but exclude any independent publisher."""
    monkeypatch.chdir(tmp_path)
    for path in (
        "pyproject.toml",
        "uv.lock",
        _SKILL,
        _CLI,
        _SOURCE,
        _SEND,
    ):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_ROOT / path, path)
    # A declared start passes on its own (OMN-28363); these tests trace the sender alone.
    skill = yaml.safe_load(Path(_SKILL).read_text())
    del skill["runtime_dispatch"]["on_demand"]
    Path(_SKILL).write_text(yaml.safe_dump(skill))


@pytest.mark.parametrize("contract", [_SKILL, _CLI], ids=["skill", "ticket-cli"])
def test_registered_ticket_caller(ticket_sources: None, contract: str) -> None:
    assert main(["contract-surface", contract]) == 0


def test_skill_sends_only_to_first_raw_subscription(
    ticket_sources: None, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = Path(_SKILL)
    document = yaml.safe_load(contract.read_text())
    topics = document["event_bus"]["subscribe_topics"]
    command = topics[0]
    topics.insert(0, "onex.evt.example.first.v1")
    contract.write_text(yaml.safe_dump(document))

    assert main(["contract-surface", _SKILL]) == 1
    assert command in capsys.readouterr().err


def test_ticket_cli_without_publish_is_not_a_caller(
    ticket_sources: None, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = Path(_SEND)
    source = transport.read_text()
    send = "await self._bus.publish("
    assert source.count(send) == 1
    transport.write_text(source.replace(send, "await self._bus.preview("))

    assert main(["contract-surface", _CLI]) == 1
    command = yaml.safe_load(Path(_CLI).read_text())["runtime_dispatch"][
        "command_topic"
    ]
    assert command in capsys.readouterr().err


@pytest.mark.parametrize("path", [_SKILL, _CLI])
def test_extra_subscription_is_never_covered(ticket_sources: None, path: str) -> None:
    contract = Path(path)
    document = yaml.safe_load(contract.read_text())
    document["event_bus"]["subscribe_topics"].append("onex.cmd.example.unclaimed.v1")
    contract.write_text(yaml.safe_dump(document))
    assert main(["contract-surface", path]) == 1


@pytest.mark.parametrize(
    ("path", "before", "after", "target"),
    [
        (
            "pyproject.toml",
            'node_create_ticket = "omnimarket.nodes.node_create_ticket"',
            'node_create_ticket = "omnimarket.nodes.node_missing"',
            _SKILL,
        ),
        (
            "pyproject.toml",
            "omnimarket.handlers.ticket.ticket_cli:ticket_group",
            "omnimarket.handlers.ticket.ticket_cli:help_only",
            _CLI,
        ),
        (_SOURCE, "terminal = asyncio.run(call())", "terminal = reply", _CLI),
        (_SOURCE, "topics=load_ticket_topics()", "topics=load_other_topics()", _CLI),
        (_SOURCE, '@click.group("ticket")', "", _CLI),
        (_SOURCE, 'dispatch["command_topic"]', 'dispatch["other"]', _CLI),
        (
            _SOURCE,
            'resources.files("omnimarket.nodes.node_linear_ticket_write_effect")',
            'resources.files("omnimarket.nodes.node_other")',
            _CLI,
        ),
        (
            _SEND,
            "await self._bus.publish(",
            "return\n            await self._bus.publish(",
            _CLI,
        ),
    ],
)
def test_disconnected_route(
    ticket_sources: None, path: str, before: str, after: str, target: str
) -> None:
    data = Path(path).read_text()
    assert data.count(before) == 1
    Path(path).write_text(data.replace(before, after))
    assert main(["contract-surface", target]) == 1


def test_missing_cli_terminal_mapping(ticket_sources: None) -> None:
    contract = Path(_CLI)
    document = yaml.safe_load(contract.read_text())
    del document["runtime_dispatch"]["terminal_events"]["success"]
    contract.write_text(yaml.safe_dump(document))
    assert main(["contract-surface", _CLI]) == 1


@pytest.mark.parametrize("provider", ["omnibase-core", "omnibase-infra"])
def test_unmatched_skill_source(ticket_sources: None, provider: str) -> None:
    lock = Path("uv.lock")
    data = tomllib.loads(lock.read_text())
    (package,) = (p for p in data["package"] if p["name"] == provider)
    source = package["source"]["git"]
    lock.write_text(
        lock.read_text().replace(source, source.partition("#")[0] + "#" + "0" * 40)
    )
    assert main(["contract-surface", _SKILL]) == 1


def test_unstaged_send_cannot_rescue_index(
    ticket_sources: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    subprocess.run(
        ["git", "init", "-q"], check=True, env=scrub_git_location_env(os.environ)
    )
    transport = Path(_SEND)
    original = transport.read_text()
    transport.write_text(
        original.replace("await self._bus.publish(", "await self._bus.preview(")
    )
    subprocess.run(
        ["git", "add", "."], check=True, env=scrub_git_location_env(os.environ)
    )
    transport.write_text(original)
    assert main(["contract-surface", "--staged", _CLI]) == 1
    assert main(["contract-surface", _CLI]) == 0
    subprocess.run(
        ["git", "add", _SEND], check=True, env=scrub_git_location_env(os.environ)
    )
    transport.unlink()
    assert main(["contract-surface", "--staged", _CLI]) == 0


@pytest.mark.parametrize(
    ("file", "source", "change"),
    [
        (
            "skill_mapping.yaml",
            "node_name: node_create_ticket",
            "node_name: node_unregistered",
        ),
        ("cli_skill.py", "node_name=mapping.node_name,", "node_name=other,"),
        (
            "cli_skill.py",
            "node_name=mapping.node_name,",
            "node_name=mapping.node_name,\n        runtime_factory=other,",
        ),
        (
            "receipt_mode.py",
            "(runtime_factory or _runtime_factory(phase_stopwatch))(",
            "other(",
        ),
        (
            "skill_mapping.yaml",
            "node_name: node_create_ticket",
            "node_name: node_create_ticket\n    remote_dispatch: {lane: dev}",
        ),
        (
            "runtime_local.py",
            "await bus.publish(\n            subscribe_topics[0],",
            "await bus.preview(\n            subscribe_topics[0],",
        ),
    ],
)
def test_skill_requires_mapping_and_send(
    ticket_sources: None,
    monkeypatch: pytest.MonkeyPatch,
    file: str,
    source: str,
    change: str,
) -> None:
    from omnimarket.handlers import adapter_skill_command_source as skill_source

    original = skill_source._recorded

    def changed(dist: metadata.Distribution, suffix: str) -> str:
        data = original(dist, suffix)
        if suffix.endswith(file):
            assert source in data
            return data.replace(source, change)
        return data

    monkeypatch.setattr(skill_source, "_recorded", changed)
    assert main(["contract-surface", _SKILL]) == 1
