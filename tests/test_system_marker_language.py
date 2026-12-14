"""English maintenance headers retain safe upgrade recognition for old installs."""

import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from machinepilot.plugins.smart_clean.src.tc import system


@pytest.mark.parametrize("marker", [
    "Administrator-installed fixed maintenance program",
    # Historical ownership data, not user-facing prose.
    "管理员安装的固定维护程序",
])
def test_copy_program_recognizes_both_owned_headers(monkeypatch, marker):
    target = Mock(spec=Path)
    target.exists.return_value = True
    target.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)
    target.read_text.return_value = marker
    monkeypatch.setattr(system, "TARGET", target)
    commands = []

    def record(argv):
        commands.append(argv)
        return {"returncode": 0, "output": ""}

    monkeypatch.setattr(system, "admin_command", record)
    system.copy_program()
    assert len(commands) == 2
    assert all(argv[:3] == ["/usr/bin/sudo", "-n", "/usr/bin/install"] for argv in commands)
    source = system.config.ROOT / "scripts" / "system-maintenance.py"
    assert "Administrator-installed fixed maintenance program" in source.read_text()


@pytest.mark.parametrize("uid, mode, marker", [
    (1, stat.S_IFREG | 0o644, "Administrator-installed fixed maintenance program"),
    (0, stat.S_IFREG | 0o664, "Administrator-installed fixed maintenance program"),
    (0, stat.S_IFLNK | 0o777, "Administrator-installed fixed maintenance program"),
    (0, stat.S_IFREG | 0o644, "Unrelated program"),
])
def test_header_translation_does_not_relax_target_checks(monkeypatch, uid, mode, marker):
    target = Mock(spec=Path)
    target.exists.return_value = True
    target.lstat.return_value = SimpleNamespace(st_mode=mode, st_uid=uid)
    target.read_text.return_value = marker
    monkeypatch.setattr(system, "TARGET", target)
    install = Mock()
    monkeypatch.setattr(system, "admin_command", install)
    with pytest.raises(RuntimeError):
        system.copy_program()
    install.assert_not_called()
