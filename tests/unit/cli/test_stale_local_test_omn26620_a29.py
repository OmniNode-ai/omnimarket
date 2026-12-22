# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 29, AC182 and AC183: ``onex models list`` shows a Local
Provider's last test only for a model it still has.

Seen 2026-12-22: the list showed a failed test of a model that had been replaced,
under the same backend id, by one nobody had tested.

Failure modes:
  S1  the old model's failure is shown against the model that replaced it.
  S2  the old model's pass is, so a model nobody tested reads as working.
  S3  a real failure of a model still set up is hidden.
  S4  another model's own test is hidden with the stale one.
  S5  a removed server's test is shown for the same model on another server.
  S6  with the first model replaced, one model's pass hides another's failure.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _B,
    _HANDLER,
    _backends,
    _models,
    _Pinned,
    _test_local,
    _two_models,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import (
    _OpenAICompatible,
    _serve,
    server,
)

pytestmark = pytest.mark.unit

__all__ = ["server", "state"]

_NEW = "replacement-model-30b"
_THIRD = "third-model-8b"


class _PinnedOnItsServer(_Pinned):
    """Its receipt names the server that answered, as a real run's does."""

    def __call__(self, backend_id: str) -> tuple[int, str, str]:
        code, out, err = super().__call__(backend_id)
        if code == 0:
            path = Path(err.split()[-1])
            receipt = json.loads(path.read_text("utf-8"))
            receipt["endpoint"] = next(
                b["endpoint_url"]
                for b in _backends(self.state)
                if b["backend_id"] == backend_id
            )
            path.write_text(json.dumps(receipt), encoding="utf-8")
        return code, out, err


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Path) -> _Pinned:
    fake = _PinnedOnItsServer(tmp_path, state)
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", fake)
    return fake


@pytest.fixture
def other_server() -> Iterator[str]:
    yield from _serve(_OpenAICompatible)


def _replace(state: Path, old: str, new: str) -> None:
    """Another model under the same backend id, as an edited settings file has it."""
    path = state / "bifrost_overrides.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    for backend in data["backends"]:
        if backend["model_name"] == old:
            backend["model_name"] = new
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _listed() -> str:
    """The Local Provider's lines of ``onex models list``."""
    shown = _models("list")
    assert shown.exit_code == 0, shown.output
    lines = shown.output.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Local"))
    more = []
    for line in lines[first + 1 :]:
        if not line.startswith("  "):
            break
        more.append(line)
    return "\n".join([lines[first], *more])


@pytest.mark.parametrize("failing", [("local-url",), ()], ids=["failed", "passed"])
def test_ac182_a_test_of_a_replaced_model_is_not_shown(
    server: str, pinned: _Pinned, state: Path, failing: tuple[str, ...]
) -> None:
    """S1, S2."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _test_local(pinned, *failing)
    assert ("FAILED" if failing else "last test passed") in _listed()
    _replace(state, _A, _NEW)
    shown = _listed()
    assert _A not in shown, shown
    assert "FAILED" not in shown, shown
    assert "passed" not in shown, shown
    assert "set up, not tested yet" in shown, shown
    assert _NEW in shown, shown
    assert "onex models test local" in shown, shown


def test_ac183_a_failed_test_of_a_model_still_set_up_is_shown(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S3."""
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    _test_local(pinned, "local-url")
    shown = _listed()
    assert "last test FAILED" in shown, shown
    assert f"on {_A}" in shown, shown
    assert "onex models test local" in shown, shown


def test_ac182_the_other_models_own_test_still_shows(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S4."""
    _two_models(server)
    _test_local(pinned, "local-url")
    _replace(state, _A, _NEW)
    shown = _listed()
    assert _A not in shown, shown
    assert "last test passed" in shown, shown
    assert f"({_B})" in shown, shown


def test_ac182_a_removed_servers_test_is_not_shown_for_another_server(
    server: str, other_server: str, pinned: _Pinned, state: Path
) -> None:
    """S5."""
    for url in (server, other_server):
        added = _models("add", "local", "--url", url, "--model", _A)
        assert added.exit_code == 0, added.output
    _test_local(pinned, "local-url")
    assert "last test FAILED" in _listed()
    removed = _models("remove", "local", "--model", _A, "--url", server)
    assert removed.exit_code == 0, removed.output
    shown = _listed()
    assert "FAILED" not in shown, shown
    assert "last test passed" in shown, shown  # the other server's own test


def test_ac182_a_failure_is_shown_before_another_models_pass(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """S6."""
    _two_models(server)
    added = _models("add", "local", "--url", server, "--model", _THIRD)
    assert added.exit_code == 0, added.output
    rows = yaml.safe_load((state / "bifrost_overrides.yaml").read_text("utf-8"))
    ids = {b["model_name"]: b["backend_id"] for b in rows["backends"]}
    _test_local(pinned, ids[_THIRD])
    _replace(state, _A, _NEW)
    shown = _listed()
    assert "last test FAILED" in shown, shown
    assert f"on {_THIRD}" in shown, shown
