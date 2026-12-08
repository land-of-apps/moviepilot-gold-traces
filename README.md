# moviepilot gold trace examples

<!-- cover:start -->
## The issues in this repository

Each issue has its own folder with its own README and `reproduce.sh`. Pick one, open its folder, and follow "Reproduce it". The pictures are drawn from the recordings in that folder.

### [MoviePilot: a scan loop that swallows failures and reports the batch complete](controls/moviepilot-scan-loop-swallows-failures/)

MoviePilot manages a media library and moves new downloads into it. PR 4534 added a 'full scan' that hands every file in a folder to the transfer step. Each file's handler catches and logs its own errors, so the loop counts every file as processed, logs "processed N of N", saves the snapshot and returns success. A file that failed is now recorded as already seen, so it is never retried. **Resiliency, data loss, other I/O.** Control case: HEAD introduced the defect.

[![What goes wrong](controls/moviepilot-scan-loop-swallows-failures/diagrams/issue-flow.svg)](controls/moviepilot-scan-loop-swallows-failures/)

<details><summary>Show the before and after traces</summary>

**Every file transfers** (HEAD `25a481df`): both files go through `do_transfer`, then the snapshot is saved.

![sequence-all-ok](controls/moviepilot-scan-loop-swallows-failures/diagrams/sequence-all-ok.png)

**One file fails** (HEAD `25a481df`): the second `do_transfer` raises `RuntimeError`; the loop swallows it and still saves the snapshot, so the failed file is marked as seen.

![sequence-one-fails](controls/moviepilot-scan-loop-swallows-failures/diagrams/sequence-one-fails.png)

</details>

Reproduce: [controls/moviepilot-scan-loop-swallows-failures/](controls/moviepilot-scan-loop-swallows-failures/) (see its README).
<!-- cover:end -->

AppMap gold trace review cases for moviepilot: each case folder holds the setup files Devin wrote (appmap.yml, the gold trace manifest, focused tests, setup scripts), the recordings, the review, and a `reproduce.sh` that rebuilds it.

How every case is built is in [PROTOCOL.md](PROTOCOL.md). Folder layout is the same as the original `evlawler/goldtrace-examples` repository, so relative paths in the scripts still work.

## Cases

- [`controls/moviepilot-scan-loop-swallows-failures`](controls/moviepilot-scan-loop-swallows-failures) — from `main`

Copied from `evlawler/goldtrace-examples` on 2026-11-23. That repository is unchanged and still holds the full history and Devin's original branches.
