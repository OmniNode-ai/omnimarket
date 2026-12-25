# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_copy_effect.runtime_database_offsite_copy`` (OMN-28366).

``upload``  encrypt a finished dump directory and write it to the bucket the overlay names.
``seal``    the same, into a local directory: the restore drill's way to make the files without sending them.
``open``    decrypt a sealed or downloaded run into a directory, for a restore.

The encryption key, and for ``upload`` the two halves of the bucket login, are read from the files of
``--secrets-dir``, which the unit fills from the secret store at start (``secret_files`` bindings of
``node_secret_store_effect``). No value is ever an argument or a line of output.

Exit codes: 0 done; 1 a typed failure; 3 a deployment fact is missing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_offsite import (
    AgeStreamCipher,
    DirectoryOffsiteStore,
    S3OffsiteStore,
)
from omnimarket.nodes.node_work_ledger_copy_effect.container.container_work_ledger_copy_effect import (
    create_handler_database_offsite_copy,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_database_offsite_copy import (
    SUFFIX,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    ModelOffsiteRequest,
)
from omnimarket.nodes.node_work_ledger_copy_effect.overlay import (
    OverlayError,
    load_offsite_settings,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import (
    CopyStepError,
    ProtocolOffsiteStore,
)

#: The files of ``--secrets-dir``: the names the contract's ``secret_files`` bindings write.
KEY_FILE = "key"
ACCESS_KEY_ID_FILE = "access-key-id"
SECRET_ACCESS_KEY_FILE = "secret-access-key"


def _value(secrets_dir: Path, name: str) -> str:
    path = secrets_dir / name
    value = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    if not value:
        raise OverlayError(
            f"the file {name} is absent or empty: the unit fills it from the secret store"
        )
    return value


def _bucket_store(secrets_dir: Path) -> ProtocolOffsiteStore:
    import boto3

    overlay = load_offsite_settings()
    client = boto3.session.Session(
        aws_access_key_id=_value(secrets_dir, ACCESS_KEY_ID_FILE),
        aws_secret_access_key=_value(secrets_dir, SECRET_ACCESS_KEY_FILE),
        region_name=overlay.region,
    ).client("s3")
    return S3OffsiteStore(overlay, client)


def open_run(cipher: AgeStreamCipher, source: Path, target: Path) -> int:
    """Decrypt every ``.age`` file of one run directory into ``target``; returns the number of files."""
    files = sorted(source.rglob(f"*{SUFFIX}"))
    for path in files:
        out = target / path.relative_to(source).with_suffix("")
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with path.open("rb") as sealed, out.open("xb") as plain:
            cipher.decrypt(sealed, plain)
    return len(files)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("upload", "seal", "open"))
    parser.add_argument("--source-dir", required=True)
    parser.add_argument("--target-dir", help="seal and open")
    parser.add_argument("--secrets-dir", required=True)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.action != "upload" and not args.target_dir:
        parser.error(f"{args.action} needs --target-dir")
    try:
        secrets_dir = Path(args.secrets_dir)
        cipher = AgeStreamCipher(_value(secrets_dir, KEY_FILE))
        if args.action == "open":
            count = open_run(cipher, Path(args.source_dir), Path(args.target_dir))
            sys.stdout.write(f"opened files={count}\n")
            return 0 if count else 1
        store = (
            _bucket_store(secrets_dir)
            if args.action == "upload"
            else DirectoryOffsiteStore(Path(args.target_dir))
        )
    except (OverlayError, ValidationError, CopyStepError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    request = ModelOffsiteRequest(
        run_id=datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"), source_dir=args.source_dir
    )
    handler = create_handler_database_offsite_copy(store, cipher)
    result = handler.handle(request)
    sys.stdout.write(
        f"{result.outcome.value} run={result.run_id} objects={len(result.objects)} bytes={result.total_bytes}\n"
    )
    if not result.ok:
        sys.stderr.write(f"ALERT {result.outcome.value}: {result.detail}\n")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
