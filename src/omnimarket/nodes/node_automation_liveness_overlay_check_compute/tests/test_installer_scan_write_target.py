# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A write verb makes a file installer code only when its target is a unit-directory path (OMN-27155).

A host drift handler holds a tuple of unit directories it only reads and writes an unrelated brief
file; it installs nothing. Installers that write into a unit directory (cp, tee, a redirect, a path
variable assigned from the directory) and a clone sync whose unit table sits far from its writes
stay installer code.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_automation_liveness_overlay_check_compute.handlers.handler_automation_liveness_installer_scan import (
    classify_source,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_compute.models import (
    EnumAutomationLivenessSourceClass,
)

pytestmark = pytest.mark.unit

_READ_ONLY_DRIFT = """\
from pathlib import Path

_UNIT_DIRS = (
    Path("/etc/systemd/system"),
    Path("~/.config/systemd/user"),
    Path("~/Library/LaunchAgents"),
)


def scan(host):
    names = []
    for directory in _UNIT_DIRS:
        for entry in directory.expanduser().glob("*"):
            names.append(entry.read_bytes())
    brief = Path("/tmp/fix_lane_brief.md")
    brief.write_text("fix lane brief")
    return names
"""

_CLONE_SYNC = (
    'AGENTS = Path.home() / "Library/LaunchAgents"\n'
    + "UNITS = (\n"
    + "".join(f'    "ai.omninode.unit{i}",\n' for i in range(9))
    + ")\n"
    + "".join(f"# filler {i}\n" for i in range(137))
    + "def sync(src, name):\n"
    + "    shutil.copyfile(src, AGENTS / name)\n"
)

_INSTALLERS = {
    "cp": (
        "ops/setup.sh",
        '#!/bin/bash\ncp "$HERE/a.plist" "$HOME/Library/LaunchAgents/"\n',
    ),
    "tee": (
        "ops/setup.sh",
        "#!/bin/bash\ncat x | tee /etc/systemd/system/x.service\n",
    ),
    "redirect": (
        "ops/setup.sh",
        '#!/bin/bash\ncat x > "$HOME/Library/LaunchAgents/x.plist"\n',
    ),
    "python_variable": (
        "tools/install.py",
        'AGENTS = Path.home() / "Library/LaunchAgents"\n'
        '(AGENTS / "x.plist").write_text("x")\n',
    ),
    "shell_variable": (
        "ops/setup.sh",
        '#!/bin/bash\nDEST="$HOME/Library/LaunchAgents"\ncp a.plist "$DEST/"\n',
    ),
    "clone_sync": ("tools/sync.py", _CLONE_SYNC),
}


def test_reading_unit_directories_and_writing_an_unrelated_file_classifies_none() -> (
    None
):
    assert classify_source("reg", "tools/drift.py", _READ_ONLY_DRIFT) is None


@pytest.mark.parametrize("case", sorted(_INSTALLERS))
def test_writing_into_a_unit_directory_stays_installer_code(case: str) -> None:
    path, text = _INSTALLERS[case]

    found = classify_source("reg", path, text)

    assert found is not None
    assert found.source_class == EnumAutomationLivenessSourceClass.INSTALLER_CODE


_READERS = {
    "local_name_of_another_function": (
        "handlers/sweep.py",
        "def unit_files(home, label):\n"
        '    units = home / ".config/systemd/user"\n'
        '    return (units / f"{label}.timer").is_file()\n'
        "\n"
        "\n"
        "def record(root, units):\n"
        '    path = root / str(units.get("state"))\n'
        '    path.write_text("{}")\n',
    ),
    "drop_in_directory_of_a_unit": (
        "ops/report.sh",
        "#!/bin/bash\n"
        'sed -n 1p "$HOME/.config/systemd/user/x.service.d/20-census.conf"\n'
        'printf "%s" y > "$STATE_FILE"\n',
    ),
}


@pytest.mark.parametrize("case", sorted(_READERS))
def test_reading_a_unit_path_and_writing_elsewhere_classifies_none(case: str) -> None:
    path, text = _READERS[case]

    assert classify_source("reg", path, text) is None


def test_a_unit_directory_held_on_self_is_seen_by_another_method() -> None:
    text = (
        "class Adapter:\n"
        "    def __init__(self, home):\n"
        '        self.unit_dir = home / ".config/systemd/user"\n'
        "\n"
        "    def install(self):\n"
        '        (self.unit_dir / "x.timer").write_text("[Timer]")\n'
    )

    found = classify_source("reg", "handlers/adapter.py", text)

    assert found is not None
    assert found.source_class == EnumAutomationLivenessSourceClass.INSTALLER_CODE
