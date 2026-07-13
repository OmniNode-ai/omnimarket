# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deterministic emission renderers for the codegen factory (tier-4a / G4).

Pure, side-effect-free renderers that turn a ``ModelCodegenSpec`` into the extra
package artifacts a *loadable, registerable, tested* node needs — beyond the raw
``handler.py`` / ``contract.yaml`` / ``metadata.yaml`` the factory already emits:

* ``__init__.py`` — imports the generated handler class so the package is
  importable (``from .handler import <NodeName>``).
* ``.onex-node-registration.toml`` — a package-INTERNAL fragment carrying the
  exact ``[project.entry-points."onex.nodes"]`` line. The factory NEVER writes a
  repo-root ``pyproject.toml`` (the clean ``target_root`` contract is
  load-bearing); a thin downstream apply-step patches ``pyproject`` from this
  fragment.
* the loadability test source (``render_loadability_test``) — a self-contained
  pytest module that imports the emitted ``__init__`` and asserts the handler
  class + the registration fragment. It proves LOADABILITY only (receipt-bound):
  it goes RED if ``__init__`` (or the handler it imports) fails to import — it is
  not a green-on-absence structural stub.

These live in the shared ``omnimarket.codegen`` package (not any node's private
package): tier-4 composes downstream nodes over the bus and imports none of them.
The loadability-test renderer is the canonical template the test-generation hop
(``codegen-test-generate.v1`` -> ``codegen-test-generated.v1``) renders with.
"""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

from omnimarket.codegen.models import ModelCodegenSpec

# The relative path (inside target_root) of the emitted loadability test. Kept as
# a module constant so the orchestrator, the emission renderers, and the tests
# all agree on the one location without re-deriving it.
LOADABILITY_TEST_SUFFIX = "_loadable.py"


def module_stem(node_name: str) -> str:
    """Convert a PascalCase node class name to a snake_case module stem.

    ``NodeGreeterCompute`` -> ``node_greeter_compute``.
    """
    chars: list[str] = []
    for index, char in enumerate(node_name):
        if char.isupper() and index > 0:
            chars.append("_")
        chars.append(char.lower())
    return "".join(chars)


def loadability_test_relative_path(spec: ModelCodegenSpec) -> str:
    """The relative path (inside the package) of the emitted loadability test."""
    return f"test_{module_stem(spec.node_name)}{LOADABILITY_TEST_SUFFIX}"


def _import_path(spec: ModelCodegenSpec) -> str:
    """Derive the dotted package import path for the entry-point value.

    Follows the omnimarket repo convention where an ``onex.nodes`` entry-point
    value is the package's dotted path (e.g. ``omnimarket.nodes.node_x``). We
    derive it from ``target_root`` by taking the path components AFTER the last
    ``src`` segment; when there is no ``src`` marker (e.g. a synthetic build dir)
    we fall back to the leaf directory name, which by convention equals the
    module stem. The downstream apply-step — which knows the destination repo —
    is the authority for the final pyproject placement and may normalize the
    prefix.
    """
    stem = module_stem(spec.node_name)
    raw = spec.target_root.strip()
    if not raw:
        return stem
    # Accept both POSIX and Windows separators deterministically regardless of
    # the host the factory runs on (the target_root is data, not a live path).
    pure = PureWindowsPath(raw) if "\\" in raw else PurePosixPath(raw)
    parts = [part for part in pure.parts if part not in ("", "/", "\\")]
    if not parts:
        return stem
    if "src" in parts:
        after_src = parts[len(parts) - 1 - parts[::-1].index("src") + 1 :]
        if after_src:
            return ".".join(after_src)
    return parts[-1]


def render_init_py(spec: ModelCodegenSpec) -> str:
    """Render an ``__init__.py`` that re-exports the generated handler class.

    The generated ``handler.py`` defines a class named ``spec.node_name`` (the
    validator seam enforces this), so ``from .handler import <NodeName>`` makes
    the package importable and exposes the handler off the package root.
    """
    return (
        "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n"
        "# SPDX-License-Identifier: MIT\n"
        f'"""AUTO-GENERATED package init for {spec.node_name}.\n'
        "\n"
        "DO NOT EDIT — regenerate via the codegen factory.\n"
        '"""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        f"from .handler import {spec.node_name}\n"
        "\n"
        f'__all__ = ["{spec.node_name}"]\n'
    )


def render_registration_toml(spec: ModelCodegenSpec) -> str:
    """Render the package-internal ``onex.nodes`` entry-point fragment.

    OPTION 1: the exact ``[project.entry-points."onex.nodes"]`` line, emitted
    INSIDE the package. The factory does not touch any repo-root ``pyproject``.
    """
    stem = module_stem(spec.node_name)
    import_path = _import_path(spec)
    return (
        f"# AUTO-GENERATED onex.nodes registration fragment for {spec.node_name}.\n"
        "# DO NOT EDIT. A downstream apply-step patches the destination\n"
        '# pyproject.toml [project.entry-points."onex.nodes"] table from this line.\n'
        '[project.entry-points."onex.nodes"]\n'
        f'{stem} = "{import_path}"\n'
    )


def render_loadability_test(spec: ModelCodegenSpec) -> str:
    """Render a self-contained pytest module proving the package is LOADABLE.

    The test lives at the package root (next to ``__init__.py``). It loads the
    package via ``importlib`` with ``submodule_search_locations`` set to its own
    directory, so the relative ``from .handler import <NodeName>`` inside
    ``__init__`` resolves. It goes RED if the import fails (EXISTS-but-WRONG),
    and separately asserts the ``onex.nodes`` registration fragment. It proves
    LOADABILITY only — no behavioral assertion (that would be replay-proven).
    """
    stem = module_stem(spec.node_name)
    node_name = spec.node_name
    module_alias = f"_generated_{stem}_loadable"
    return f'''\
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AUTO-GENERATED loadability test for {node_name}.

DO NOT EDIT — regenerate via the codegen factory. Proves the generated package
imports cleanly and exposes its handler class + onex.nodes registration
fragment. Loadability only; runtime behavior is proven elsewhere.
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path


def _load_package():
    pkg_dir = Path(__file__).resolve().parent
    init_path = pkg_dir / "__init__.py"
    assert init_path.is_file(), "generated package is missing __init__.py"
    spec = importlib.util.spec_from_file_location(
        "{module_alias}",
        init_path,
        submodule_search_locations=[str(pkg_dir)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["{module_alias}"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop("{module_alias}", None)
    return module


def test_generated_package_imports_cleanly() -> None:
    module = _load_package()
    assert hasattr(module, "{node_name}"), (
        "generated __init__ must export the handler class {node_name}"
    )


def test_registration_fragment_declares_entry_point() -> None:
    pkg_dir = Path(__file__).resolve().parent
    fragment = pkg_dir / ".onex-node-registration.toml"
    assert fragment.is_file(), "generated package missing .onex-node-registration.toml"
    data = tomllib.loads(fragment.read_text(encoding="utf-8"))
    entry_points = data["project"]["entry-points"]["onex.nodes"]
    assert "{stem}" in entry_points, "registration fragment missing the node entry-point"
    assert entry_points["{stem}"], "registration entry-point value must be non-empty"
'''


__all__ = [
    "LOADABILITY_TEST_SUFFIX",
    "loadability_test_relative_path",
    "module_stem",
    "render_init_py",
    "render_loadability_test",
    "render_registration_toml",
]
