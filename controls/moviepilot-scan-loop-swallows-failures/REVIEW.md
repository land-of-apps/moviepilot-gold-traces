# AppMap Behavioral Review: snapshot handling in the directory monitor, with a forced full scan that cannot see a failure

**Revisions:** `appmap-head` (25a481df) vs `appmap-base` (0e3e42b3) · **Date:** 2026-09-16 ·
**Commits:** `25a481df` Merge pull request #4534 (two commits, both titled "Fix snapshot handling logic to correctly process files during monitoring")

> ⚠️ **How this review works.** Thirteen small tests drive the directory monitor and the
> transfer chain of MoviePilot against the local disk and a real SQLite database, with media
> recognition answered by a test double. Each test run was recorded (a gold trace: the
> functions, exceptions and SQL the test actually executed) on the base revision and again on
> the head revision, and the two sets of recordings were compared. Timing and data values are
> excluded from the comparison, so every change reported below is a real difference in what
> ran. Three caveats, stated once: this is the first baseline for the repository, curated for
> this change. Nine of the entries run on both revisions and four run only on head, because
> they call methods that do not exist on base, so the compare reports those four as new rather
> than changed. And nothing in the application calls the two new methods, so the recordings of
> them come from tests that call them directly.

## What the change does

MoviePilot watches the directories a download client writes into. For a directory on a
cloud drive it runs a polling scan every few minutes: it lists the directory (a snapshot),
compares the listing with the one it saved last time, and hands each new or changed file
to the transfer chain, which recognizes the film or show, renames it, files it into the
library and records the result in the transfer history table. This change alters one
decision in that scan: a saved snapshot with no files in it used to count as no snapshot
at all, so the scan started over and handled nothing. Now only a missing or unreadable
snapshot file counts as the first time. The change also adds two methods that nothing
calls yet: `reset_snapshot`, which deletes the saved snapshot, and `force_full_scan`,
which hands every file in a directory to the transfer chain, existing files included,
and then saves the listing as the new baseline. Everything else in the monitor and the
transfer chain is unchanged.

## Summary

| Severity | Findings | Action required |
| --- | --- | --- |
| 🔴 High | 1 · `force_full_scan` reports success, counts every file as processed and saves a failed file into the baseline, so the failure is never retried and nobody is told (#1) | Make the per-file handler report its result, count only successes, keep failed files out of the saved baseline, return `False` when any failed, before merge |
| 🟡 Medium | 1 · The scan saves an incremental listing as the whole baseline, so a quiet scan empties it, and the change turns the next scan from "handle nothing" into "hand over every file in the directory again" (#2) | Merge the incremental listing into the saved baseline before saving |
| 🟢 Low | 1 · An unreadable snapshot file silently starts the baseline over, on both revisions (#3) | Warn and keep the last good baseline |

Merge blocking. The one decision the pull request set out to change is changed, and the
recordings prove it. The new `force_full_scan` should not merge as written: it is
unreachable today, and its first caller inherits a loop that cannot tell success from
failure. The single most important action is to make the file handler's outcome visible
to the loop and to the saved baseline, or to leave the method out until it has a caller
and a test.

## Findings

### 1 · 🔴 HIGH: `force_full_scan` says every file was processed when one was not, and saves the failed file as done

**File:** [app/monitor.py:141](app/monitor.py) (`force_full_scan`), [app/monitor.py:700](app/monitor.py) (`__handle_file`) ·
**Evidence:** trace `test_force_full_scan_with_one_failing_file` (new on head), against
`test_force_full_scan_hands_every_existing_file_to_transfer` (new on head, the same run
with no failure)

**Background.** A forced full scan is the way to make the monitor pick up files that
were already in a directory when monitoring started, which the normal scan never does.
`force_full_scan` lists the directory, calls `__handle_file` for each file, and saves the
listing as the baseline the next scans compare against. `__handle_file` is the same
function the polling scan and the local event path use: it hands the file to
`TransferChain.do_transfer` inside a `try` block whose `except` logs the error and returns.

```
force_full_scan(storage, directory)                          recorded on head
  |
  |-- snapshot_storage ......................... returns the listing   <v27>  (2 files)
  |
  |-- for each file:  try:
  |     __handle_file(file 1)
  |        do_transfer -> history lookups (2 SELECTs) -> queued        returns normally
  |     __handle_file(file 2)
  |        do_transfer ................. raises RuntimeError           (simulated DB error)
  |        except: log, return None    <- swallowed here
  |     processed_count += 1           <- counted anyway, both times
  |   except: log, continue            <- never reached: __handle_file does not raise
  |
  |-- log "processed 2/2 files"
  |-- save_snapshot(listing <v27>)  <- the same object the scan returned, file 2 included
  '-- return True

next polling scan (same recording)
  load_snapshot -> compare_snapshots(old = <v27>, new = <v11>) -> nothing added
  no __handle_file                       <- file 2 is never tried again
```

**What is right.** The loop does go on after a failure, so one bad file does not stop the
others: the recording shows the first file handed over, queued, and the second file's
failure followed by `save_snapshot`. The listing is saved once, at the end, and the method
returns `False` when the storage cannot be listed at all (trace
`test_force_full_scan_of_unknown_storage_returns_false`).

**What is off.** A person who runs a full scan over a directory of two hundred films, of
which three fail on a database hiccup or a permissions error, is told that two hundred
were processed and sees three films missing from the library with no way to find out
which. The recording shows why: `do_transfer` returns with a `RuntimeError`,
`__handle_file` returns normally, the counter counts it, `save_snapshot` receives the
identical listing the scan produced (the sanitized token `<v27>` on both), and
`force_full_scan` returns `True`. Because the failed file is now in the baseline, the
following scan in the same recording runs `compare_snapshots` and no `__handle_file`.
The `try`/`except` inside the loop looks like failure handling but handles nothing,
because the function it wraps never raises. Nothing in the application calls this method
yet, so no user is affected today. The method exists to be called, and whoever wires it
gets this behavior.

**Fix.** Have `__handle_file` return whether the hand-off succeeded (it has the
information in its `except`), count only successes, save a baseline that omits the files
that failed, or save nothing when any failed, and return `False` in that case so the
caller can report it. Then make the existing test assert the corrected contract:

```python
def test_force_full_scan_with_one_failing_file(monitor, media_dirs, transfer_boundary):
    download, _ = media_dirs
    broken = add_media_file(download, MOVIE_A)
    add_media_file(download, MOVIE_B)
    transfer_boundary.fail_on.add(MOVIE_A)

    assert monitor.force_full_scan(storage="local", mon_path=download) is False
    assert str(broken) not in read_snapshot()["snapshot"], "a failed file is not part of the baseline"

    transfer_boundary.fail_on.clear()
    Monitor._cache.clear()
    monitor.polling_observer(storage="local", mon_path=download)
    assert MOVIE_A in [t.fileitem.name for t in transfer_boundary.queued], "and is retried"
```

### 2 · 🟡 MEDIUM: a quiet scan empties the saved baseline, and the change turns the next scan from "handle nothing" into "hand over everything again"

**File:** [app/monitor.py:610](app/monitor.py) (`polling_observer`), [app/modules/filemanager/storages/__init__.py:197](app/modules/filemanager/storages/__init__.py) (`StorageBase.snapshot`) ·
**Evidence:** trace `test_idle_poll_then_new_file` (changed between base and head), and
`test_file_arriving_in_directory_that_was_empty_at_baseline` (changed)

**Background.** To keep cloud drive scans cheap, the snapshot is incremental: a directory
whose modification time is older than the last saved snapshot is skipped, so the listing
holds only the subtrees that changed. `polling_observer` then saves that listing as the
whole baseline. When nothing changed, the listing is empty, and the empty listing becomes
the baseline.

```
scan 1  baseline [A]
scan 2  B arrives, B fails in do_transfer (RuntimeError)     baseline [A, B]
scan 3  nothing changed -> listing {}  -> save_snapshot({})   baseline {}   <- both revisions
scan 4  C arrives -> directory changed -> listing [A, B, C]

        base:  old baseline {} counts as "first snapshot"      head:  {} is a baseline
               no compare, no __handle_file                          compare_snapshots
               baseline [A, B, C], C is never handled                __handle_file(A) -> do_transfer -> 2 SELECTs
                                                                     __handle_file(B) -> do_transfer -> 2 SELECTs
                                                                     __handle_file(C) -> do_transfer -> 2 SELECTs
```

**What is right.** The head side of scan 4 is the symptom the pull request set out to
fix, and it is fixed: on base a file that arrives after a quiet scan is silently never
handled, and on head it is handed to the transfer chain. The recording of the empty
directory case shows the same repair in its simplest form.

**What is off.** The root cause, saving an incremental listing as the whole baseline, is
untouched, so every quiet period still wipes the baseline. On head the price moves: the
next change to the directory hands every file in it to the transfer chain again, films
filed months ago included. For each one `do_transfer` runs the two history lookups
before it finds the old success row and stops, which is one round of `SELECT`s per file
per quiet period, and the file that failed earlier is retried without anyone deciding
that it should be. On a directory of a few thousand files that is a few thousand
lookups after every idle interval.

**Fix.** Merge before saving: `save_snapshot(storage, {**old_snapshot, **new_snapshot},
...)`, so the baseline stays complete when the listing is partial. With that, scan 3
saves `[A, B]`, scan 4 compares against it and hands over only `C`, on both revisions,
and the `is_first_snapshot` change becomes a small correctness fix instead of a change
in blast radius. `test_idle_poll_then_new_file` already covers the sequence and would
need only its scan 4 assertions changed to `handled == [C]`.

### 🟢 Low

- **3** · An unreadable snapshot file silently starts over · [app/monitor.py:188](app/monitor.py) (`load_snapshot`) ·
  trace `test_poll_with_unreadable_snapshot_file_rebuilds_baseline` (unchanged): `load_snapshot`
  catches the parse error, returns `None`, and the scan takes the first snapshot branch,
  so every file that arrived since the last good scan is treated as pre-existing and never
  handled. The change adds a debug line here and leaves the behavior. Keep the last good
  baseline in memory or refuse to save over it, and warn at a level someone reads.

## Checks performed

| Check | Result | Note |
| --- | --- | --- |
| Recorded behavior compared | ⚠️ 2 changed, 4 new, 0 removed → #1, #2 | nine entries on both sides plus four head-only entries, run-to-run noise such as timings and generated values is ignored, so every reported change is a real difference in what ran |
| Behavior changed in code the PR did not touch | ✅ none | both changed traces run `polling_observer` in `app/monitor.py`, the one file the diff touched, and the seven other shared traces have identical digests on both sides |
| Places that should have the check but do not | 🔴 → #1 | the loop's failure handling wraps a function that never raises, so no file can be reported as failed |
| Tests and recordings for the new behavior | ✅ no gaps (detail ↓) | both new methods, the changed decision, and the negative cases are recorded, all from tests added for this review because the project had none for the monitor |
| Database queries | ✅ clean · ⚠️ → #2 | all parameterized ORM queries, no new query shapes, but head repeats the two history lookups for every file in a directory after each quiet scan |
| HTTP responses | not exercised | the monitor and the transfer chain are driven directly, recognition is a test double, and no HTTP request appears in any trace |
| Intended changes confirmed by a recording | ✅ | a file arriving in a directory whose baseline had no files is now handed to the transfer chain, in two traces |

<details>
<summary><b>Review detail</b>: features, coverage, labels, drift</summary>

### Feature List

1. **First snapshot decision.** `polling_observer` now treats only a missing or unreadable snapshot file as the first snapshot (`is_first_snapshot = old_snapshot_data is None`), where before an empty saved snapshot also counted.
2. **Snapshot reset.** Added `reset_snapshot(storage)`, which deletes the saved snapshot file and returns `True` whether or not it existed.
3. **Forced full scan.** Added `force_full_scan(storage, mon_path)`, which lists the directory without the incremental cut-off, hands every file to `__handle_file` inside a `try`/`except`/`continue` loop with a processed counter, saves the listing, and returns `True`, or `False` when the listing fails.
4. **Snapshot load logging.** `load_snapshot` logs at debug level how many files it loaded and when the file is missing.

### Coverage Matrix

| Feature | Covered by | Status |
| --- | --- | --- |
| First snapshot decision, empty baseline | `test_file_arriving_in_directory_that_was_empty_at_baseline`, `test_idle_poll_then_new_file` | ✅ changed traces → #2 |
| First snapshot decision, missing and unreadable file | `test_first_poll_builds_baseline_without_handling_existing_files`, `test_poll_with_unreadable_snapshot_file_rebuilds_baseline` | ✅ unchanged → #3 |
| Snapshot reset | `test_reset_snapshot_removes_the_saved_baseline` | ✅ new |
| Forced full scan, every file succeeds | `test_force_full_scan_hands_every_existing_file_to_transfer` | ✅ new |
| Forced full scan, one file fails | `test_force_full_scan_with_one_failing_file` | ✅ new → #1 |
| Forced full scan, storage cannot be listed | `test_force_full_scan_of_unknown_storage_returns_false` | ✅ new |
| Snapshot load logging | no trace | out of scope, logging is excluded from the recordings and decides nothing |
| A caller for the two new methods | **none in the application** | not a test gap, there is nothing to record |

### Suggested Labels

- **`job.perform`** · [app/monitor.py:141](app/monitor.py) `force_full_scan` · it is the on-demand counterpart of the scheduled scan, which already carries this label in `appmap.yml`. With it, a review sees both entry points of the monitor by name.
- **`monitor.baseline.write`** (project label) · [app/monitor.py:103](app/monitor.py) `save_snapshot` · this call decides what the next scan believes about the directory. Labeled, a reviewer sees at a glance that the baseline was written after a failure, without reading the source.
- **`monitor.baseline.reset`** (project label) · [app/monitor.py:123](app/monitor.py) `reset_snapshot` · the other write to the baseline.

### Behavioral Drift

Both changed traces are explained by feature 1 and by the one file the diff touched.
`test_file_arriving_in_directory_that_was_empty_at_baseline` gained, in its second scan,
`compare_snapshots`, `__handle_file`, `do_transfer` with its two history `SELECT`s and the
hand-off to the queue, where base ran straight to `save_snapshot`.
`test_idle_poll_then_new_file` gained the same in its fourth scan, three times over, one per
file in the directory. The seven other shared traces held still to the digest: the first
scan, the second scan with a new file, the unreadable snapshot file, the failing file in
the polling scan, the local created event, and both transfer chain traces. The four new
traces have no base counterpart. No trace moved outside `app/monitor.py`, so there are no
side effects to grade beyond the blast radius described in #2.

</details>

## Setup notes

This section records how the comparison above was produced. It is not part of the review
a pull request would receive.

**Repository and revisions.** jxxghp/MoviePilot cloned blobless to
`/Users/elizabethlawler/AppMap.io/cases/moviepilot/repo`. Branch `appmap-base` at
`0e3e42b3` (the first parent of the merge), branch `appmap-head` at `25a481df` (the merge
of pull request 4534, 71 lines added and 1 removed in `app/monitor.py`). History note
for the reader: the monitor was rewritten into a package on 30 Jul 2026 (pull request
6210, commit `cf80b551`). The rewrite's `force_full_scan` counts only the files whose
hand-off returned success, but still saves every file into the baseline and still
returns `True`, and still has no caller. Its polling scan merges the incremental listing
into the old baseline before saving, which is the fix proposed in #2.

**Commits made.** On `appmap-base`: config `1a08a8b9`, exclusions `1f1ebd99`, commands
`194d76b5`, gold baseline `63d00e45`, gold update `aa3f6a7b`. On `appmap-head`, after
cherry-picking the first four (`a0ba3dfd`, `8cd460c6`, `3c3759ab`, `36f73127`, no
conflicts, the repository has no agent guide file): gold update `a43e688d`. Nothing was
pushed.

**Record command from `plan`** (run from the repository root, the directory that holds
`gold_traces/`, with the engine's detected virtualenv launcher):

```
.venv/bin/appmap-python .venv/bin/pytest tests/test_monitor.py::<test> ... tests/test_transfer.py::<test> -q
```

with `APPMAP_DISPLAY_PARAMS=true` and `PYTHONHASHSEED=0` from the manifest's
`record_env`, and `--basetemp=/tmp/moviepilot-pytest -p no:cacheprovider` from
`pytest.ini`. The whole gold set records in one pytest run.

**Manifest entries and baseline sizes** (`gold_traces/manifest.yaml`, sanitized bytes):

| feature | test_name | test_file | base | head |
| --- | --- | --- | --- | --- |
| monitor-polling | test_first_poll_builds_baseline_without_handling_existing_files | tests/test_monitor.py | 21830 | 21830 |
| monitor-polling | test_second_poll_hands_new_file_to_transfer | tests/test_monitor.py | 77860 | 77860 |
| monitor-polling | test_poll_with_unreadable_snapshot_file_rebuilds_baseline | tests/test_monitor.py | 19680 | 19680 |
| monitor-polling | test_file_arriving_in_directory_that_was_empty_at_baseline | tests/test_monitor.py | 32893 | 72210 |
| monitor-polling | test_poll_continues_after_one_file_fails | tests/test_monitor.py | 92094 | 92094 |
| monitor-local-events | test_local_created_event_hands_file_to_transfer | tests/test_monitor.py | 42370 | 42370 |
| transfer | test_recognized_movie_is_copied_into_library_and_recorded | tests/test_transfer.py | 158204 | 158204 |
| transfer | test_unrecognized_file_is_recorded_as_failed_and_left_alone | tests/test_transfer.py | 115268 | 115268 |
| monitor-polling | test_idle_poll_then_new_file | tests/test_monitor.py | 84844 | 192835 |
| monitor-full-scan | test_force_full_scan_hands_every_existing_file_to_transfer | tests/test_monitor_full_scan.py | | 92352 |
| monitor-full-scan | test_force_full_scan_with_one_failing_file | tests/test_monitor_full_scan.py | | 84272 |
| monitor-full-scan | test_force_full_scan_of_unknown_storage_returns_false | tests/test_monitor_full_scan.py | | 8238 |
| monitor-full-scan | test_reset_snapshot_removes_the_saved_baseline | tests/test_monitor_full_scan.py | | 38254 |

`check --record` reported every entry stable across two recordings on both revisions. It
warned that four entries run no function the entries before them do not: the unreadable
snapshot file, the empty directory baseline, the failing file in the polling scan, and the
four-scan scenario. All four are negative cases that drive a different branch inside the
same functions, kept on purpose, as their summaries say. No entry is over 200 KB or 520
events.

**Recording depth.** `appmap.yml` records the `app` package in full and `apscheduler`
shallow, and labels `Monitor.init` (`job.create`) and `Monitor.polling_observer`
(`job.perform`). Excluded after measuring with `appmap stats`: `app.log` (logging
plumbing on every line), `app.core.meta` and `app.utils.tokens` (the file name parser,
dozens of steps per file name, covered by the project's own unit tests), `app.core.config`
(settings accessors). `Monitor.init` runs inside a test fixture, which the pytest recorder
does not record, so its label does not appear in any trace.

**Database.** SQLite, the engine the application uses, as a file `user.db` in a
temporary configuration directory created per test session. `tests/conftest.py` imports
every model module and calls the application's own `init_db()` to create the tables. The
protocol asks for a containerized database, but SQLite is embedded and has no server to
run, so there is nothing to containerize and nothing the setup could not show. SQL appears
in the traces because the bootstrap imports `appmap.sqlalchemy` when recording, which the
Python agent does not do for bare SQLAlchemy on its own.

**Test doubles, and whether they are checked against the real services.** Four, all in
the tests and versioned with them. (1) `app.helper.sites`, a closed source module the
application downloads at startup and which is not in the repository, is replaced in
`sys.modules` by a stand-in that reports no sites, because `app.chain` imports it at
module level. (2) Media recognition, `MediaChain.recognize_media`, which calls TheMovieDb
over the network, returns a fixed `MediaInfo` in the transfer tests, and
`ChainBase.obtain_images` (artwork from Fanart and TheMovieDb) is a no-op. (3) In the
monitor tests `TransferChain.do_transfer` runs for real up to `put_to_queue`, the
hand-off to the background thread where recognition happens, which is replaced by a
collector. (4) A failing file is simulated by making `TransferHistoryOper.get_by_src`
raise for that file, so the failure propagates out of the recorded `do_transfer`. A
session-wide guard on `socket.connect` refuses every connection except to localhost. The
project has no check that any of these doubles match the real services: no contract
test, no recorded fixture refreshed on a schedule, no schema comparison. The fixed
recognition answer was written by hand from the `MediaInfo` class.

**Determinism.** `Monitor.compare_snapshots` lists added files from a set difference, so
the order two new files are handled in follows Python's per-process string hashing.
`PYTHONHASHSEED=0` in `record_env` fixes the order. pytest's default temporary directory
carries the user name and a per-run number, and the local storage forces a leading slash
onto every path, so the tests cannot use a directory inside the repository. `pytest.ini`
pins `--basetemp=/tmp/moviepilot-pytest`. The first processing chain built in a session
loads every module under `app.modules`, so a session-scoped fixture builds the singletons
before the first test, otherwise that work landed in whichever test ran first.

**Tool limitations met.** `appmap sanitize` leaves dictionary key names, which the Python
agent records as the `properties` of a value, so the snapshot dictionaries' file paths
appear in the committed baselines as property names. The pinned temp directory keeps them
free of anything about the machine, and the compare digest does not read them. The gold
traces engine stops when a test in its batch fails, which happened at stage 3 when the
empty directory test asserted base behavior on head. The recordings had been written, and
`update --dry-run` and `compare --fresh` read them. The two limitations named in the brief,
the compare counting only recorder type `tests` and the digest dropping root events next
to an HTTP request, were not met: every recording here is of type `tests` and none has an
HTTP request.

**Other deviations.** The project's third test, `tests/test_metainfo.py::test_metainfo`,
fails at both revisions on one of its own parsing cases, with or without the bootstrap,
and is not in the gold set. The AppMap CLI 3.201.3 at `~/.appmap/bin/appmap` and the
`appmap` Python package 3.0.1 were used. No `sleep` was used.

Copyright 2026 Elizabeth Lawler. CC BY 4.0.
