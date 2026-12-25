# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The undeclared read check takes the declared_settings register from the newest settings export (OMN-21261, AC12).

omnimarket is public, so its CI job runs on GitHub-hosted runners that cannot read the settings store. A job on the private
settings repository's self-hosted runners exports the register as a file, and this job downloads the newest one. The file is
trusted only when its sha256 matches its document and it is fresh: a missing, altered, undated, stale or future-dated export is
INDETERMINATE (exit 3), never a pass and never a fall back to an overlay file register.

Failure modes, each with its test below: F1 file missing; F2 not JSON; F3 document empty or not a mapping; F4 wrong overlay id;
F5 sha256 mismatch; F6 exported_at missing, unparseable or without a timezone; F7 older than the limit; F8 dated in the future;
F9 --register-file together with --register-from-store; F10 the tree mode reads a stale export; F11 an empty --register-file,
which fell back to the overlay file register. Positive controls: a fresh export admits a read it declares and refuses one it
does not, while an overlay file register that declares it is ignored.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNREAD,
    EXIT_USAGE,
    main,
)

pytestmark = pytest.mark.unit

REGISTER = {"schema_version": 1, "declared_env": ["host:* ONEX_EXPORT_DECLARED=v"]}
FILE_REGISTER = {"schema_version": 1, "declared_env": ["host:* ONEX_FILE_ONLY=v"]}


def _sha(document: Any) -> str:
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _export(
    tmp_path: Path,
    *,
    document: Any = REGISTER,
    age: timedelta = timedelta(minutes=5),
    exported_at: str | None = None,
    sha: str | None = None,
    overlay_id: str = "declared_settings",
    drop: tuple[str, ...] = (),
) -> Path:
    body: dict[str, Any] = {
        "overlay_id": overlay_id,
        "exported_at": exported_at
        if exported_at is not None
        else (datetime.now(UTC) - age).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": sha if sha is not None else _sha(document),
        "document": document,
    }
    for key in drop:
        body.pop(key)
    path = tmp_path / "declared_settings.export.json"
    path.write_text(json.dumps(body))
    return path


def _roots(tmp_path: Path) -> Path:
    roots = tmp_path / "roots"
    (roots / "declared_settings").mkdir(parents=True, exist_ok=True)
    (roots / "declared_settings" / "overlay.yaml").write_text(
        yaml.safe_dump(FILE_REGISTER)
    )
    return roots


def _diff(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "c.diff"
    path.write_text(
        "diff --git a/src/omnimarket/x.py b/src/omnimarket/x.py\n--- /dev/null\n+++ b/src/omnimarket/x.py\n"
        f'@@ -0,0 +1,1 @@\n+a = os.environ["{name}"]\n'
    )
    return path


def _check(tmp_path: Path, export: Path, name: str, *extra: str) -> int:
    return main(
        [
            "--diff-file",
            str(_diff(tmp_path, name)),
            "--overlays-root",
            str(_roots(tmp_path)),
            "--register-file",
            str(export),
            *extra,
        ]
    )


def test_a_fresh_export_admits_a_read_it_declares(tmp_path: Path) -> None:
    assert _check(tmp_path, _export(tmp_path), "ONEX_EXPORT_DECLARED") == EXIT_OK


def test_a_fresh_export_refuses_a_read_only_the_file_register_declares(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check(tmp_path, _export(tmp_path), "ONEX_FILE_ONLY") == EXIT_REFUSED
    assert "reads env ONEX_FILE_ONLY" in capsys.readouterr().err


def _indeterminate(code: int, capsys: pytest.CaptureFixture[str], words: str) -> None:
    err = capsys.readouterr().err
    assert code == EXIT_UNREAD, err
    assert "INDETERMINATE" in err
    assert words in err


def test_f1_a_missing_export_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(tmp_path, tmp_path / "absent.json", "ONEX_EXPORT_DECLARED")
    _indeterminate(code, capsys, "absent.json")


def test_f2_an_export_that_is_not_json_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json")
    _indeterminate(_check(tmp_path, path, "ONEX_EXPORT_DECLARED"), capsys, "JSON")


@pytest.mark.parametrize("document", [{}, [], "text", None])
def test_f3_an_empty_or_non_mapping_document_is_indeterminate(
    tmp_path: Path, document: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(
        tmp_path, _export(tmp_path, document=document), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "document")


def test_f4_an_export_of_another_overlay_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(
        tmp_path, _export(tmp_path, overlay_id="node_other"), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "node_other")


@pytest.mark.parametrize("sha", ["0" * 64, "", "not-a-sha"])
def test_f5_a_sha256_that_does_not_match_the_document_is_indeterminate(
    tmp_path: Path, sha: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(tmp_path, _export(tmp_path, sha=sha), "ONEX_EXPORT_DECLARED")
    _indeterminate(code, capsys, "sha256")


def test_f5_a_missing_sha256_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(tmp_path, _export(tmp_path, drop=("sha256",)), "ONEX_EXPORT_DECLARED")
    _indeterminate(code, capsys, "sha256")


@pytest.mark.parametrize("exported_at", ["", "yesterday", "2026-12-21T03:00:00"])
def test_f6_an_unparseable_or_naive_exported_at_is_indeterminate(
    tmp_path: Path, exported_at: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(
        tmp_path, _export(tmp_path, exported_at=exported_at), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "exported_at")


def test_f6_a_missing_exported_at_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(
        tmp_path, _export(tmp_path, drop=("exported_at",)), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "exported_at")


def test_f7_an_export_older_than_the_limit_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    export = _export(tmp_path, age=timedelta(hours=2))
    code = _check(
        tmp_path, export, "ONEX_EXPORT_DECLARED", "--register-max-age-seconds", "3600"
    )
    _indeterminate(code, capsys, "older than")


def test_f7_the_default_limit_is_24_hours(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _check(
            tmp_path, _export(tmp_path, age=timedelta(hours=23)), "ONEX_EXPORT_DECLARED"
        )
        == EXIT_OK
    )
    code = _check(
        tmp_path, _export(tmp_path, age=timedelta(hours=25)), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "older than")


def test_f8_an_export_dated_in_the_future_is_indeterminate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _check(
        tmp_path, _export(tmp_path, age=-timedelta(hours=1)), "ONEX_EXPORT_DECLARED"
    )
    _indeterminate(code, capsys, "future")


def test_f9_a_register_file_and_the_store_together_is_a_usage_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(SystemExit) as raised:
        _check(
            tmp_path, _export(tmp_path), "ONEX_EXPORT_DECLARED", "--register-from-store"
        )
    assert raised.value.code == EXIT_USAGE


def test_f10_the_tree_check_reads_the_export_and_refuses_a_stale_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "x.py").write_text(
        'a = os.environ["ONEX_EXPORT_DECLARED"]\n'
    )
    ceiling = tmp_path / "ceiling.yaml"
    ceiling.write_text(
        yaml.safe_dump({"schema_version": 1, "ceiling": {"undeclared_reads": 0}})
    )

    def tree(export: Path) -> int:
        return main(
            [
                "--tree-ceiling",
                str(ceiling),
                "--repo-root",
                str(repo),
                "--overlays-root",
                str(_roots(tmp_path / f"r{export.stat().st_mtime_ns}")),
                "--register-file",
                str(export),
            ]
        )

    assert tree(_export(tmp_path)) == EXIT_OK
    _indeterminate(
        tree(_export(tmp_path, age=timedelta(hours=30))), capsys, "older than"
    )


def test_f11_an_empty_register_file_is_indeterminate_and_never_falls_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    roots = str(_roots(tmp_path))
    diff = [
        "--diff-file",
        str(_diff(tmp_path, "ONEX_FILE_ONLY")),
        "--overlays-root",
        roots,
    ]
    assert main(diff) == EXIT_OK, (
        "control: with no --register-file the overlay file declares it"
    )
    capsys.readouterr()
    _indeterminate(main([*diff, "--register-file", ""]), capsys, "--register-file")

    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "x.py").write_text('a = os.environ["ONEX_FILE_ONLY"]\n')
    ceiling = tmp_path / "ceiling.yaml"
    ceiling.write_text(
        yaml.safe_dump({"schema_version": 1, "ceiling": {"undeclared_reads": 0}})
    )
    tree = [
        "--tree-ceiling",
        str(ceiling),
        "--repo-root",
        str(repo),
        "--overlays-root",
        roots,
    ]
    assert main(tree) == EXIT_OK, (
        "control: with no --register-file the tree reads the overlay file"
    )
    capsys.readouterr()
    _indeterminate(main([*tree, "--register-file", ""]), capsys, "--register-file")
