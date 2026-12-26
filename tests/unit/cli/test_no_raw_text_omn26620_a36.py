# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No command shows raw error text when ~/.onex cannot be read (OMN-26620 AC9).

Found on 26 December with the released onex: ``onex doctor`` printed
"PermissionError(13, 'Permission denied')", and ``onex models list``, ``onex models test``,
``onex logout`` and ``onex settings`` ended with a traceback. Every command runs as a person
starts it: its own process, its own home folder, nothing replaced.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.onex_cli import ONEX_ARGV

pytestmark = [
    pytest.mark.unit,
    pytest.mark.timeout(120),
    pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder"),
]

_RAW = re.compile(
    r"Traceback|Errno|\w+(?:Error|Exception)\b|Permission denied|Not a directory|strerror"
)
_COMMANDS = (
    "doctor",
    "settings",
    "logout",
    "models list",
    "models test",
    "delegation status",
    "delegation on",
    "dashboard status",
    "stack status",
    "metering",
    "secret list",
)
#: These read the folder first, so they have to say what is wrong and what to do.
_NEEDS_IT = {"settings", "logout", "models list", "models test"}


@pytest.fixture(params=["a folder nobody may open", "a file nobody may read"])
def home(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / ".onex"
    folder.mkdir()
    config = folder / "config.yaml"
    config.write_text("{}\n")
    shut = folder if "folder" in request.param else config
    shut.chmod(0)
    yield tmp_path
    shut.chmod(0o700)


def _onex(home: Path, words: str) -> str:
    env = {
        name: value
        for name, value in os.environ.items()
        if name in ("PATH", "PYTHONPATH", "LANG", "VIRTUAL_ENV")
    }
    done = subprocess.run(
        [*ONEX_ARGV, *words.split()],
        env={**env, "HOME": str(home), "TMPDIR": str(home)},
        cwd=home,
        input="",
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    return done.stdout + done.stderr


@pytest.mark.parametrize("words", _COMMANDS)
def test_ac9_a_folder_that_cannot_be_read_is_said_in_plain_words(
    home: Path, words: str
) -> None:
    said = _onex(home, words)
    assert not _RAW.search(said), said[-1500:]
    if words in _NEEDS_IT:
        plain = " ".join(said.split())
        assert "onex could not read ~/.onex/config.yaml." in plain, said
        assert "Check that it is there and readable, then try again." in plain, said


@pytest.mark.parametrize("words", ["doctor", "models list", "settings"])
def test_ac9_a_file_where_the_folder_belongs(tmp_path: Path, words: str) -> None:
    (tmp_path / ".onex").write_text("x")
    said = _onex(tmp_path, words)
    assert not _RAW.search(said), said[-1500:]


@pytest.mark.parametrize("words", ["delegation log", "metering"])
def test_ac9_records_that_are_no_records(tmp_path: Path, words: str) -> None:
    """A warning of the program's own log went to the screen with the raw error in it."""
    onex = tmp_path / ".onex"
    onex.mkdir()
    env = {**os.environ, "HOME": str(tmp_path)}
    where = "from omnimarket.projection.sqlite_database import default_evidence_db_path as p; print(p())"
    found = subprocess.run(
        [sys.executable, "-c", where],
        env={k: v for k, v in env.items() if not k.startswith(("ONEX", "OMNI"))},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    records = Path(found.stdout.strip())
    assert tmp_path in records.parents, records
    records.parent.mkdir(parents=True, exist_ok=True)
    records.write_text("these are no records " * 200)
    said = _onex(tmp_path, words)
    assert not _RAW.search(said), said[-1500:]
    assert "could not be read:" not in said, said[-1500:]
    if words == "delegation log":
        assert "onex could not read its routing log." in " ".join(said.split()), said


def test_ac9_the_usage_page_keeps_its_raw_errors_in_the_log(tmp_path: Path) -> None:
    """The same for the numbers of the TUI, one of whose sources cannot be read."""
    (tmp_path / "tests").mkdir()
    ask = (
        "from pathlib import Path; import sys; from omnimarket.nodes."
        "node_onex_setup_effect.cli_usage import read_usage; "
        "read_usage(Path(sys.argv[1]), tests_path=Path(sys.argv[2]))"
    )
    db = tmp_path / "db"
    db.write_text("these are no records " * 200)
    done = subprocess.run(
        [sys.executable, "-c", ask, str(db), str(tmp_path / "tests")],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert not _RAW.search(done.stdout + done.stderr), done.stderr[-1500:]
    logs = "".join(one.read_text() for one in (tmp_path / ".onex/logs").glob("*"))
    assert "usage" in logs, "the error is kept for support"


_LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"


def _customer(home: Path, words: str) -> str:
    """onex through the program that a customer's ``onex`` starts."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "PYTHONPATH", "LANG")}
    done = subprocess.run(
        [sys.executable, "-m", _LAUNCHER, *words.split()],
        env={**env, "HOME": str(home), "TMPDIR": str(home)},
        cwd=home,
        input="",
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    return done.stdout + done.stderr


def _damage(home: Path, damage: str) -> None:
    config = home / ".onex" / "config.yaml"
    config.parent.mkdir()
    if damage == "a folder":
        config.mkdir()
    else:
        config.write_bytes(
            {"not text": b"\xff\xfe\x00", "bad yaml": b"a: [1", "a list": b"- 1\n"}[
                damage
            ]
        )


@pytest.mark.parametrize("words", ["doctor", "models list", "models test", "settings"])
@pytest.mark.parametrize("damage", ["not text", "a folder", "bad yaml", "a list"])
def test_ac9_a_damaged_settings_file_is_said_in_plain_words(
    tmp_path: Path, damage: str, words: str
) -> None:
    _damage(tmp_path, damage)
    said = _customer(tmp_path, words)
    assert not _RAW.search(said), said[-1500:]
    if words == "settings":  # the others can do without it
        assert "onex could not read ~/.onex/config.yaml." in said, said[-1500:]


@pytest.mark.parametrize("damage", ["not text", "a folder", "bad yaml", "a list"])
@pytest.mark.parametrize("words", ["delegate --json hello", "delegate hello"])
def test_ac9_a_task_names_the_damaged_settings_file(
    tmp_path: Path, damage: str, words: str
) -> None:
    """A task reads the file as well, in code of another package: it is looked at before."""
    _damage(tmp_path, damage)
    said = _customer(tmp_path, words)
    assert said.startswith("Error: onex could not read ~/.onex/config.yaml."), said
    assert said.count("\n") == 1, said
    assert ("not valid YAML" in said) == (damage != "a folder"), said
    assert not _RAW.search(said), said


def test_ac9_what_nobody_expected_is_said_in_plain_words(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Whatever breaks, no traceback stands in front of a person."""
    from omnimarket.nodes.node_onex_sign_in_effect import launcher

    def breaks(_args: list[str]) -> None:
        raise RuntimeError("boom in /srv/private/place")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(launcher, "hand_over", breaks)
    monkeypatch.setattr(launcher, "_gate_applies", lambda: False)
    with pytest.raises(SystemExit) as ended:
        launcher.main(["doctor"])
    assert ended.value.code == 1
    shown = capsys.readouterr()
    said = " ".join((shown.out + shown.err).split())
    assert "Something went wrong in onex." in said, said
    assert "boom" not in said
    assert "/srv/private" not in said
    logs = "".join(one.read_text() for one in (tmp_path / ".onex/logs").glob("*"))
    assert "boom" in logs, "the raw text is kept for support"
