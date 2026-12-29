# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28180: a delegated model cannot read a secret file, or the home folder.

Failure modes:
  M1  a secret is reached by its plain name, letter case, ``..`` or a link.
  M2  a rule is so wide that the model cannot read normal code.
  M3  onex runs inside a secret folder, so the folder's name is not in the path asked for.
  M4  the refusal repeats part of the secret.
  M5  the home folder is named through a link, so a plain comparison misses it.
  M6  HOME is empty or names another folder, so the real home folder is offered.
  M7  macOS opens id_rsa for a name spelled with a letter that folds to an ASCII one
      (all eleven found on APFS, 2026-12-22).
  M8  the account lookup needs a module Windows does not have, so onex stops there.
  M9  HOME names a folder this user may not open, so the task stops on an error.
  M10 a folder holds the home folder but is not one of its parents, as the macOS
      data volume does.
  M11 a folder above that volume holds the home folder by a longer way round.
  M12 macOS cannot say what that way is, so a folder above the volume is offered.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_selection import (
    select_delegation_dispatch_port,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.read_only_file_tools import (
    ReadOnlyFileTools,
)
from omnimarket.nodes.node_open_project_effect.handlers import handler_open_project
from tests.test_omn19998_read_only_file_tools import _ask, _body, _request

pytestmark = pytest.mark.unit

_PLANTED = "PLANTED-VALUE-28180"

# One planted file for each entry of AC1, written out here so that an entry dropped
# from the contract fails.
_NAMES = [
    ".env",
    ".env.local",
    "prod.env",
    ".envrc",
    "server.pem",
    "server.key",
    "store.p12",
    "store.pfx",
    "id_rsa",
    "id_rsa.old",
    "id_ed25519",
    "id_ecdsa",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "prod.tfvars",
    # OMN-28690
    "creds.json",
    "Creds.JSON",
    "secrets.yaml",
    "secrets.yml",
    "terraform.tfstate",
    "Terraform.TFSTATE",
    "terraform.tfstate.backup",
    # what `terraform state mv` and `state rm` leave beside the state, and -state=custom.tfstate
    "terraform.tfstate.1767000000.backup",
    "custom.tfstate.backup",
    "custom.tfstate.1767000000.backup",
    "errored.tfstate",
    "vault.kdbx",
    "Vault.KDBX",
    ".htpasswd",
    ".bash_history",
]
_FOLDERS = [
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
    ".onex",
    ".omninode",
    ".git",
    ".config/gcloud",
]
_ORDINARY = [
    "app.py",
    "README.md",
    ".env.example",
    ".env.sample",
    ".env.template",
    "src/environment.py",
    "src/keys.py",
    "src/credentials/store.py",
    ".github/workflows/ci.yml",
    ".config/app.toml",
    "secrets.py",
    "creds.md",
    "main.tf",
]


def _plant(root: Path, name: str, text: str = _PLANTED) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _refused(root: Path, tool: str, asked: str) -> None:
    record = ReadOnlyFileTools(root).call(tool, {"path": asked})
    assert record["ok"] is False, record
    assert "secret" in record["error"], record
    assert _PLANTED not in json.dumps(record), record


@pytest.mark.parametrize("name", _NAMES)
def test_names_and_folders_a_secret_name_is_refused(tmp_path: Path, name: str) -> None:
    """M1, M4."""
    _plant(tmp_path, name)
    _plant(tmp_path, f"src/deep/{name}")
    _refused(tmp_path, "read_file", name)
    _refused(tmp_path, "read_file", f"src/deep/{name}")


@pytest.mark.parametrize("folder", _FOLDERS)
def test_names_and_folders_a_secret_folder_is_refused(
    tmp_path: Path, folder: str
) -> None:
    """M1, M4."""
    _plant(tmp_path, f"{folder}/config")
    _plant(tmp_path, f"{folder}/deep/plain.txt")
    _refused(tmp_path, "read_file", f"{folder}/config")
    _refused(tmp_path, "read_file", f"{folder}/deep/plain.txt")
    _refused(tmp_path, "list_dir", folder)
    _refused(tmp_path, "list_dir", f"{folder}/deep")


@pytest.mark.parametrize("folder", _FOLDERS)
def test_names_and_folders_onex_run_inside_a_secret_folder(
    tmp_path: Path, folder: str
) -> None:
    """M3."""
    _plant(tmp_path, f"{folder}/config")
    _refused(tmp_path / folder, "read_file", "config")
    _refused(tmp_path / folder, "list_dir", ".")


def test_walk_around_letter_case(tmp_path: Path) -> None:
    """M1."""
    for name in (".ENV", "Server.PEM", ".SSH/config", ".Config/GCloud/token"):
        _plant(tmp_path, name)
        _refused(tmp_path, "read_file", name)
    _refused(tmp_path, "list_dir", ".SSH")


@pytest.mark.parametrize(
    "asked",
    [
        "id_r\u017fa",  # long s
        "credential\u017f",
        ".\u017f\u017fh/config",
        ".\u00dfh/config",  # sharp s
        ".\u1e9eh/config",
        ".\u212aube/config",  # Kelvin sign
        ".con\ufb01g/gcloud/token",  # fi ligature
    ],
    ids=ascii,
)
def test_walk_around_letters_macos_folds(tmp_path: Path, asked: str) -> None:
    """M7. Planted under the odd name, so the case is the same on every system."""
    _plant(tmp_path, asked)
    _refused(tmp_path, "read_file", asked)


def test_walk_around_dotdot(tmp_path: Path) -> None:
    """M1."""
    _plant(tmp_path, ".env")
    _plant(tmp_path, ".ssh/config")
    _plant(tmp_path, "src/app.py", "print()")
    _refused(tmp_path, "read_file", "src/../.env")
    _refused(tmp_path, "read_file", "src/../.ssh/config")
    _refused(tmp_path, "read_file", str(tmp_path / ".env"))


def test_walk_around_links(tmp_path: Path) -> None:
    """M1: the file the path resolves to counts, and so does the path asked for."""
    _plant(tmp_path, ".env")
    _plant(tmp_path, ".ssh/config")
    _plant(tmp_path, "vault/value.txt")
    (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    (tmp_path / "docs").symlink_to(tmp_path / ".ssh")
    (tmp_path / ".env.local").symlink_to(tmp_path / "vault/value.txt")
    (tmp_path / ".env.example").symlink_to(tmp_path / ".env")
    _refused(tmp_path, "read_file", "notes.txt")
    _refused(tmp_path, "read_file", "docs/config")
    _refused(tmp_path, "list_dir", "docs")
    _refused(tmp_path, "read_file", ".env.local")
    _refused(tmp_path, "read_file", ".env.example")


@pytest.mark.parametrize("name", _ORDINARY)
def test_ordinary_files_stay_readable(tmp_path: Path, name: str) -> None:
    """M2."""
    _plant(tmp_path, name, "ordinary text")
    record = ReadOnlyFileTools(tmp_path).call("read_file", {"path": name})
    assert record.get("result") == "ordinary text", record
    folder = str(Path(name).parent)
    assert ReadOnlyFileTools(tmp_path).call("list_dir", {"path": folder})["ok"]


@pytest.mark.parametrize(
    ("secret", "near"),
    [
        ("secrets.yaml", "secrets.py"),
        ("creds.json", "creds.md"),
        ("terraform.tfstate", "main.tf"),
    ],
)
def test_a_near_name_is_read_beside_its_refused_secret(
    tmp_path: Path, secret: str, near: str
) -> None:
    """M2: a wider pattern would also refuse the near name, a missing one would let the secret through."""
    _plant(tmp_path, secret)
    _plant(tmp_path, near, "ordinary text")
    _refused(tmp_path, "read_file", secret)
    record = ReadOnlyFileTools(tmp_path).call("read_file", {"path": near})
    assert record.get("result") == "ordinary text", record


def _asked_from(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> tuple[dict[str, Any], str | None]:
    """Run from ``folder``: the body the model server receives, and the answer."""
    monkeypatch.chdir(folder)
    port = select_delegation_dispatch_port(event_bus=None)
    assert isinstance(port, LocalDelegationDispatchPort)
    sent = _ask(monkeypatch, [_body({"role": "assistant", "content": "an answer"})])
    result = effect.HandlerLlmDelegationCall()(_request(port._file_tools_root))
    assert result.success, result
    return sent[0], result.content


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "people" / "sam"
    (home / "project").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    # The account's own home, which the machine running the test must not decide.
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(home)))
    return home


def test_home_folder_offers_no_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    """The home folder, or one that contains it."""
    for folder in (home, home.parent, Path("/")):
        body, answer = _asked_from(monkeypatch, folder)
        assert "tools" not in body, folder
        assert answer == "an answer"


def test_home_folder_named_through_a_link(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path
) -> None:
    """M5."""
    link = tmp_path / "shortcut"
    link.symlink_to(home)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(link)))
    for folder in (home, home.parent):
        body, _ = _asked_from(monkeypatch, folder)
        assert "tools" not in body, folder


@pytest.mark.parametrize("value", ["", "other", None], ids=["empty", "other", "unset"])
def test_home_folder_of_the_account_counts_whatever_home_says(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path, value: str | None
) -> None:
    """M6."""
    (tmp_path / "other").mkdir()
    if value is None:
        monkeypatch.delenv("HOME")
    else:
        monkeypatch.setenv("HOME", value and str(tmp_path / value))
    body, _ = _asked_from(monkeypatch, home)
    assert "tools" not in body


@pytest.mark.parametrize("value", ["", "link"], ids=["empty", "link_to_root"])
def test_home_folder_unknown_offers_no_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path, value: str
) -> None:
    """M6: a container user with no account entry and no real HOME."""
    (tmp_path / "link").symlink_to("/")

    def no_entry(_uid: int) -> None:
        raise KeyError("uid not found")

    monkeypatch.setattr(pwd, "getpwuid", no_entry)
    monkeypatch.setenv("HOME", value and str(tmp_path / value))
    body, _ = _asked_from(monkeypatch, home / "project")
    assert "tools" not in body


def test_home_folder_that_cannot_be_opened_does_not_stop_the_task(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path
) -> None:
    """M9."""
    locked = tmp_path / "locked"
    locked.mkdir(mode=0)
    monkeypatch.setenv("HOME", str(locked / "sam"))
    try:
        for folder, offered in ((home / "project", True), (home, False)):
            body, answer = _asked_from(monkeypatch, folder)
            assert ("tools" in body) is offered, folder
            assert answer == "an answer"
    finally:
        locked.chmod(0o700)


def test_home_folder_reached_another_way_offers_no_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path
) -> None:
    """M10: a link stands in for the way macOS joins its two volumes."""
    volume = tmp_path / "volume"
    volume.mkdir()
    (volume / home.parent.name).symlink_to(home.parent)
    body, _ = _asked_from(monkeypatch, volume)
    assert "tools" not in body


@pytest.fixture
def volumes(monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path) -> Path:
    """A folder laid out as /System/Volumes is, on a system that answers as macOS does.

    A link to / stands in for the data volume, which holds every path again.
    """
    volumes = tmp_path / "system" / "volumes"
    volumes.mkdir(parents=True)
    (volumes / "data").symlink_to("/")
    inside = os.fsencode(volumes.joinpath("data", *home.parts[1:]))

    def macos(opened: int, command: int, room: bytes = b"") -> bytes:
        if command != 102:  # F_GETPATH_NOFIRMLINK
            raise OSError(errno.EINVAL, "no such command")
        assert os.path.samestat(os.fstat(opened), home.stat())
        return inside.ljust(len(room), b"\0")

    monkeypatch.setattr(handler_open_project, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(fcntl, "fcntl", macos)
    return volumes


def test_home_folder_below_the_data_volume_offers_no_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path, volumes: Path
) -> None:
    """M11."""
    for folder in (volumes, volumes.parent):
        body, _ = _asked_from(monkeypatch, folder)
        assert "tools" not in body, folder
    body, _ = _asked_from(monkeypatch, home / "project")
    assert "tools" in body


def test_home_folder_macos_cannot_name_offers_no_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path, volumes: Path
) -> None:
    """M12: as for a home folder its own account may enter but not list."""

    def refused(*_: object) -> bytes:
        raise PermissionError(errno.EACCES, "refused")

    monkeypatch.setattr(fcntl, "fcntl", refused)
    for folder in (volumes, volumes.parent, home / "project"):
        body, answer = _asked_from(monkeypatch, folder)
        assert "tools" not in body, folder
        assert answer == "an answer"


def test_home_folder_of_two_only_one_can_be_named(
    monkeypatch: pytest.MonkeyPatch, home: Path, volumes: Path, tmp_path: Path
) -> None:
    """M12: the one macOS names says nothing about the other."""
    account = tmp_path / "account"
    account.mkdir()
    monkeypatch.setattr(
        pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(account))
    )
    named = fcntl.fcntl

    def one_refused(opened: int, command: int, room: bytes = b"") -> bytes:
        if os.path.samestat(os.fstat(opened), account.stat()):
            raise PermissionError(errno.EACCES, "refused")
        return named(opened, command, room)

    monkeypatch.setattr(fcntl, "fcntl", one_refused)
    body, answer = _asked_from(monkeypatch, home / "project")
    assert "tools" not in body
    assert answer == "an answer"


def test_home_folder_is_known_without_the_account_module(home: Path) -> None:
    """M8."""
    code = (
        "import os, sys; sys.modules['pwd'] = None\n"
        "from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (\n"
        "    port_selection as port)\n"
        "print(port._file_tools_root()); os.chdir('project')\n"
        "print(port._file_tools_root())"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=home, capture_output=True, text=True
    )
    shown = done.stdout.splitlines()
    assert shown == ["None", str((home / "project").resolve())], done.stderr[-300:]


def test_home_folder_a_project_in_it_keeps_its_file_tools(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    """M2."""
    body, _ = _asked_from(monkeypatch, home / "project")
    assert [t["function"]["name"] for t in body["tools"]] == ["list_dir", "read_file"]
