"""A file that another program reads just then (a virus scanner, a backup) is written all the same."""
import os
import threading

import pytest

from iyicam.core import paths


def test_a_file_held_for_a_moment_is_replaced(tmp_path):
    f = tmp_path / "job.icam"
    f.write_text("old")
    held = open(f, "rb")
    free = threading.Timer(0.3, held.close)
    free.start()
    paths.write_whole(f, "new")
    free.join()
    assert f.read_text() == "new" and [p.name for p in tmp_path.iterdir()] == ["job.icam"]


@pytest.mark.skipif(os.name != "nt", reason="elsewhere a file that is read can be replaced")
def test_a_file_held_for_good_is_an_error_and_stays_as_it_was(tmp_path):
    f = tmp_path / "job.icam"
    f.write_text("old")
    (tmp_path / "x.tmp").write_text("new")
    with open(f, "rb"), pytest.raises(PermissionError):
        paths.put_in_place(tmp_path / "x.tmp", f, patience=0.1)
    assert f.read_text() == "old"


def test_the_state_of_the_service_is_written_while_the_window_reads_it(tmp_path, monkeypatch):
    monkeypatch.setenv("IYICAM_HOME", str(tmp_path))
    from iyicam.share import svcrun
    svcrun.write_state("agent", "connecting")
    held = open(svcrun.state_path("agent"), "rb")
    free = threading.Timer(0.3, held.close)
    free.start()
    svcrun.write_state("agent", "connected")
    free.join()
    assert '"connected"' in svcrun.state_path("agent").read_text(encoding="utf-8")
