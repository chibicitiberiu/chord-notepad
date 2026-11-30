"""Tests for AppDataService directory resolution."""

import sys
from pathlib import Path

import pytest

from chordnotepad.services.appdata_service import AppDataService

linux_only = pytest.mark.skipif(
    sys.platform in ("win32", "darwin"), reason="XDG paths apply on Linux only"
)


@linux_only
def test_xdg_variables_are_honoured(monkeypatch, tmp_path):
    # Flatpak points these at ~/.var/app/<id>/...; the home folder itself is
    # not writable from the sandbox.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    service = AppDataService()
    assert service.get_config_dir() == tmp_path / "config" / "chord-notepad"
    assert service.get_app_data_dir() == tmp_path / "data" / "chord-notepad"
    assert service.get_logs_dir() == tmp_path / "data" / "chord-notepad" / "logs"


@linux_only
@pytest.mark.parametrize("value", ["", "relative/path"])
def test_unset_or_relative_xdg_falls_back_to_home(monkeypatch, value):
    monkeypatch.setenv("XDG_CONFIG_HOME", value)
    monkeypatch.setenv("XDG_DATA_HOME", value)
    service = AppDataService()
    assert service.get_config_dir() == Path.home() / ".config" / "chord-notepad"
    assert service.get_app_data_dir() == Path.home() / ".local" / "share" / "chord-notepad"


def test_ios_needs_a_root_from_the_host_and_never_uses_xdg(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "ios")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    with pytest.raises(ValueError, match="Application Support"):
        AppDataService()
    service = AppDataService(root=tmp_path / "Application Support")
    assert service.get_app_data_dir() == tmp_path / "Application Support" / "data" / "chord-notepad"
    assert service.get_config_dir() == tmp_path / "Application Support" / "config" / "chord-notepad"


# -- folders that can't be created ---------------------------------------------------
# A file where a folder should be can't be made a folder on any OS, even as
# root, as the snap's ~/.config couldn't be (tests/qt/test_qt_launch.py
# starts the whole app on a read-only one).


def test_a_config_folder_that_cant_be_created_is_reported_not_raised(tmp_path):
    (tmp_path / "config").write_text("in the way")
    service = AppDataService(root=tmp_path)
    [(folder, error)] = service.ensure_directories_exist()
    assert folder == tmp_path / "config" / "chord-notepad"
    assert isinstance(error, OSError)
    assert service.not_created == [(folder, error)]
    # The others are still made; the settings notice names the config folder.
    assert service.get_logs_dir().is_dir() and service.get_cache_dir().is_dir()
    assert service.data_folder_problem() is None


def test_a_data_folder_that_cant_be_created_is_the_data_folder_problem(tmp_path):
    (tmp_path / "data").write_text("in the way")
    service = AppDataService(root=tmp_path)
    failed = [folder for folder, _ in service.ensure_directories_exist()]
    data = tmp_path / "data" / "chord-notepad"
    assert failed == [data, data / "logs", data / "cache"]
    assert service.get_config_dir().is_dir()
    folder, error = service.data_folder_problem()
    assert folder == data and isinstance(error, OSError)


def test_one_folder_for_both_is_only_the_settings_notices(monkeypatch, tmp_path):
    """Windows and macOS keep config and data in one folder: if it can't be
    made, the settings notice names it and no data folder notice repeats it."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Library").write_text("in the way")
    service = AppDataService()
    assert service.get_config_dir() == service.get_app_data_dir()
    assert len(service.ensure_directories_exist()) == 4
    assert service.data_folder_problem() is None


def test_nothing_is_unwritable_when_every_folder_is_made(tmp_path):
    service = AppDataService(root=tmp_path)
    assert service.ensure_directories_exist() == []
    assert service.data_folder_problem() is None
