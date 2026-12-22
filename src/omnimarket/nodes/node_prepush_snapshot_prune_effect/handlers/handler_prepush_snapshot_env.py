# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One dependency environment per uv.lock and interpreter (OMN-26925).

``<entry>/venv`` links to ``<cache>/envs/<lock>-<abi>-<platform>`` and the commit's
own project is installed in ``<entry>/site``. The shared environment adds that
directory from the ``venv`` link it was started through, so the already installed
pre-push hook runs it and the manifest and its policy are unchanged.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Final

from omnimarket.nodes.node_prepush_snapshot_prune_effect.env_layout import (
    ENVS_DIR,
    env_lock,
)
from omnimarket.nodes.node_prepush_snapshot_prune_effect.models.model_prepush_snapshot_env_request import (
    ModelPrepushSnapshotEnvRequest,
)
from omnimarket.nodes.node_prepush_snapshot_prune_effect.models.model_prepush_snapshot_env_result import (
    ModelPrepushSnapshotEnvResult,
)

_COMPLETE: Final[str] = ".onex-env-complete"
# sys.prefix keeps the entry's symlink path, so its parent is the cache entry.
_ACTIVATE: Final[str] = (
    "import os, site, sys; "
    "site.addsitedir(os.path.join(os.path.dirname(sys.prefix), 'site'))\n"
)
_DROPPED: Final[tuple[str, ...]] = (
    "PYTHONPATH",
    "PYTHONHOME",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV",
    "UV_NO_SYNC",
    "UV_PROJECT_ENVIRONMENT",
)


def _run(command: list[str], cwd: Path, *assign: str) -> str:
    unset = [part for name in _DROPPED for part in ("-u", name)]
    result = subprocess.run(
        ["env", *unset, "UV_OFFLINE=1", *assign, *command],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[:500])
    return result.stdout.strip()


class HandlerPrepushSnapshotEnv:
    def handle(
        self, request: ModelPrepushSnapshotEnvRequest
    ) -> ModelPrepushSnapshotEnvResult:
        try:
            return self._prepare(Path(request.tree), Path(request.entry), uv=request.uv)
        except (OSError, RuntimeError) as exc:
            return ModelPrepushSnapshotEnvResult(error=str(exc))

    def _prepare(
        self, tree: Path, entry: Path, *, uv: str
    ) -> ModelPrepushSnapshotEnvResult:
        python = _run([uv, "python", "find"], tree)
        identity = _run(
            [
                python,
                "-c",
                "import sys,sysconfig; print(f'{sys.implementation.cache_tag}-{sysconfig.get_platform()}')",
            ],
            tree,
        )
        key = (
            f"{hashlib.sha256((tree / 'uv.lock').read_bytes()).hexdigest()}-{identity}"
        )
        env_dir = entry.parent.resolve() / ENVS_DIR / key
        env_dir.parent.mkdir(parents=True, exist_ok=True)
        # Linked before the build, so a concurrent prune sees the environment in use.
        (entry / "venv").symlink_to(Path("..") / ENVS_DIR / key)
        built = False
        with env_lock(env_dir):
            python_path = env_dir / "bin/python"
            if not ((env_dir / _COMPLETE).is_file() and python_path.is_file()):
                shutil.rmtree(env_dir, ignore_errors=True)
                _run(
                    [
                        *(uv, "sync", "--frozen", "--offline", "--no-install-project"),
                        *("--python", python, "--project", str(tree)),
                    ],
                    tree,
                    f"UV_PROJECT_ENVIRONMENT={env_dir}",
                )
                if not python_path.is_file():
                    raise RuntimeError("offline preparation produced no interpreter")
                purelib = _run(
                    [
                        str(python_path),
                        "-c",
                        "import sysconfig; print(sysconfig.get_path('purelib'))",
                    ],
                    tree,
                )
                (Path(purelib) / "_onex_snapshot_site.pth").write_text(
                    _ACTIVATE, encoding="utf-8"
                )
                (env_dir / _COMPLETE).touch()
                built = True
        _run(
            [
                *(uv, "pip", "install", "--offline", "--no-deps"),
                *("--python", str(env_dir / "bin/python")),
                *("--target", str(entry / "site"), str(tree)),
            ],
            tree,
        )
        return ModelPrepushSnapshotEnvResult(env_dir=str(env_dir), built=built)
