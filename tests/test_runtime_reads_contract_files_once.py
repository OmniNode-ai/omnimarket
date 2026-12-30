# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime reads its contract files and its backend registry once per process (OMN-27598)."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store import store_backend_registry
from omnimarket.inference import task_class_authority
from omnimarket.nodes import contract_topics


@pytest.fixture(autouse=True)
def _leave_no_kept_read_behind() -> Iterator[None]:
    """These tests fill the process-wide read caches; a later test in the process starts from none."""
    task_class_authority.load_task_class_authority.cache_clear()
    contract_topics._read_contract.cache_clear()
    store_backend_registry.load_registered_backends.cache_clear()
    yield
    task_class_authority.load_task_class_authority.cache_clear()
    contract_topics._read_contract.cache_clear()
    store_backend_registry.load_registered_backends.cache_clear()


def test_runtime_reads_contract_files_once_task_class_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[object] = []
    real = task_class_authority.yaml.safe_load

    def counting(stream: str) -> object:
        reads.append(stream)
        return real(stream)

    monkeypatch.setattr(task_class_authority.yaml, "safe_load", counting)
    task_class_authority.load_task_class_authority.cache_clear()
    first = task_class_authority.load_task_class_authority()
    second = task_class_authority.load_task_class_authority()
    assert first == second
    assert first is not second
    assert len(reads) == 1


def test_runtime_reads_contract_files_once_task_class_authority_sees_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tmp_path / "authority.yaml"
    shutil.copyfile(task_class_authority._DEFAULT_AUTHORITY_PATH, copy)
    reads: list[object] = []
    real = task_class_authority.yaml.safe_load

    def counting(stream: str) -> object:
        reads.append(stream)
        return real(stream)

    monkeypatch.setattr(task_class_authority.yaml, "safe_load", counting)
    task_class_authority.load_task_class_authority(copy)
    task_class_authority.load_task_class_authority(copy)
    assert len(reads) == 1
    copy.write_text(
        copy.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8"
    )
    task_class_authority.load_task_class_authority(copy)
    assert len(reads) == 2


def test_runtime_reads_contract_files_once_secret_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        "secrets:\n  GITHUB_TOKEN:\n    required: true\n", encoding="utf-8"
    )
    reads: list[str] = []
    real = contract_topics.load_yaml_text

    def counting(text: str) -> object:
        reads.append(text)
        return real(text)

    monkeypatch.setattr(contract_topics, "load_yaml_text", counting)
    assert (
        contract_topics.contract_secret_ref(contract, "GITHUB_TOKEN") == "GITHUB_TOKEN"
    )
    assert (
        contract_topics.contract_secret_ref(contract, "GITHUB_TOKEN") == "GITHUB_TOKEN"
    )
    assert len(reads) == 1
    contract.write_text(
        "secrets:\n  GITHUB_TOKEN:\n    required: true\n  OTHER:\n    required: false\n",
        encoding="utf-8",
    )
    assert contract_topics.contract_secret_ref(contract, "OTHER") == "OTHER"
    assert len(reads) == 2


def test_runtime_reads_contract_files_once_backend_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans: list[str] = []
    real = store_backend_registry.entry_points

    def counting(**kwargs: str) -> object:
        scans.append(kwargs["group"])
        return real(**kwargs)

    monkeypatch.setattr(store_backend_registry, "entry_points", counting)
    store_backend_registry.load_registered_backends.cache_clear()
    first = store_backend_registry.load_registered_backends()
    second = store_backend_registry.load_registered_backends()
    assert first == second
    assert len(scans) == 1
