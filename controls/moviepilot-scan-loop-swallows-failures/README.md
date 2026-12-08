# MoviePilot: a scan loop that swallows failures and reports the batch complete

<!-- cover:start -->
## At a glance

MoviePilot manages a media library and moves new downloads into it. PR 4534 added a 'full scan' that hands every file in a folder to the transfer step. Each file's handler catches and logs its own errors, so the loop counts every file as processed, logs "processed N of N", saves the snapshot and returns success. A file that failed is now recorded as already seen, so it is never retried. **Resiliency, data loss, other I/O.** Control case: HEAD introduced the defect.

![What goes wrong](diagrams/issue-flow.svg)

## What the recordings show

Every call, query and exception below is from the AppMap recordings committed in this folder. The boxes quote the source line behind each step. Drawn with the `appmap-diagram` skill from getappmap/skills; the notes behind them are in [`diagrams/`](diagrams/), so they can be drawn again.

**Every file transfers** (HEAD `25a481df`): both files go through `do_transfer`, then the snapshot is saved.

![sequence-all-ok](diagrams/sequence-all-ok.png)

**One file fails** (HEAD `25a481df`): the second `do_transfer` raises `RuntimeError`; the loop swallows it and still saves the snapshot, so the failed file is marked as seen.

![sequence-one-fails](diagrams/sequence-one-fails.png)

## Reproduce it

```sh
./reproduce.sh            # rebuild both commits and compare the committed recordings
RECORD=1 ./reproduce.sh   # also re-run the tests and re-record
```

Full requirements and steps: [Reproduce the review](#reproduce-the-review).

---
<!-- cover:end -->

track          control, known defect, HEAD introduced it; replayed as if reviewing the PR
    upstream       jxxghp/MoviePilot
    what it is     A media library manager. It watches download directories, recognizes
                   the films and shows that land there, and files them into a library.
    stack          Python 3.12, FastAPI, SQLAlchemy over SQLite, APScheduler, watchdog
    BASE           0e3e42b3   the commit before the change (first parent of the merge)
    HEAD           25a481df   the merge of pull request 4534
    bug shipped    5 Jul 2025
    bug fixed      Not fixed. The monitor was rewritten on 30 Jul 2026 (pull request 6210,
                   commit cf80b551). The rewrite counts only the files whose hand-off
                   returned success, but it still saves every file into the baseline and
                   still reports success.
    in production  In the shipped code since 5 Jul 2025, and still there. Nothing in the
                   application calls the method, on this revision or on the rewrite, so no
                   user can reach it through the product.
    taxonomy       AI-E04: an exception is logged and swallowed inside a batch loop, and a
                   partial batch is reported as complete

The review of HEAD against BASE is in [REVIEW.md](REVIEW.md). It is written as the
review the pull request would have received before merge.

## What the application does

MoviePilot watches the directories a download client writes into. For a directory on
the local disk it listens for file system events. For a directory on a cloud drive it
runs a polling scan every few minutes: it lists the directory (a snapshot), compares
the listing with the one it saved last time, and hands each new or changed file to the
transfer chain. The transfer chain recognizes the film or show (a call to TheMovieDb
over the network), renames the file, copies or moves it into the library, and writes a
row to the transfer history table in SQLite.

## What the change did

Pull request 4534 is titled, in translation, "fix the snapshot handling problem in file
organization". It changed one file, app/monitor.py, by 71 lines added and 1 removed.

- It changed how the polling scan decides that it is looking at a first snapshot. Before,
  a saved snapshot with no files in it counted as no snapshot at all. After, only a
  missing or unreadable snapshot file counts as the first time.
- It added `reset_snapshot`, which deletes the saved snapshot so the next scan starts
  over.
- It added `force_full_scan`, which snapshots a directory and hands every file in it to
  the transfer chain, existing files included, then saves the snapshot. Inside its loop
  each file is handled in a `try` block whose `except` logs the error and continues, and
  a counter of processed files is reported at the end.

At the merge commit nothing in the application calls `force_full_scan` or
`reset_snapshot`. That is still true of the current code. The only way to record the
loop is a test that calls it directly, and that is what this case does at stage 5.

## What broke

`force_full_scan` cannot tell that a file failed. The function it calls for each file,
`__handle_file`, catches every exception itself and logs it, so the loop's own `except`
never runs, the counter is incremented for every file, the log line reads "processed N
of N", the whole listing is saved as the baseline, and the method returns `True`. A file
whose handling failed is now part of the saved baseline, so the next scan does not see it
as new and does not try again. Nobody is told.

## The six stages

### Stage 1. Know where the bug is

The taxonomy entry names the pattern and the diff names the method. Nothing from this
stage went into stage 2. The stage 2 tests were written from the monitor's documented
behavior and the negative cases a careful team writes for any file monitor.

### Stage 2. Build the baseline on BASE

**Getting the tests to run.** The project has two unit test files, for the file name
parser and for release group matching, and its development guide says to run them with
`pytest`. As checked out, they fail: the application creates its SQLite database when
`app.db` is imported and nothing creates the tables, and `app.chain` imports
`app.helper.sites`, a closed source module the application downloads at startup and
which is not in the repository. `tests/conftest.py` fixes both before the first
`import app`: it points the configuration directory at a fresh temporary directory,
provides a stand-in for the sites helper that reports no sites, blocks outbound network
connections for the whole session so any remote call a test forgot to mock fails
loudly, registers the AppMap SQLAlchemy listener when recording, and creates the
tables. With that, two of the three project tests pass. The third,
`test_metainfo`, fails on one of its own parsing cases at both revisions, with or
without the bootstrap, and is not part of this case.

**Recording depth.** `appmap.yml` records the whole `app` package in full: the monitor,
the processing chains, the file manager module and its storages, the database layer.
APScheduler, the job scheduler that runs the polling scan, is recorded shallow so the
calls into it appear without its internals. Two labels from the AppMap taxonomy are
applied in `appmap.yml`: `job.create` on `Monitor.init`, which schedules the polling
jobs, and `job.perform` on `Monitor.polling_observer`, the job itself. After measuring
the first recordings with `appmap stats`, three things were excluded: the logging
plumbing, which ran on every log line, the file name parser (`app.core.meta` and
`app.utils.tokens`), which runs dozens of small steps per file name and has its own unit
tests, and the settings property accessors. The recordings went from 70 to 790 KB
each down to 30 to 330 KB before sanitization.

**Tests.** The project's own tests exercise the file name parser, which the engine
reported as unit shaped (one class, no SQL) and which appears inside the transfer
traces anyway, so they were measured and left out. Two test files were added as the
ordinary coverage a team writes for this subsystem:

- `tests/test_monitor.py`, the polling scan and the local event path, driven with the
  local storage over a temporary directory because the snapshot code is shared by every
  storage type and the cloud storage clients need credentials. The scan is called the way
  the scheduler calls it. Five cases: the first scan builds a baseline and hands nothing
  over, a file that appears later is handed to the transfer chain, a zero byte snapshot
  file is treated as no snapshot, a file arriving in a directory that was empty at the
  first scan, and two files arriving of which the first fails. A sixth test drives a
  watchdog "created" event through the local path.
- `tests/test_transfer.py`, the transfer chain the monitor hands files to. A recognized
  movie is renamed, copied into the library and recorded as a success row. An
  unrecognized file gets a failure row and a message row and stays where it is.

**Where the mocks are.** Media recognition asks TheMovieDb over the network. In the
transfer tests `MediaChain.recognize_media` is replaced with a fixed answer and the
artwork download with a no-op, and everything else runs for real: the file name
parser, the directory matching, the copy on disk, the SQL. In the monitor tests the
transfer chain runs for real up to its last step, which puts a task on a queue that a
background thread drains, and that thread is where recognition happens. The tests
replace the queue hand-off with a collector so nothing runs in the background. A
failing file is simulated by making the transfer history lookup inside `do_transfer`
raise for that file, the way a database error would, so the failure surfaces from
inside a recorded function. The project has no check that these doubles match the real
services. It has no contract test, no recorded fixture and no schema comparison for
TheMovieDb, and the fixed answer used here was written by hand.

**The database.** The application uses SQLite, an embedded database that lives in a
file. The tests use the real engine and the real tables in the temporary configuration
directory. There is nothing to run in a container.

**Determinism.** Two fixes were needed before `check --record` reported the set
stable. The monitor lists new files with a set difference, so the order two new files
are handled in follows Python's per-process string hashing, and `PYTHONHASHSEED=0` is
set in the manifest's record environment. pytest numbers its temporary directory per
run and puts the user name in it, and the monitor keys its snapshots by absolute path,
so `pytest.ini` pins the directory to `/tmp/moviepilot-pytest`. The local storage
forces a leading slash onto any path, so a directory inside the repository was not an
option.

**Result.** Eight entries, 20 to 158 KB each after sanitization, stable across two
recordings. Three carry the engine's warning that they run no function the entries
before them do not. They are the negative cases and were kept on purpose, with a
summary saying which branch each one drives. Committed as "gold baseline".

### Stage 3. Apply the change

The four setup commits were cherry-picked onto HEAD without conflict and the same eight
entries were re-recorded with the same configuration. One test failed:
`test_file_arriving_in_directory_that_was_empty_at_baseline`. On BASE it asserted what
BASE does, that the arriving file is used as the new baseline and not handed over. On
HEAD the file is handed to the transfer chain. `update --dry-run` reported exactly one
baseline to bless, that one, and seven unchanged. Nothing was added.

### Stage 4. Review the drift and the coverage

`appmap-review compare` of BASE against the fresh HEAD recordings: 1 changed, 0 new, 0
removed. The changed trace shows the second scan on HEAD running `compare_snapshots`,
`__handle_file`, `do_transfer` and the two history lookups where BASE ran nothing. That
is the intended change and the only drift.

The coverage matrix, from the engine's `covers`: `polling_observer`, `load_snapshot`
and `save_snapshot` are run by five baselines, `compare_snapshots` by two,
`__handle_file` by three. No baseline runs `force_full_scan` or `reset_snapshot`, and
no test in the project does either, because they are new and nothing calls them. The
behaviors named for stage 5, written down before anything was added: the forced full
scan when every file succeeds, when one file fails, and when the storage cannot be
snapshotted, the snapshot reset, and on both revisions what a later scan does with a
file whose handling failed. The decisions all live in `app.monitor`, which was already
recorded in full, so the recording did not need to go deeper.

### Stage 5. Go deep on those areas, on both branches

Five tests were added. One runs on both branches, four run only on HEAD because the
methods they call do not exist on BASE.

- `test_idle_poll_then_new_file` (both branches). Four scans in a row, the way the
  scheduler runs them. Writing it exposed a behavior neither revision
  addresses: when nothing has changed, the incremental snapshot skips the unchanged
  directory, returns no files, and the scan saves that empty result as the baseline.
  What happens on the fourth scan, when a new file arrives, differs between the
  revisions, so the test asserts BASE's behavior on BASE (the new file is not handed
  over) and HEAD's on HEAD (every file in the directory is handed over, including the
  one that failed earlier and the one handled at the start).
- `test_force_full_scan_hands_every_existing_file_to_transfer` (HEAD). Two files, both
  handed to the transfer chain, snapshot saved.
- `test_force_full_scan_with_one_failing_file` (HEAD). Two files, the first fails. The
  test asserts what the method does: returns `True`, saves a snapshot that lists the
  failed file, and a following scan does not hand that file over again.
- `test_force_full_scan_of_unknown_storage_returns_false` (HEAD). The storage cannot be
  snapshotted, the method returns `False` and saves nothing.
- `test_reset_snapshot_removes_the_saved_baseline` (HEAD). The saved snapshot is
  deleted, deleting again is not an error, and the next scan starts over.

The test that asserted BASE's behavior in the empty directory case was updated on HEAD
to assert the new behavior. The fault injection was also moved at this stage from a
test double that replaced `do_transfer` to the history lookup inside it, so the
exception shows in the recording on the `do_transfer` call instead of as an absence.
`check --record` was stable on both branches. HEAD blessed one and seeded five, BASE
seeded one. Committed as "gold update" on each branch.

### Stage 6. Compare and review

The final compare, appmap-base against appmap-head: 2 changed, 4 new, 0 removed, no
SQL or API difference, no scanner findings. The review is in REVIEW.md.

**Which stage caught what.** The stage 2 baseline alone flagged the change the pull
request intended, the first snapshot decision, as one changed trace out of eight, and
its recording of the failing file case in the polling scan already showed the same
pattern on both revisions: the exception is swallowed one level down and the failed
file is saved into the baseline. It could not flag the bug in `force_full_scan`, because
no code path reaches that method and nothing on BASE corresponds to it. The bug is
visible only because of the stage 5 test that calls the method with one failing file.
Its recording shows `do_transfer` returning with a `RuntimeError`, `__handle_file`
returning normally, `save_snapshot` receiving the very listing the scan produced, the
method returning `True`, and the next scan running `compare_snapshots` with no
`__handle_file`. The compare marks that trace as new, not changed, so the finding comes
from reading the new recording against the diff, not from a digest difference.

## Tool limitations

- `appmap sanitize` (CLI 3.201.3) replaces parameter and return values with tokens but
  leaves the names of a dictionary's keys, which the Python agent records as the
  properties of a value. The monitor's snapshots are dictionaries keyed by absolute file
  path, so the paths appear in the committed baselines as property names. The pinned
  pytest directory keeps them free of the user name and the checkout location. The
  digest the compare uses covers only the code object, the event type and whether it
  raised, so these names never register as drift.
- The gold traces engine stops when a test in its batch fails, at stage 3 here. It had
  already written the recordings, and `update --dry-run` and the compare with `--fresh`
  read them, so the stage went ahead.
- The two limitations the brief named were not hit: every recording here has recorder
  type `tests`, and no trace contains an HTTP request.

## What is in this folder

    REVIEW.md          the AppMap behavioral review, findings first, with setup notes at the end
    files/base/        every file the setup added on top of BASE: appmap.yml, pytest.ini,
                       .gitignore and .gitattributes changes, the test bootstrap and tests,
                       the gold traces manifest and nine sanitized baselines
    files/head/        the same on top of HEAD, with thirteen baselines and the HEAD-only tests
    reproduce.sh       rebuilds both branches in ./repo and runs the comparison

Nothing here is sent to the upstream project. The files only add recording
configuration, tests and gold traces on top of two of its existing commits, in a local
clone.

## Reproduce the review

Needs git, Node, the AppMap CLI at `~/.appmap/bin/appmap` (3.201 or newer, the IDE
extensions install it there) or `appmap` on PATH, and the skills from
getappmap/skills (the script clones them next to this folder if absent).

    ./reproduce.sh              rebuild the branches and compare the committed gold traces
    RECORD=1 ./reproduce.sh     also install, re-record every gold trace on both branches,
                                bless, and then compare

Re-recording needs Python 3.12 (set `PYTHON` if it is not on PATH as `python3.12`), a
writable `/tmp`, and about ten minutes for the first `pip install` of the project's
pinned requirements. No database server, no container and no network access during the
tests are needed.

To change what is recorded, edit `files/head/appmap.yml` (and the same file under
`files/base/`), or the manifest under `gold_traces`, and run the script again with
`RECORD=1`. The engine's commands are documented in
`skills/appmap-gold-traces/SKILL.md`.

## The commits the setup made

On `appmap-base`:

    1a08a8b9 config: AppMap recording for the application, with a test bootstrap
    1f1ebd99 exclusions: leave logging plumbing, the file name parser and settings accessors out of the recordings
    194d76b5 commands: gold-traces manifest with the pytest record command
    63d00e45 chore(gold-traces): establish baseline for the directory monitor and the transfer chain
    aa3f6a7b chore(gold-traces): gold update, the four-scan polling scenario from the drift review

On `appmap-head`, the first four above cherry-picked, then:

    a43e688d chore(gold-traces): gold update for the snapshot handling change (pull request 4534)

Repositories, commits and pull request numbers are named. The people who wrote
them are not.

Copyright 2026 Elizabeth Lawler. CC BY 4.0.
