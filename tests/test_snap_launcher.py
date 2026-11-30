"""The snap's launcher (packaging/snap/chord-notepad.sh) and the folders the app then uses.

snapd points HOME at the snap's own folder (SNAP_USER_DATA) but passes the
session's XDG_CONFIG_HOME and XDG_DATA_HOME through, and the home plug can't
reach the real home's top-level hidden folders. GitHub's runners set
XDG_CONFIG_HOME=$HOME/.config, so the snap rebuild's first runs couldn't make
~/.config/chord-notepad, and any user who sets it would get the same. The
launcher drops such a value; everything else stays.

The launcher runs for real, over a fake $SNAP whose ``bin/python3`` prints
the folders ``AppDataService`` resolves with the environment it was given.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
LAUNCHER = REPO / "packaging" / "snap" / "chord-notepad.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the snap's launcher is sh")

#: What the fake python3 runs instead of the app.
REPORT = """
import json, os
from chordnotepad.services.appdata_service import AppDataService
a = AppDataService()
print(json.dumps({"config": str(a.get_config_dir()), "data": str(a.get_app_data_dir()),
                  **{k: os.environ.get(k) for k in
                     ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")}}))
"""


@pytest.fixture
def snap(tmp_path):
    """A fake $SNAP with the checkout's core, and the user's real home."""
    root = tmp_path / "snap-root"
    (root / "share" / "chord-notepad").mkdir(parents=True)
    (root / "share" / "chord-notepad" / "core").symlink_to(REPO / "core")
    python = root / "bin" / "python3"
    python.parent.mkdir()
    python.write_text(f"#!/bin/sh\nexec {sys.executable} -c '{REPORT}'\n", encoding="utf-8")
    python.chmod(0o755)
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    return root, home


def run_launcher(root, home, user_data=None, **xdg):
    """The launcher as ``snap run`` starts it; what the app would see."""
    user_data = user_data or home / "snap" / "chord-notepad" / "x1"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SNAP": str(root),
           "SNAP_REAL_HOME": str(home), "SNAP_USER_DATA": str(user_data),
           "SNAP_USER_COMMON": str(user_data.parent / "common"), "HOME": str(user_data),
           "PULSE_SERVER": "unix:/nonexistent", **{k: str(v) for k, v in xdg.items()}}
    result = subprocess.run(["sh", str(LAUNCHER)], env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_hidden_folders_of_the_real_home_give_way_to_the_snaps_own(snap):
    root, home = snap
    seen = run_launcher(root, home, XDG_CONFIG_HOME=home / ".config",
                        XDG_DATA_HOME=home / ".local" / "share", XDG_CACHE_HOME=home / ".cache")
    assert seen["XDG_CONFIG_HOME"] is None and seen["XDG_DATA_HOME"] is None
    assert seen["XDG_CACHE_HOME"] is None
    # Where every snap user without the variables has always had them.
    user_data = home / "snap" / "chord-notepad" / "x1"
    assert seen["config"] == str(user_data / ".config" / "chord-notepad")
    assert seen["data"] == str(user_data / ".local" / "share" / "chord-notepad")


def test_without_the_variables_nothing_changes(snap):
    root, home = snap
    seen = run_launcher(root, home)
    assert seen["XDG_CONFIG_HOME"] is None
    assert seen["config"] == str(home / "snap" / "chord-notepad" / "x1" / ".config" / "chord-notepad")


def test_a_folder_the_snap_can_reach_is_kept(snap):
    """A visible folder in the real home: the home plug writes it, so settings
    saved there stay where they are."""
    root, home = snap
    seen = run_launcher(root, home, XDG_CONFIG_HOME=home / "dotfiles" / ".config")
    assert seen["config"] == str(home / "dotfiles" / ".config" / "chord-notepad")


def test_snapds_own_hidden_layout_is_kept(snap):
    """snapd's experimental ~/.snap/data layout sets the variables itself,
    inside SNAP_USER_DATA (a hidden folder of the real home, but the snap's)."""
    root, home = snap
    user_data = home / ".snap" / "data" / "chord-notepad" / "x1"
    seen = run_launcher(root, home, user_data=user_data,
                        XDG_CONFIG_HOME=user_data / "xdg-config",
                        XDG_DATA_HOME=user_data / "xdg-data")
    assert seen["config"] == str(user_data / "xdg-config" / "chord-notepad")
    assert seen["data"] == str(user_data / "xdg-data" / "chord-notepad")
