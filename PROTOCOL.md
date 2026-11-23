# The before-and-after protocol

This is how an application is tested with AppMap, and every case in this repository is
produced this way. Have AppMap coverage of the application. Make a change. Go deep, on
both the base and the head, on the key areas the change touches that affect important
behavior and that no unit or integration test covers. Add tests that cover them. Compare
what ran before and after. Security is one such area. It is not the only one.

Knowing where the bug is picks the case and checks the result. It must not leak into
the baseline.

## The six stages

1. **Know where the bug is.** That is how the case is chosen (BASE is the commit
   before the change, HEAD is the change) and how the result is judged at the end.
   Nothing from this knowledge goes into stage 2.

2. **Go back to BASE and build the AppMap coverage with the gold trace skill.** Run
   `appmap-setup` (config, exclusions, commands commits) and then `appmap-gold-traces`
   bootstrap on BASE, as a diligent team would for this application, from the
   project's existing tests:
   - Recording depth is dictated by the stack and the application's core behaviors.
     Record the application's own code in full. Go deep on the layers where its key
     behaviors are decided: the security filter chain, the persistence driver, the
     request pipeline, the job queue, whatever the application's behavior turns on.
     Label the decisions. Shallow or omit framework internals that decide nothing.
   - Coverage is the routes the application has, the flows a user takes, and the
     negative cases a careful team writes as a matter of course: refused without
     credentials, refused for the wrong role, rejected invalid input, a duplicate,
     an empty result. Reuse the project's existing tests first.
   - Use the engine: `discover` for every appmap_path, `check --record` for
     stability, `update` to seed. One trace per subsystem, negative branches
     included. Commit as "gold baseline".

   **Exit rule for stage 2.** If a stage 2 test fails on BASE, or a BASE recording
   shows a defect, that defect exists. It is not something the change did, and a
   before-and-after comparison cannot show it, because it is on both sides. Report
   it as an existing defect, separately from the review of the change. It is not
   evidence for or against the protocol. The change originally chosen is still
   reviewed, but only for what it did: a partial fix, a second defect, no effect.

3. **Apply the change.** Cherry-pick the setup commits onto HEAD. Re-record the same
   entries with the same config. `update --dry-run`. Nothing is added yet.

4. **Review the drift and the coverage.** `appmap-review compare` BASE vs HEAD. Record
   what changed, what did not, and which code the diff touched that no trace runs
   (the coverage matrix). Name the important behaviors the change touches that no
   unit or integration test covers. Write this down before adding anything.

5. **Go deep on those areas, on both BASE and HEAD.** For each behavior named in
   stage 4: widen the recording to the layer where that behavior is decided if the
   baseline did not reach it, and add the tests that exercise it, positive and
   negative. Add them on both branches wherever they can run on both. Record both
   sides. Add the entries. Commit as "gold update".

6. **Compare and review.** Run `appmap-review` BASE vs HEAD with the final entries and
   write the review. Say plainly which kind of finding it is and which stage produced
   it. Two kinds exist and are not the same:
   - **A before-and-after finding.** The change moved recorded behavior, or failed to
     move it where it should have. Produced by comparing BASE and HEAD entries, from
     the stage 2 baseline or the stage 5 tests.
   - **An existing defect.** Visible on BASE by itself, because a test written as
     ordinary coverage fails there or a recording shows it. Building coverage found
     it. The comparison did not and could not. It is reported, and it does not count
     as a protocol result.
   If nothing is visible at all, say which layer or path was not reached and why.

## Where the tests live and what they run against

- **Tests live in the repository and follow its branches.** A test that lives in a
  separate tool with its own versioning, a Postman workspace for example, cannot be
  recorded on BASE and HEAD as the same test, because it is not versioned with the
  code. If a team's coverage exists only there, export it into the repository first,
  or write the equivalent as a test the repository's runner executes.
- **Integration tests use a real database.** Not an in-memory stand-in for a different
  engine. The database runs in a container, with Podman or Docker, so nothing has to
  be installed natively and no credentials are needed. Where a case had to use a
  stand-in because no container runtime was available, its README says so and says
  what the stand-in could not show.
- **Remote services are mocked.** Third-party APIs, mail, payments, media lookups, are
  replaced by mocks in integration tests, and the mocks are versioned with the tests.
- **The project keeps a check that the mocks have not drifted** from the real
  services' definitions: a contract test, a recorded fixture refreshed on a schedule,
  or a schema comparison. A case notes whether the project has one.

## What each case folder records

- README.md: the stages as they happened, in plain English. A section per stage.
  Which tests came from the project, which were added at stage 2 as ordinary
  coverage, which were proposed at stage 5 from the drift. What the recording depth
  was and why. What was caught by which stage.
- REVIEW.md: the appmap-review report, findings first, setup notes at the end.
- files/base/ and files/head/: every file the setup added on top of each commit.
- reproduce.sh: rebuilds both branches in ./repo and runs the comparison.

## Rules

- Nothing is sent upstream. No issue, no pull request, no comment on the projects.
- Nothing is pushed to any repository under the getappmap organisation.
- Plain declarative English. No em dashes. No semicolons. Jargon gets a gloss.
- Repositories, commits and pull request numbers are named. The people who wrote
  them are not.
- Every claim about what a recording shows is backed by a recording in files/.

Copyright 2026 Elizabeth Lawler. CC BY 4.0.
