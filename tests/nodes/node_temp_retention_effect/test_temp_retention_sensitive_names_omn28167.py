# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A temp pass keeps an entry that holds a sensitive name, in its own name or in any name inside it.

Every file below is made up and empty of meaning. The pass judges names only: it opens none of them.
"""

from __future__ import annotations

import builtins
import io
import os
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.nodes.node_temp_retention_effect.handlers import (
    handler_temp_retention as handler,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelRetentionPass,
    ModelRetentionWindows,
    ModelTempRetentionHost,
    ModelTempRoot,
)

pytestmark = pytest.mark.unit

# The pass runs a day after the fixtures are written, so every fixture is past the window.
LATER = 24 * 3600.0


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    made = tmp_path / "tmp"
    made.mkdir()
    yield made
    for folder, _folders, _files in os.walk(made):
        os.chmod(folder, 0o700)


def make(root: Path, relative: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("made up\n")
    return path


def run(
    root: Path,
    *,
    words: tuple[str, ...] | None = None,
    dry_run: bool = False,
    references: Callable[[], handler.ProcessReferences | None] | None = None,
) -> ModelRetentionPass:
    row = ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=ModelRetentionWindows(
            retain_hours=12, pressure_percent=80, pressure_retain_hours=2
        ),
        temp_roots=(ModelTempRoot(path=str(root)),),
    )
    return handler.run_pass(
        row,
        handler.load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        dry_run=dry_run,
        references=references or handler.ProcessReferences,
        used_percent=lambda _path: 10.0,
        sensitive_words=words,
    )


def reasons(result: ModelRetentionPass) -> dict[str, str]:
    return {Path(e.path).name: e.reason for e in result.kept_named}


def test_an_entry_is_kept_by_its_own_name_or_a_name_inside(root: Path) -> None:
    make(root, "old-Backup-1/notes")
    make(root, "job/a/b/c/LOGIN-state.json")
    make(root, "deep/x/database/y")
    make(root, "restore.sh")
    make(root, "plain/notes.txt")

    result = run(root, words=("login", "database", "backup", "restore"))

    assert result.removed == (str(root / "plain"),)
    assert reasons(result) == {
        "deep": "sensitive name: database (a name inside)",
        "job": "sensitive name: login (a name inside)",
        "old-Backup-1": "sensitive name: backup (own name)",
        "restore.sh": "sensitive name: restore (own name)",
    }
    assert result.kept_reasons == {"sensitive name": 4}
    assert (root / "job/a/b/c/LOGIN-state.json").is_file()


def test_the_named_case_by_shape_is_kept_with_the_contract_default(root: Path) -> None:
    make(root, "omn24110-mut/board/made-up-cert.pem")
    make(root, "omn24110-mut/board/made-up-host.key")
    make(root, "omn24110-mut/notes.txt")
    make(root, "plain/notes.txt")

    result = run(root)

    assert result.removed == (str(root / "plain"),)
    assert "sensitive name" in reasons(result)["omn24110-mut"]


@pytest.mark.parametrize(
    "name",
    [
        "login.json",
        "passwords.txt",
        "client_secret.yaml",
        "credentials",
        "id_ed25519",
        "api-key",
        "made-up.p12",
        "events.sqlite",
        "state.db",
        "db.dump",
        "backup-0101",
        "restore-plan",
        "database",
        ".env",
        "auth.json",
        "token",
        "cookies.txt",
        ".netrc",
        ".pgpass",
        "kubeconfig",
    ],
)
def test_the_contract_default_covers_the_consent_classes(root: Path, name: str) -> None:
    make(root, f"entry/{name}")

    result = run(root)

    assert result.removed == ()
    assert (root / "entry" / name).is_file()


def test_the_pass_opens_no_file_of_the_entry(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(root, "job/made-up.pem").chmod(0o000)
    make(root, "job/notes.txt")
    opened: list[str] = []

    def spy(real: Callable[..., Any]) -> Callable[..., Any]:
        def opening(file: Any, *args: Any, **kwargs: Any) -> Any:
            if str(root) in str(file):
                opened.append(str(file))
            return real(file, *args, **kwargs)

        return opening

    monkeypatch.setattr(builtins, "open", spy(builtins.open))
    monkeypatch.setattr(io, "open", spy(io.open))
    monkeypatch.setattr(os, "open", spy(os.open))

    result = run(root)

    assert result.removed == ()
    assert opened == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_an_entry_whose_inside_cannot_be_read_is_kept(root: Path) -> None:
    make(root, "sealed-off/inner/notes")
    (root / "sealed-off/inner").chmod(0o000)
    make(root, "plain/notes")

    result = run(root)

    assert result.removed == (str(root / "plain"),)
    assert reasons(result)["sealed-off"].startswith("unreadable folder")


def test_a_folder_that_fails_to_list_for_any_reason_is_kept_and_named(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make(root, "job/inner/notes")
    real = os.scandir

    def failing(path: Any = ".") -> Any:
        if str(path).endswith("job/inner"):
            raise OSError(5, "made-up input/output error")
        return real(path)

    monkeypatch.setattr(os, "scandir", failing)

    result = run(root)

    assert result.removed == ()
    assert reasons(result)["job"].startswith("unreadable folder")


def test_a_sensitive_name_written_before_removal_keeps_the_entry(root: Path) -> None:
    make(root, "job/notes")
    reads = 0

    def references() -> handler.ProcessReferences:
        nonlocal reads
        reads += 1
        if reads == 2:
            make(root, "job/late-backup")
        return handler.ProcessReferences()

    result = run(root, words=("backup",), references=references)

    assert result.removed == ()
    assert (root / "job/late-backup").is_file()


class _Store:
    def __init__(self, record: Mapping[str, object] | None | Exception) -> None:
        self.record = record

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        assert overlay_id == handler.SENSITIVE_NAMES_OVERLAY_ID
        if isinstance(self.record, Exception):
            raise self.record
        return self.record


def test_the_store_record_overrides_the_contract_default() -> None:
    store = _Store({"document": {"name_words": ["made-up-word"]}})

    assert handler.load_sensitive_words({}, store=store) == ("made-up-word",)


def test_without_a_record_the_contract_default_applies() -> None:
    words = handler.load_sensitive_words({}, store=_Store(None))

    assert words == handler.default_sensitive_words()
    assert {"login", "key", "database", "backup", "restore", ".pem"} <= set(words)


def test_a_store_that_does_not_answer_refuses() -> None:
    with pytest.raises(NodeOverlayStoreUnansweredError):
        handler.load_sensitive_words({}, store=_Store(TimeoutError()))


@pytest.mark.parametrize("stored", [[], ["  "]])
def test_a_record_with_no_usable_word_refuses(stored: list[str]) -> None:
    with pytest.raises(NodeOverlayError):
        handler.load_sensitive_words(
            {}, store=_Store({"document": {"name_words": stored}})
        )


def test_the_settings_command_declares_the_word_list() -> None:
    import yaml

    contract = yaml.safe_load(
        (
            handler.NODE_DIR.parent / "node_overlay_setting_set_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    rows = [
        (row["key"], row["path"])
        for row in contract["settable_settings"]
        if row["overlay_id"] == handler.SENSITIVE_NAMES_OVERLAY_ID
    ]

    assert rows == [("name_words", "name_words")]
