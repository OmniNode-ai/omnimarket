# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render an APR installer with OmniMarket's official renderer from a matched wheel set."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from scripts.apr_packaging.check_wheels import read_wheel, verify_wheels

CUSTOMER_NAME = "omninode-onex"
SLIM_NAME = "omninode-apr"
RENDERER_MODULE = (
    "omnimarket.nodes.node_onex_installer_render_compute.runtime_onex_installer_render"
)
RENDERER_PACKAGE = RENDERER_MODULE.rsplit(".", 1)[0]


class InstallerRenderError(ValueError):
    """Raised when the release inputs cannot safely produce an installer."""


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise InstallerRenderError(
                f"Duplicate JSON key in customer installer config: {key}"
            )
        result[key] = value
    return result


def load_apr_request(
    full_market_path: str | Path,
    config_path: str | Path,
    customer_wheel_path: str | Path,
    slim_wheel_path: str | Path,
) -> dict[str, object]:
    """Validate the customer config and derive APR-only changes from verified wheels."""
    customer = read_wheel(customer_wheel_path)
    slim = read_wheel(slim_wheel_path)
    if customer.name != CUSTOMER_NAME:
        raise InstallerRenderError(
            f"Expected customer distribution {CUSTOMER_NAME}, found {customer.name}"
        )
    if slim.name != SLIM_NAME:
        raise InstallerRenderError(
            f"Expected lightweight distribution {SLIM_NAME}, found {slim.name}"
        )

    try:
        source = json.loads(
            Path(config_path).read_text(encoding="utf-8"),
            object_pairs_hook=_unique_json_object,
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerRenderError(
            f"Cannot read customer installer config: {exc}"
        ) from exc
    if not isinstance(source, dict):
        raise InstallerRenderError("Customer installer config must be a JSON object")
    if (
        source.get("package") != CUSTOMER_NAME
        or source.get("version") != customer.version
    ):
        raise InstallerRenderError(
            "Customer installer config package/version must match the input "
            f"wheel ({CUSTOMER_NAME}=={customer.version})"
        )

    # Verify all three artifacts before deriving any output. The verifier also
    # proves the customer wheel's exact omnimarket pin matches the full wheel.
    result = verify_wheels(
        full_market_path=full_market_path,
        customer_onex_path=customer_wheel_path,
        slim_apr_path=slim_wheel_path,
    )
    request = source.copy()
    request["package"] = SLIM_NAME
    request["version"] = str(result["slim_version"])
    request["launchers"] = ["onex"]
    return request


def _renderer_bootstrap_source() -> str:
    """Return code that verifies zipimport ownership before importing or executing."""
    return f"""
import importlib.util, os, sys, zipimport
wheel = os.path.realpath(sys.argv[1])
sys.path.insert(0, wheel)

def load_verified(name):
    parent = name.rpartition('.')[0]
    prefix = os.path.join(wheel, parent.replace('.', '/')) if parent else wheel
    importer = zipimport.zipimporter(prefix)
    spec = importer.find_spec(name)
    if spec is None or spec.loader is None:
        raise SystemExit('trusted wheel does not contain renderer package/module: ' + name)
    archive = getattr(spec.loader, 'archive', None)
    origin = getattr(spec, 'origin', None)
    if not archive or os.path.realpath(archive) != wheel:
        raise SystemExit('refusing renderer from outside trusted wheel: ' + name)
    if not origin or not os.path.realpath(origin).startswith(wheel + os.sep):
        raise SystemExit('refusing renderer origin outside trusted wheel: ' + name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

# Load each package only after confirming its zipimport loader belongs to the
# exact approved archive. This prevents a site-packages Market copy from
# supplying an omnimarket namespace or any renderer package component.
load_verified('omnimarket')
load_verified('omnimarket.nodes')
load_verified({RENDERER_PACKAGE!r})
renderer = load_verified({RENDERER_MODULE!r})
raise SystemExit(renderer.main())
""".lstrip()


def _render_from_wheel(market_wheel: str | Path, request: dict[str, object]) -> bytes:
    bootstrap = _renderer_bootstrap_source()
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                bootstrap,
                str(Path(market_wheel).resolve()),
            ],
            input=(json.dumps(request, separators=(",", ":")) + "\n").encode(),
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallerRenderError(
            f"Could not run official installer renderer: {exc}"
        ) from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise InstallerRenderError(
            f"Official installer renderer exited {completed.returncode}: {detail}"
        )
    return completed.stdout


def _sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_installer(
    full_market_path: str | Path,
    customer_onex_path: str | Path,
    slim_apr_path: str | Path,
    customer_installer_json: str | Path,
    full_market_sha256: str,
    output_path: str | Path,
) -> tuple[Path, str]:
    """Verify inputs, render from the matched Market wheel, and create output once."""
    if len(full_market_sha256) != 64 or any(
        char not in "0123456789abcdef" for char in full_market_sha256
    ):
        raise InstallerRenderError(
            "Full Market SHA-256 must be 64 lowercase hexadecimal characters"
        )
    actual_sha256 = _sha256(full_market_path)
    if actual_sha256 != full_market_sha256:
        raise InstallerRenderError(
            f"Full Market wheel SHA-256 mismatch: expected {full_market_sha256}, "
            f"got {actual_sha256}"
        )
    output = Path(output_path)
    if output.exists():
        raise InstallerRenderError(
            f"Output already exists; refusing to overwrite: {output}"
        )
    request = load_apr_request(
        full_market_path,
        customer_installer_json,
        customer_onex_path,
        slim_apr_path,
    )
    script = _render_from_wheel(full_market_path, request)

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("xb") as stream:
            stream.write(script)
    except FileExistsError as exc:
        raise InstallerRenderError(
            f"Output already exists; refusing to overwrite: {output}"
        ) from exc
    digest = hashlib.sha256(script).hexdigest()
    return output, digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-market", required=True, type=Path)
    parser.add_argument("--customer-onex", required=True, type=Path)
    parser.add_argument("--slim-apr", required=True, type=Path)
    parser.add_argument("--customer-installer-json", required=True, type=Path)
    parser.add_argument("--full-market-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        output, digest = render_installer(
            args.full_market,
            args.customer_onex,
            args.slim_apr,
            args.customer_installer_json,
            args.full_market_sha256,
            args.out,
        )
    except (InstallerRenderError, ValueError, OSError) as exc:
        print(f"installer render failed: {exc}", file=sys.stderr)
        return 1
    print(f"{output}  sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
