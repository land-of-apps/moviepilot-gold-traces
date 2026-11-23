"""
Directory monitor: the forced full scan and the snapshot reset.

Monitor.force_full_scan snapshots a directory and hands every file in it to the
transfer chain, existing files included. Monitor.reset_snapshot deletes the saved
baseline so the next poll starts over. At this revision nothing in the
application calls either method, so these tests call them directly.
"""
import pytest

from app.monitor import Monitor
from tests.test_monitor import (MOVIE_A, MOVIE_B, add_media_file, read_snapshot,
                                snapshot_file)


@pytest.fixture
def monitor(media_dirs):
    mon = Monitor()
    mon.init()
    snapshot_file().unlink(missing_ok=True)
    Monitor._cache.clear()
    yield mon
    mon.stop()
    snapshot_file().unlink(missing_ok=True)


def test_force_full_scan_hands_every_existing_file_to_transfer(monitor, media_dirs, transfer_boundary):
    download, _ = media_dirs
    first = add_media_file(download, MOVIE_A)
    second = add_media_file(download, MOVIE_B)

    assert monitor.force_full_scan(storage="local", mon_path=download) is True

    assert sorted(transfer_boundary.handled) == sorted([str(first), str(second)])
    assert sorted(t.fileitem.name for t in transfer_boundary.queued) == [MOVIE_A, MOVIE_B]
    saved = read_snapshot()
    assert saved["file_count"] == 2


def test_force_full_scan_with_one_failing_file(monitor, media_dirs, transfer_boundary):
    """Two files. Handling the first raises.

    What the method does at this revision: it logs the failure, goes on to the
    second file, reports success, and saves a snapshot that lists the failed
    file with the rest. A later poll compares against that snapshot, so the
    failed file is not handed over again.
    """
    download, _ = media_dirs
    broken = add_media_file(download, MOVIE_A)
    good = add_media_file(download, MOVIE_B)
    transfer_boundary.fail_on.add(MOVIE_A)

    result = monitor.force_full_scan(storage="local", mon_path=download)

    assert result is True
    assert sorted(transfer_boundary.handled) == sorted([str(broken), str(good)])
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_B]
    saved = read_snapshot()
    assert saved["file_count"] == 2
    assert str(broken) in saved["snapshot"], "the failed file is saved as part of the baseline"

    transfer_boundary.fail_on.clear()
    Monitor._cache.clear()
    monitor.polling_observer(storage="local", mon_path=download)
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_B], "the failed file is not retried"


def test_force_full_scan_of_unknown_storage_returns_false(monitor, media_dirs, transfer_boundary):
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)

    assert monitor.force_full_scan(storage="no-such-storage", mon_path=download) is False

    assert transfer_boundary.handled == []
    assert not snapshot_file("no-such-storage").exists()


def test_reset_snapshot_removes_the_saved_baseline(monitor, media_dirs, transfer_boundary):
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)
    monitor.polling_observer(storage="local", mon_path=download)
    assert snapshot_file().exists()

    assert monitor.reset_snapshot("local") is True
    assert not snapshot_file().exists()
    assert monitor.reset_snapshot("local") is True, "resetting when nothing is saved is not an error"

    # The next poll starts over: it builds a baseline and handles nothing.
    add_media_file(download, MOVIE_B)
    monitor.polling_observer(storage="local", mon_path=download)
    assert transfer_boundary.handled == []
    assert read_snapshot()["file_count"] == 2
