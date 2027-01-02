"""A tree that does not load must never be read as passed."""

import json
import stat
import sys

import pytest

from omnimarket.nodes.node_install_load_probe_effect.handlers.handler_install_load_probe import (
    HandlerInstallLoadProbe,
)
from omnimarket.nodes.node_install_load_probe_effect.models import (
    EnumInstallLoadVerdict,
    ModelInstallLoadProbeRequest,
)


def _make_fake_executable(tmp_path, lines_to_print, exit_code=0):
    """Write a fake executable that prints *lines_to_print* then sleeps."""
    script = tmp_path / "fake_claude"
    parts = [f"#!{sys.executable}", "import sys, time"]
    for line in lines_to_print:
        parts.append(f"print({line!r}, flush=True)")
    if exit_code:
        parts.append(f"sys.exit({exit_code})")
    parts.append("time.sleep(30)")
    script.write_text("\n".join(parts) + "\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(script)


def _make_installed_tree(tmp_path):
    """Create .claude-plugin/plugin.json and skills/s/SKILL.md under tmp_path."""
    plugin_dir = tmp_path / ".claude-plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": "p", "version": "1.0.0"})
    )
    skill_dir = tmp_path / "skills" / "s"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("# Skill\n")
    return str(tmp_path)


def _make_record_file(tmp_path, install_path, version="1.0.0"):
    """Write installed_plugins.json and return its path."""
    record = tmp_path / "installed_plugins.json"
    record.write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "p@mkt": [
                        {
                            "scope": "user",
                            "installPath": install_path,
                            "version": version,
                        }
                    ]
                },
            }
        )
    )
    return str(record)


def _init_line(
    install_path, plugins=None, plugin_errors=None, slash_commands=None, version="9.9.9"
):
    """Build a JSON init line."""
    if plugins is None:
        plugins = [
            {
                "name": "p",
                "path": install_path,
                "source": "p@inline",
                "version": "1.0.0",
            },
            {"name": "cc-x", "path": "builtin", "source": "cc-x@builtin"},
        ]
    if slash_commands is None:
        slash_commands = ["p:s", "clear"]
    obj = {
        "type": "system",
        "subtype": "init",
        "claude_code_version": version,
        "plugins": plugins,
        "plugin_errors": plugin_errors,
        "slash_commands": slash_commands,
    }
    return json.dumps(obj)


def _make_request(install_path, installed_plugins, engine, timeout_s=30):
    return ModelInstallLoadProbeRequest(
        plugin="p@mkt",
        install_path=install_path,
        installed_plugins=installed_plugins,
        engine=engine,
        timeout_s=timeout_s,
    )


BUILTIN_ONLY = [{"name": "cc-x", "path": "builtin", "source": "cc-x@builtin"}]


class TestInstallLoadProbe:
    """Tests for HandlerInstallLoadProbe."""

    def test_good_init_and_record(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        exe = _make_fake_executable(tmp_path, [_init_line(install_path)])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.LOADED
        assert result.loaded_version == "1.0.0"
        assert result.installed_version == "1.0.0"
        assert result.listed_commands == 1
        assert result.status == "passed"

    def test_good_init_no_installed_plugins(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        exe = _make_fake_executable(tmp_path, [_init_line(install_path)])
        request = _make_request(install_path, "", exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.LOADED

    def test_plugin_errors_corrupt_manifest(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(
            install_path,
            plugins=BUILTIN_ONLY,
            plugin_errors=[
                {
                    "plugin": "inline[0]",
                    "type": "generic-error",
                    "message": "corrupt manifest",
                }
            ],
        )
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED
        assert "corrupt manifest" in result.load_errors[0]
        assert result.status == "failed"

    def test_plugin_errors_hook_load_failed(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(
            install_path,
            plugins=[
                {
                    "name": "p",
                    "path": install_path,
                    "source": "p@inline",
                    "version": "1.0.0",
                },
                {"name": "cc-x", "path": "builtin", "source": "cc-x@builtin"},
            ],
            plugin_errors=[
                {
                    "plugin": "tree@inline",
                    "type": "hook-load-failed",
                    "message": "Hook load failed",
                }
            ],
        )
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    def test_empty_tree_builtin_only_no_errors(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(install_path, plugins=BUILTIN_ONLY, plugin_errors=None)
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    def test_plugin_listed_with_another_path(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(
            install_path,
            plugins=[
                {
                    "name": "p",
                    "path": str(tmp_path / "other"),
                    "source": "p@inline",
                    "version": "1.0.0",
                },
                {"name": "cc-x", "path": "builtin", "source": "cc-x@builtin"},
            ],
        )
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    def test_plugin_listed_with_version_mismatch(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(
            install_path,
            plugins=[
                {
                    "name": "p",
                    "path": install_path,
                    "source": "p@inline",
                    "version": "0.9.0",
                },
                {"name": "cc-x", "path": "builtin", "source": "cc-x@builtin"},
            ],
        )
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    def test_no_slash_command_for_plugin(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(install_path, slash_commands=["clear"])
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    def test_builtin_error_only_with_good_listing(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        line = _init_line(
            install_path,
            plugin_errors=[{"plugin": "cc-x@builtin", "message": "x"}],
        )
        exe = _make_fake_executable(tmp_path, [line])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.LOADED

    def test_record_names_another_install_path(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, str(tmp_path / "other"))
        exe = _make_fake_executable(tmp_path, [_init_line(install_path)])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.NOT_LOADED

    @pytest.mark.parametrize("record_kind", ["missing", "not_json"])
    def test_record_missing_or_not_json(self, tmp_path, record_kind):
        install_path = _make_installed_tree(tmp_path)
        if record_kind == "missing":
            record_path = str(tmp_path / "nonexistent.json")
        else:
            record_path = str(tmp_path / "installed_plugins.json")
            with open(record_path, "w") as f:
                f.write("NOT JSON AT ALL")
        exe = _make_fake_executable(tmp_path, [_init_line(install_path)])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.UNREADABLE
        assert result.status == "failed"

    def test_no_init_line_exits_one(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        exe = _make_fake_executable(tmp_path, ["hello"], exit_code=1)
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.UNREADABLE

    def test_init_line_missing_plugins_key(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        bad_init = json.dumps(
            {"type": "system", "subtype": "init", "claude_code_version": "9.9.9"}
        )
        exe = _make_fake_executable(tmp_path, [bad_init])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.UNREADABLE

    def test_executable_does_not_exist(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        request = _make_request(
            install_path, record_path, str(tmp_path / "no_such_exe")
        )
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.UNREADABLE

    def test_non_json_and_non_init_before_good_init(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        record_path = _make_record_file(tmp_path, install_path)
        non_json = "this is not json"
        non_init = json.dumps({"type": "user", "subtype": "text", "data": "hi"})
        good = _init_line(install_path)
        exe = _make_fake_executable(tmp_path, [non_json, non_init, good])
        request = _make_request(install_path, record_path, exe)
        result = HandlerInstallLoadProbe().handle(request)
        assert result.verdict == EnumInstallLoadVerdict.LOADED

    def test_no_host_credential_reaches_the_engine(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "placeholder")
        install_path = _make_installed_tree(tmp_path)
        seen = tmp_path / "seen.json"
        script = tmp_path / "fake_claude"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"open({str(seen)!r}, 'w').write(json.dumps({{'env': sorted(os.environ), 'argv': sys.argv[1:]}}))\n"
            f"print({_init_line(install_path)!r}, flush=True)\n"
        )
        script.chmod(0o755)
        result = HandlerInstallLoadProbe().handle(
            _make_request(install_path, "", str(script))
        )
        assert result.verdict == EnumInstallLoadVerdict.LOADED
        got = json.loads(seen.read_text())
        assert "ANTHROPIC_API_KEY" not in got["env"]
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in got["env"]
        assert "ANTHROPIC_BASE_URL" in got["env"]
        assert got["argv"][got["argv"].index("--plugin-dir") + 1] == install_path

    def test_engine_that_never_answers_is_unreadable(self, tmp_path):
        install_path = _make_installed_tree(tmp_path)
        exe = _make_fake_executable(tmp_path, [])
        result = HandlerInstallLoadProbe().handle(
            _make_request(install_path, "", exe, timeout_s=1)
        )
        assert result.verdict == EnumInstallLoadVerdict.UNREADABLE
        assert result.status == "failed"
