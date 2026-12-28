# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The encrypted off-site copy of a database dump directory (OMN-28366)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyrage
import pytest

from omnimarket.nodes.node_work_ledger_copy_effect import (
    runtime_database_offsite_copy as _runtime,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_offsite import (
    AgeStreamCipher,
    DirectoryOffsiteStore,
    S3OffsiteStore,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_database_offsite_copy import (
    HandlerDatabaseOffsiteCopy,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    MIN_PART_BYTES,
    EnumOffsiteOutcome,
    ModelOffsiteOverlay,
    ModelOffsiteRequest,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError
from omnimarket.nodes.node_work_ledger_copy_effect.runtime_database_offsite_copy import (
    ACCESS_KEY_ID_FILE,
    KEY_FILE,
    SECRET_ACCESS_KEY_FILE,
    main,
)

pytestmark = pytest.mark.unit

_KEY = "test-only-value-not-a-real-key-0123456789"
_RUN = "20261225T000000Z"


class _Bucket:
    """An S3 client that holds what it is sent and refuses to replace a key, as the bucket policy does."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[str] = []
        self._parts: dict[str, list[bytes]] = {}

    def put_object(self, **kw: Any) -> dict[str, str]:
        self.calls.append("put_object")
        assert kw["IfNoneMatch"] == "*"
        if kw["Key"] in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[kw["Key"]] = kw["Body"]
        return {}

    def create_multipart_upload(self, **kw: Any) -> dict[str, str]:
        self.calls.append("create_multipart_upload")
        self._parts[kw["Key"]] = []
        return {"UploadId": kw["Key"]}

    def upload_part(self, **kw: Any) -> dict[str, str]:
        self.calls.append("upload_part")
        self._parts[kw["UploadId"]].append(kw["Body"])
        return {"ETag": str(kw["PartNumber"])}

    def complete_multipart_upload(self, **kw: Any) -> dict[str, str]:
        self.calls.append("complete_multipart_upload")
        assert kw["IfNoneMatch"] == "*"
        if kw["Key"] in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[kw["Key"]] = b"".join(self._parts[kw["UploadId"]])
        return {}


class _WatchedBucket(_Bucket):
    """Names every client call beyond the create calls, a delete or an abort among them."""

    def __init__(self) -> None:
        super().__init__()
        self.other: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.other.append(name)
        raise AttributeError(name)


def _overlay() -> ModelOffsiteOverlay:
    return ModelOffsiteOverlay(
        bucket="example-bucket",
        region="us-east-1",
        prefix="daily",
        storage_class="STANDARD_IA",
        part_bytes=MIN_PART_BYTES,
    )


def _secrets(root: Path, key: str) -> str:
    """A directory holding the key file, as the unit's ``secret_files`` binding writes it."""
    root.mkdir(parents=True)
    (root / KEY_FILE).write_text(key)
    return str(root)


def _dump(root: Path, *, finished: bool = True) -> Path:
    (root / "db").mkdir(parents=True)
    (root / "db" / "toc.dat").write_bytes(b"table of contents")
    # larger than one part and incompressible enough to need several
    (root / "db" / "data.bin").write_bytes(bytes(range(256)) * 48_000)
    if finished:
        (root / "finished").write_text("2026-12-25T00:00:00Z\n")
    return root


def test_sealed_copy_opens_to_the_same_bytes(tmp_path: Path) -> None:
    source = _dump(tmp_path / "dump")
    secrets = ["--secrets-dir", _secrets(tmp_path / "s", _KEY)]
    sealed, opened = tmp_path / "sealed", tmp_path / "opened"
    assert (
        main(
            ["seal", "--source-dir", str(source), "--target-dir", str(sealed), *secrets]
        )
        == 0
    )
    run = next(sealed.iterdir())
    assert (run / "COMPLETE").is_file()
    assert b"table of contents" not in (run / "db" / "toc.dat.age").read_bytes()
    assert (
        main(["open", "--source-dir", str(run), "--target-dir", str(opened), *secrets])
        == 0
    )
    for name in ("db/toc.dat", "db/data.bin", "finished"):
        assert (opened / name).read_bytes() == (source / name).read_bytes()


def test_another_key_cannot_open_it(tmp_path: Path) -> None:
    source = _dump(tmp_path / "dump")
    sealed = tmp_path / "sealed"
    main(
        [
            "seal",
            "--source-dir",
            str(source),
            "--target-dir",
            str(sealed),
            "--secrets-dir",
            _secrets(tmp_path / "s", _KEY),
        ]
    )
    with pytest.raises(pyrage.DecryptError):
        main(
            [
                "open",
                "--source-dir",
                str(next(sealed.iterdir())),
                "--target-dir",
                str(tmp_path / "out"),
                "--secrets-dir",
                _secrets(tmp_path / "other", _KEY + "x"),
            ]
        )


def test_large_file_goes_by_parts_and_the_marker_is_last(tmp_path: Path) -> None:
    bucket = _Bucket()
    result = HandlerDatabaseOffsiteCopy(
        store=S3OffsiteStore(_overlay(), bucket), cipher=AgeStreamCipher(_KEY)
    ).handle(ModelOffsiteRequest(run_id=_RUN, source_dir=str(_dump(tmp_path / "d"))))
    assert result.outcome is EnumOffsiteOutcome.COPIED
    assert "complete_multipart_upload" in bucket.calls
    assert list(bucket.objects)[-1] == f"daily/{_RUN}/COMPLETE"
    assert f"daily/{_RUN}/manifest.json.age" in bucket.objects


def test_an_unfinished_dump_writes_nothing(tmp_path: Path) -> None:
    bucket = _Bucket()
    source = _dump(tmp_path / "d", finished=False)
    result = HandlerDatabaseOffsiteCopy(
        store=S3OffsiteStore(_overlay(), bucket), cipher=AgeStreamCipher(_KEY)
    ).handle(ModelOffsiteRequest(run_id=_RUN, source_dir=str(source)))
    assert result.outcome is EnumOffsiteOutcome.REFUSED_UNFINISHED_DUMP
    assert bucket.calls == []


def test_a_refused_write_leaves_no_complete_marker(tmp_path: Path) -> None:
    bucket = _Bucket()
    bucket.objects[f"daily/{_RUN}/db/toc.dat.age"] = b"already there"
    result = HandlerDatabaseOffsiteCopy(
        store=S3OffsiteStore(_overlay(), bucket), cipher=AgeStreamCipher(_KEY)
    ).handle(ModelOffsiteRequest(run_id=_RUN, source_dir=str(_dump(tmp_path / "d"))))
    assert result.outcome is EnumOffsiteOutcome.WRITE_FAILED
    assert f"daily/{_RUN}/COMPLETE" not in bucket.objects
    assert bucket.objects[f"daily/{_RUN}/db/toc.dat.age"] == b"already there"


@pytest.mark.parametrize("taken", ["db/data.bin.age", "db/toc.dat.age"])
def test_the_write_only_adds_objects(tmp_path: Path, taken: str) -> None:
    """A key already held, sent whole or by parts, keeps its bytes; nothing else is asked of the bucket."""
    bucket = _WatchedBucket()
    bucket.objects[f"daily/{_RUN}/{taken}"] = b"already there"
    handler = HandlerDatabaseOffsiteCopy(
        store=S3OffsiteStore(_overlay(), bucket), cipher=AgeStreamCipher(_KEY)
    )
    request = ModelOffsiteRequest(run_id=_RUN, source_dir=str(_dump(tmp_path / "d")))
    assert handler.handle(request).outcome is EnumOffsiteOutcome.WRITE_FAILED
    assert bucket.objects[f"daily/{_RUN}/{taken}"] == b"already there"
    assert bucket.other == []


def test_a_second_run_under_one_id_changes_no_stored_object(tmp_path: Path) -> None:
    bucket = _WatchedBucket()
    handler = HandlerDatabaseOffsiteCopy(
        store=S3OffsiteStore(_overlay(), bucket), cipher=AgeStreamCipher(_KEY)
    )
    request = ModelOffsiteRequest(run_id=_RUN, source_dir=str(_dump(tmp_path / "d")))
    assert handler.handle(request).outcome is EnumOffsiteOutcome.COPIED
    stored = dict(bucket.objects)
    assert handler.handle(request).outcome is EnumOffsiteOutcome.WRITE_FAILED
    assert bucket.objects == stored
    assert bucket.other == []


def test_the_drill_store_never_overwrites(tmp_path: Path) -> None:
    store = DirectoryOffsiteStore(tmp_path)
    store.put("run/a", lambda sink: sink.write(b"first"))
    with pytest.raises(CopyStepError):
        store.put("run/a", lambda sink: sink.write(b"second"))
    assert (tmp_path / "run" / "a").read_bytes() == b"first"


def test_names_cannot_leave_the_store(tmp_path: Path) -> None:
    with pytest.raises(CopyStepError):
        DirectoryOffsiteStore(tmp_path).put("../x", lambda sink: sink.write(b"x"))


def test_a_missing_key_is_indeterminate(tmp_path: Path) -> None:
    assert (
        main(
            [
                "seal",
                "--source-dir",
                "a",
                "--target-dir",
                str(tmp_path),
                "--secrets-dir",
                str(tmp_path / "none"),
            ]
        )
        == 3
    )


class _RealisticBucket(_WatchedBucket):
    """Like real S3: held keys are refused only with IfNoneMatch='*', else replaced."""

    def put_object(self, **kw: Any) -> dict[str, str]:
        self.calls.append("put_object")
        if kw.get("IfNoneMatch") == "*" and kw["Key"] in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[kw["Key"]] = kw["Body"]
        return {}

    def complete_multipart_upload(self, **kw: Any) -> dict[str, str]:
        self.calls.append("complete_multipart_upload")
        if kw.get("IfNoneMatch") == "*" and kw["Key"] in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[kw["Key"]] = b"".join(self._parts[kw["UploadId"]])
        return {}


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return datetime(2026, 12, 25, tzinfo=tz or UTC)


def _upload_secrets(root: Path) -> str:
    root.mkdir(parents=True)
    (root / KEY_FILE).write_text(_KEY)
    (root / ACCESS_KEY_ID_FILE).write_text("test-only-access-key-id")
    (root / SECRET_ACCESS_KEY_FILE).write_text("test-only-secret-access-key")
    return str(root)


def _patch_upload(monkeypatch: pytest.MonkeyPatch, bucket: _RealisticBucket) -> None:
    import boto3

    class _FakeSession:
        def __init__(self, **_kw: Any) -> None:
            pass

        def client(self, name: str) -> _RealisticBucket:
            assert name == "s3"
            return bucket

    monkeypatch.setattr(_runtime, "load_offsite_settings", _overlay)
    monkeypatch.setattr(_runtime, "datetime", _FixedDatetime)
    monkeypatch.setattr(boto3.session, "Session", _FakeSession)


def _run_upload(source: Path, secrets: str) -> int:
    return main(["upload", "--source-dir", str(source), "--secrets-dir", secrets])


def test_offsite_put_never_overwrites_on_second_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bucket = _RealisticBucket()
    _patch_upload(monkeypatch, bucket)
    source = _dump(tmp_path / "d")
    secrets = _upload_secrets(tmp_path / "s")
    assert _run_upload(source, secrets) == 0
    assert capsys.readouterr().out.startswith("copied ")
    assert list(bucket.objects)[-1] == f"daily/{_RUN}/COMPLETE"
    stored = dict(bucket.objects)
    (source / "db" / "toc.dat").write_bytes(b"changed table of contents")
    (source / "db" / "data.bin").write_bytes(b"changed" * 1000)
    assert _run_upload(source, secrets) == 1
    assert capsys.readouterr().out.startswith("write_failed ")
    assert bucket.objects == stored
    assert bucket.other == []


@pytest.mark.parametrize("taken", ["db/data.bin.age", "db/toc.dat.age"])
def test_offsite_put_never_overwrites_a_held_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, taken: str
) -> None:
    bucket = _RealisticBucket()
    bucket.objects[f"daily/{_RUN}/{taken}"] = b"already there"
    _patch_upload(monkeypatch, bucket)
    assert _run_upload(_dump(tmp_path / "d"), _upload_secrets(tmp_path / "s")) == 1
    assert bucket.objects[f"daily/{_RUN}/{taken}"] == b"already there"
    assert f"daily/{_RUN}/COMPLETE" not in bucket.objects
    assert bucket.other == []
