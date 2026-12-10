# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Focused offline regressions for renderer trust and installer output guards."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from omnimarket.nodes.node_apr_packaging_effect.handlers import (
    handler_render_installer as renderer,
)
from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_render_installer import (
    InstallerRenderError,
)

CUSTOMER_CONFIG = {
    "package": "omninode-onex",
    "version": "0.0.1.post1",
    "python": "3.12",
    "launchers": ["onex", "omni-agent"],
    "uv_version": "0.13.8",
    "uv_min_version": "0.8.0",
    "uv_sha256": {
        "aarch64-apple-darwin": "a" * 64,
        "x86_64-apple-darwin": "b" * 64,
        "x86_64-unknown-linux-gnu": "c" * 64,
        "aarch64-unknown-linux-gnu": "d" * 64,
    },
    "uv_download_base_url": "https://github.com/astral-sh/uv/releases/download",
    "support_url": "https://omninode.ai",
}


def _wheel(
    path: Path, name: str, version: str, files: dict[str, bytes] | None = None
) -> Path:
    dist_info = f"{name.replace('-', '_')}-{version}.dist-info"
    payload = dict(files or {})
    payload[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.3\nName: {name}\nVersion: {version}\n\n"
    ).encode()
    payload[f"{dist_info}/WHEEL"] = b"Wheel-Version: 1.0\nTag: py3-none-any\n"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member, content in sorted(payload.items()):
            archive.writestr(member, content)
    return path


def _render_files(target_module: bytes) -> dict[str, bytes]:
    files = {
        "omnimarket/__init__.py": b"\n",
        "omnimarket/nodes/__init__.py": b"\n",
        "omnimarket/nodes/node_onex_installer_render_compute/__init__.py": b"\n",
        "omnimarket/nodes/node_onex_installer_render_compute/runtime_onex_installer_render.py": target_module,
    }
    return files


class RenderInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.market = self.root / "market.whl"
        self.customer = _wheel(
            self.root / "customer.whl", "omninode-onex", "0.0.1.post1"
        )
        self.slim = _wheel(self.root / "slim.whl", "omninode-apr", "0.4.327")
        self.config = self.root / "installer.json"
        self.config.write_text(json.dumps(CUSTOMER_CONFIG), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_renderer_executes_from_the_exact_market_wheel(self) -> None:
        market = _wheel(
            self.market,
            "omnimarket",
            "0.4.327",
            _render_files(
                b"def main():\n    print('renderer-from-trusted-wheel')\n    return 0\n"
            ),
        )
        fallback = self.root / "fallback"
        fallback_file = (
            fallback
            / "omnimarket/nodes/node_onex_installer_render_compute/runtime_onex_installer_render.py"
        )
        fallback_file.parent.mkdir(parents=True)
        fallback_file.write_text(
            "def main():\n    print('renderer-from-installed-copy')\n    return 0\n",
            encoding="utf-8",
        )
        shim = (
            "import sys; sys.path.append(sys.argv[2]); "
            f"exec({renderer._renderer_bootstrap_source()!r})"
        )
        # The same isolation flags as production; test code adds a simulated
        # site-packages copy after the approved archive on sys.path.
        import subprocess
        import sys

        ran = subprocess.run(
            [sys.executable, "-I", "-B", "-c", shim, str(market), str(fallback)],
            input=b"{}\n",
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert ran.returncode == 0, ran.stderr.decode()
        assert ran.stdout.strip() == b"renderer-from-trusted-wheel"

    def test_missing_wheel_module_does_not_fall_back_to_site_package(self) -> None:
        market = _wheel(
            self.market,
            "omnimarket",
            "0.4.327",
            {
                "omnimarket/__init__.py": b"\n",
                "omnimarket/nodes/__init__.py": b"\n",
                "omnimarket/nodes/node_onex_installer_render_compute/__init__.py": b"\n",
            },
        )
        fallback = self.root / "fallback"
        fallback_file = (
            fallback
            / "omnimarket/nodes/node_onex_installer_render_compute/runtime_onex_installer_render.py"
        )
        fallback_file.parent.mkdir(parents=True)
        fallback_file.write_text(
            "def main():\n    print('must-not-run')\n    return 0\n",
            encoding="utf-8",
        )
        import subprocess
        import sys

        shim = (
            "import sys; sys.path.append(sys.argv[2]); "
            f"exec({renderer._renderer_bootstrap_source()!r})"
        )
        ran = subprocess.run(
            [sys.executable, "-I", "-B", "-c", shim, str(market), str(fallback)],
            input=b"{}\n",
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert ran.returncode != 0
        assert b"does not contain renderer package/module" in ran.stderr
        assert b"must-not-run" not in ran.stdout

    def test_request_inherits_all_other_customer_config_values(self) -> None:
        with patch.object(
            renderer, "verify_wheels", return_value={"slim_version": "0.4.327"}
        ):
            result = renderer.load_apr_request(
                self.market, self.config, self.customer, self.slim
            )
        assert result["package"] == "omninode-apr"
        assert result["version"] == "0.4.327"
        assert result["launchers"] == ["onex"]
        for key in CUSTOMER_CONFIG.keys() - {"package", "version", "launchers"}:
            assert result[key] == CUSTOMER_CONFIG[key]

    def test_rejects_invalid_market_digest_before_render_or_output(self) -> None:
        self.market.write_bytes(b"market wheel fixture")
        output = self.root / "installer.sh"
        with pytest.raises(InstallerRenderError, match="SHA-256 mismatch"):
            renderer.render_installer(
                self.market,
                self.customer,
                self.slim,
                self.config,
                "0" * 64,
                output,
            )
        assert not output.exists()

    def test_rejects_customer_config_mismatch(self) -> None:
        self.market.write_bytes(b"market wheel fixture")
        bad_config = dict(CUSTOMER_CONFIG, version="9.9.9")
        self.config.write_text(json.dumps(bad_config), encoding="utf-8")
        with pytest.raises(InstallerRenderError, match="must match the input"):
            renderer.load_apr_request(
                self.market, self.config, self.customer, self.slim
            )

    def test_refuses_existing_output_without_replacing_bytes(self) -> None:
        self.market.write_bytes(b"market wheel fixture")
        output = self.root / "installer.sh"
        sentinel = b"keep this output"
        output.write_bytes(sentinel)
        with pytest.raises(InstallerRenderError, match="refusing to overwrite"):
            renderer.render_installer(
                self.market,
                self.customer,
                self.slim,
                self.config,
                hashlib.sha256(self.market.read_bytes()).hexdigest(),
                output,
            )
        assert output.read_bytes() == sentinel


if __name__ == "__main__":
    unittest.main()
