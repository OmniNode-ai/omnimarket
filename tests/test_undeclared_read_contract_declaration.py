# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A plain setting declared in the reading node's own contract.yaml passes the undeclared read check (OMN-26424).

Operator ruling 2026-12-02: overrides are held in the host register, so a default lives in the contract of the node that
reads it. An outside contributor's read (OMNIMARKET_APR_SETTINGS) must pass with no private overlay row. A secret-kind
declaration, a declaration under another node and an undeclared read stay refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelUndeclaredReadCheckRequest,
)
from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_UNREAD,
    main,
)

pytestmark = pytest.mark.unit

NODE = "src/omnimarket/nodes/node_apr_patch_compute"
READ_PATH = f"{NODE}/handlers/handler_apr.py"
SETTING = "OMNIMARKET_APR_SETTINGS"
PLAIN = {"name": SETTING, "kind": "string", "default": "apr.yaml"}


def diff(path: str, line: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -10,0 +10,1 @@ def f():\n+{line}\n"
    )


READ = f'    value = os.environ.get("{SETTING}", "apr.yaml")'


def judge(contracts: dict[str, object], path: str = READ_PATH):
    return HandlerUndeclaredReadCheck().handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=diff(path, READ),
            overlay_documents={},
            contract_documents=contracts,
        )
    )


@pytest.mark.parametrize("block", ["declared_settings", "settings"])
def test_a_read_declared_only_in_the_node_contract_passes(block: str) -> None:
    result = judge({NODE: {block: [PLAIN]}})
    assert len(result.reads) == 1  # positive control: the read is seen
    assert not result.refused
    assert result.rejected_declarations == ()


def test_an_undeclared_read_is_refused() -> None:
    result = judge({})
    assert len(result.reads) == 1
    assert result.refused


def test_a_secret_kind_declared_only_in_a_contract_is_refused() -> None:
    result = judge({NODE: {"declared_settings": [{**PLAIN, "kind": "secret"}]}})
    assert result.refused
    assert any("secret" in line for line in result.rejected_declarations)


@pytest.mark.parametrize(
    "entry",
    [{"name": SETTING, "default": "x"}, {"name": SETTING, "kind": "string"}],
)
def test_an_entry_missing_kind_or_default_declares_nothing(
    entry: dict[str, str],
) -> None:
    assert judge({NODE: {"declared_settings": [entry]}}).refused


def test_another_nodes_declaration_does_not_cover_the_read() -> None:
    other = "src/omnimarket/nodes/node_other_compute"
    assert judge({other: {"declared_settings": [PLAIN]}}).refused


def _write_contract(root: Path, block: dict[str, object]) -> Path:
    node = root / "node_apr_patch_compute"
    node.mkdir(parents=True)
    (node / "contract.yaml").write_text(yaml.safe_dump({"name": node.name, **block}))
    return root


def _run(tmp_path: Path, root: Path) -> int:
    change = tmp_path / "change.diff"
    change.write_text(diff(f"{root.as_posix()}/node_apr_patch_compute/h.py", READ))
    return main(["--diff-file", str(change), "--contracts-root", root.as_posix()])


def test_the_cli_passes_a_contract_declared_read_with_no_overlay_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    root = _write_contract(Path("src/nodes"), {"declared_settings": [PLAIN]})
    assert _run(tmp_path, root) == EXIT_OK


def test_the_cli_still_refuses_a_secret_kind_in_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    root = _write_contract(
        Path("src/nodes"), {"declared_settings": [{**PLAIN, "kind": "secret"}]}
    )
    assert _run(tmp_path, root) == EXIT_UNREAD
    assert "contract declaration ignored" in capsys.readouterr().err
