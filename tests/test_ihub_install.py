"""packaging/ihub_windows.ps1: the exchange of the installed folder, with a small stand-in for the built program."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="a Windows script")


def run(source, home, *args):
    env = dict(os.environ, USERPROFILE=str(home), LOCALAPPDATA=str(home / "local"), IHUB_YALITILMIS="1")
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(source / "packaging" / "ihub_windows.ps1"), *args], env=env, capture_output=True, timeout=60)


def test_replace_keep_and_remove(tmp_path):
    source, home = tmp_path / "source", tmp_path / "home"
    built, target = source / "dist" / "iyiCAM", home / "Desktop" / "iyiCAM"
    (source / "packaging").mkdir(parents=True)
    shutil.copy(ROOT / "packaging" / "ihub_windows.ps1", source / "packaging")
    home.mkdir()

    assert run(source, home, "-SkipBuild").returncode == 1 and not target.exists()      # nothing was built
    built.mkdir(parents=True)
    (built / "iyicam-cli.exe").write_text("1")
    assert run(source, home, "-SkipBuild").returncode == 0
    (target / "left_over.txt").write_text("of the old version")
    (built / "iyicam-cli.exe").write_text("2")
    assert run(source, home, "-SkipBuild").returncode == 0
    assert [p.name for p in target.iterdir()] == ["iyicam-cli.exe"] and (target / "iyicam-cli.exe").read_text() == "2"

    # a failed build leaves the installed program alone
    (source / "packaging" / "build_windows.bat").write_text("@exit /b 3\r\n")
    assert run(source, home).returncode == 1 and (target / "iyicam-cli.exe").read_text() == "2"

    # a file held for a moment: the exchange waits for it
    (built / "iyicam-cli.exe").write_text("2b")
    held = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1]); print(flush=True); time.sleep(4)",
                             str(target / "iyicam-cli.exe")], stdout=subprocess.PIPE)
    held.stdout.readline()
    assert run(source, home, "-SkipBuild").returncode == 0 and (target / "iyicam-cli.exe").read_text() == "2b"
    held.communicate()

    # a file in use: the old program is complete again
    (built / "iyicam-cli.exe").write_text("3")
    with open(target / "iyicam-cli.exe"):
        r = run(source, home, "-SkipBuild")
    assert r.returncode == 1 and b"the old one is back" in r.stdout
    assert (target / "iyicam-cli.exe").read_text() == "2b"

    assert run(source, home, "-Uninstall").returncode == 0 and not target.exists()
    assert not [p for p in (home / "Desktop").iterdir()]
