"""
Directory monitor: the polling scan for remote storages and the watchdog event
path for local storages.

The polling scan is scheduled for remote storages (cloud drives), whose clients
need credentials and the network. The snapshot code is shared by every storage
type, so these tests drive it with the local storage over a temporary directory
and call Monitor.polling_observer directly, the way the scheduler would.
"""
import json

import pytest
from watchdog.events import FileCreatedEvent

from app.core.config import settings
from app.monitor import Monitor, FileMonitorHandler

MOVIE_A = "First.Movie.2023.1080p.WEB-DL.mkv"
MOVIE_B = "Second.Movie.2024.1080p.WEB-DL.mkv"
MOVIE_C = "Third.Movie.2025.1080p.WEB-DL.mkv"


def snapshot_file(storage="local"):
    return settings.TEMP_PATH / "snapshots" / f"{storage}_snapshot.json"


def read_snapshot(storage="local"):
    with open(snapshot_file(storage), encoding="utf-8") as f:
        return json.load(f)


def add_media_file(directory, name, size=2048):
    path = directory / name
    path.write_bytes(b"\0" * size)
    return path


@pytest.fixture
def monitor(media_dirs):
    """The monitor singleton, re-initialised for the current directory config,
    with no saved snapshot and an empty de-duplication cache."""
    mon = Monitor()
    mon.init()
    snapshot_file().unlink(missing_ok=True)
    Monitor._cache.clear()
    yield mon
    mon.stop()
    snapshot_file().unlink(missing_ok=True)


def test_first_poll_builds_baseline_without_handling_existing_files(monitor, media_dirs, transfer_boundary):
    """No snapshot file yet: the first scan records what is there and hands
    nothing to the transfer chain."""
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)
    add_media_file(download, MOVIE_B)

    monitor.polling_observer(storage="local", mon_path=download)

    saved = read_snapshot()
    assert saved["file_count"] == 2
    assert {p.rsplit("/", 1)[-1] for p in saved["snapshot"]} == {MOVIE_A, MOVIE_B}
    assert transfer_boundary.handled == []


def test_second_poll_hands_new_file_to_transfer(monitor, media_dirs, transfer_boundary):
    """A file that appears after the baseline is handed to the transfer chain,
    which looks it up in the history tables and would queue it."""
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)
    monitor.polling_observer(storage="local", mon_path=download)
    assert transfer_boundary.handled == []

    new_file = add_media_file(download, MOVIE_B)
    monitor.polling_observer(storage="local", mon_path=download)

    assert transfer_boundary.handled == [str(new_file)]
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_B]
    saved = read_snapshot()
    assert saved["file_count"] == 2


def test_poll_with_unreadable_snapshot_file_rebuilds_baseline(monitor, media_dirs, transfer_boundary):
    """A zero byte snapshot file cannot be parsed. The scan treats it as no
    snapshot, rebuilds the baseline, and hands nothing to the transfer chain."""
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)
    snapshot_file().parent.mkdir(exist_ok=True)
    snapshot_file().write_bytes(b"")

    monitor.polling_observer(storage="local", mon_path=download)

    saved = read_snapshot()
    assert saved["file_count"] == 1
    assert transfer_boundary.handled == []


def test_file_arriving_in_directory_that_was_empty_at_baseline(monitor, media_dirs, transfer_boundary):
    """The first scan saw an empty directory. A file then arrives.

    A saved snapshot with no files is still a baseline, so the arriving file is
    compared against it and handed to the transfer chain.
    """
    download, _ = media_dirs
    monitor.polling_observer(storage="local", mon_path=download)
    assert read_snapshot()["file_count"] == 0

    new_file = add_media_file(download, MOVIE_A)
    monitor.polling_observer(storage="local", mon_path=download)

    assert read_snapshot()["file_count"] == 1
    assert transfer_boundary.handled == [str(new_file)]
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_A]


def test_poll_continues_after_one_file_fails(monitor, media_dirs, transfer_boundary):
    """Two files arrive. Handling the first raises. The scan logs it, goes on
    to the second, and still saves the new snapshot."""
    download, _ = media_dirs
    add_media_file(download, MOVIE_A)
    monitor.polling_observer(storage="local", mon_path=download)

    broken = add_media_file(download, MOVIE_B)
    good = add_media_file(download, MOVIE_C)
    transfer_boundary.fail_on.add(MOVIE_B)
    monitor.polling_observer(storage="local", mon_path=download)

    assert sorted(transfer_boundary.handled) == sorted([str(broken), str(good)])
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_C]
    saved = read_snapshot()
    assert saved["file_count"] == 3
    # The failed file is part of the saved baseline, so the next scan will not
    # see it as new.
    assert str(broken) in saved["snapshot"]


def test_idle_poll_then_new_file(monitor, media_dirs, transfer_boundary):
    """Four scans in a row, the way the scheduler runs them.

    1. First scan: one file, baseline built.
    2. A file arrives and its handling fails. It is not handed over again later.
    3. Nothing changed. The incremental snapshot skips the unchanged directory,
       finds no files, and that empty result is saved as the baseline.
    4. A third file arrives. The saved baseline is empty, so every file in the
       directory counts as new: the untouched first file, the file that failed
       before, and the new one are all handed to the transfer chain.
    """
    download, _ = media_dirs
    first = add_media_file(download, MOVIE_A)
    monitor.polling_observer(storage="local", mon_path=download)

    broken = add_media_file(download, MOVIE_B)
    transfer_boundary.fail_on.add(MOVIE_B)
    monitor.polling_observer(storage="local", mon_path=download)
    assert transfer_boundary.handled == [str(broken)]
    assert str(broken) in read_snapshot()["snapshot"]

    transfer_boundary.fail_on.clear()
    Monitor._cache.clear()
    monitor.polling_observer(storage="local", mon_path=download)
    assert transfer_boundary.handled == [str(broken)], "nothing new, nothing handed over"
    assert read_snapshot()["file_count"] == 0, "an idle scan saves an empty baseline"

    third = add_media_file(download, MOVIE_C)
    monitor.polling_observer(storage="local", mon_path=download)

    assert sorted(transfer_boundary.handled[1:]) == sorted([str(first), str(broken), str(third)])
    assert sorted(t.fileitem.name for t in transfer_boundary.queued) == [MOVIE_A, MOVIE_B, MOVIE_C]
    assert read_snapshot()["file_count"] == 3


def test_local_created_event_hands_file_to_transfer(monitor, media_dirs, transfer_boundary):
    """The local storage path: a watchdog "created" event reaches the same
    file handler as the polling scan."""
    download, _ = media_dirs
    created = add_media_file(download, MOVIE_A)

    handler = FileMonitorHandler(mon_path=download, callback=monitor)
    handler.on_created(FileCreatedEvent(str(created)))

    assert transfer_boundary.handled == [str(created)]
    assert [t.fileitem.name for t in transfer_boundary.queued] == [MOVIE_A]
