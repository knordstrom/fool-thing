# Loop engineering presets

A gated engineering loop for a coding repository:

```
plan -> code -> commit -> review -> gate (you approve) -> next round
```

This bundle declares seven agent presets. It mounts no runtime code of its own.

| Preset | What it is |
|---|---|
| **Loop engineering** | The Lead. Plans, delegates to the layer owners, verifies, commits nothing itself, and stops after every review verdict. |
| **Loop planner** | Read-only investigator. Returns numbered atoms, each with files, tests, and one commit subject per layer slice. |
| **Loop database developer** | Owns schema, migrations, queries and data integrity; never edits the UI. |
| **Loop backend developer** | Owns routes, services, domain rules and integrations; never edits templates or the schema. |
| **Loop frontend developer** | Owns templates, styles, client behaviour and accessibility; never queries the database. |
| **Loop committer** | Applies the atomicity tests, runs the slice's tests, creates one commit per layer slice; never pushes. |
| **Loop reviewer** | Judges each layer commit and the merge request for intent, message match, greenness, series revert; never fixes them. |

The six role presets exist so you can also open a session directly as one role — a planning session before you have a branch, or a review session on someone else's commit.

## Atomic commits and pull requests

The loop now treats atomicity as a gate, not a preference. A **commit is one layer slice of an atom**:
one intent, green at its point in the ordered series. The atom is the series, reviewed in one merge
request. The Lead, committer, and reviewer all apply the same four tests:

| Test | Question | Fails when |
|---|---|---|
| Single intent | Can you describe it in one sentence with no "and"? | the diff serves two outcomes |
| Green at its point | Does this slice's test suite pass *at this commit*, and the series stay green? | only the tip is green |
| Series revert | Does the series revert in reverse order (or the merge request as a unit)? | a commit depends on or undoes an unrelated change |
| Message matches diff | Does the diff contain only what the subject says? | a drive-by rename, reformat, or dependency bump slipped in |

Reverting a middle slice alone need not build: the atom is the unit that returns to a working tree.

Consequences:

- **One round, one atom.** If planning reveals several atoms, the loop runs one atom per round and gates
  each. The round never accumulates a mixed diff; the developer is sent back rather than the committer
  being asked to split behavior across commits.
- **Mechanical work is its own atom.** Renames, moves, formatting, and regenerated files land before or
  after the behavior atom, never inside it.
- **Tests ship with the behavior.** A separate "fix the tests" commit is rejected at plan time.
- **Pull requests are atoms too.** One PR per atom; a cross-layer atom is a short stack of layer commits
  for one outcome, never several atoms. The title is the atom's intent rather than the round's, the body
  lists exactly the commits present, and the PR stays a draft while checks are red. More than roughly six
  files or 300 changed lines is two PRs.
- **Merge requests are the deliverable.** The Lead pushes the feature branch and opens the merge
  request as the normal end of an atom, then sends it to the reviewer. Merging waits for the reviewer's
  approval and your go-ahead, and the branch is deleted afterwards.

## Use it

1. Start a new session and choose **Loop engineering** as its preset.
2. Open the repository you want to change, and state the change plus what "done" means.
3. The Lead spawns `planner`, `db`, `backend`, `frontend`, `committer`, and `reviewer` as named subagents, one round at a time, and keeps them for later rounds. An atom that spans layers is implemented in dependency order: database, then backend, then frontend.
4. Each round ends at the gate: which atom, its commits (one line each), the PR link if one was opened, the checks, the verdict, and the next atom. Nothing starts again until you approve.

The loop is sequential and gated by design. Roles are differentiated by their preset prompts and by what the Lead tells them; a subagent inherits the Lead's tool set, so the planner and reviewer are told to stay read-only rather than being technically confined. Treat that as policy, not a sandbox.

## Layer ownership

Each developer owns one layer and never reaches into another:

- **Database** — schema, migrations, queries, indexes, transactions, backfills, integrity.
- **Backend** — routes, services, domain rules, integrations, configuration, error contracts.
- **Frontend** — templates, CSS, client JavaScript, charts, accessibility.

The planner fixes the contract between layers (schema columns, endpoint paths and payloads, error
cases) before coding, and slices run in dependency order: database → backend → frontend. When an atom
genuinely spans layers it ships as an ordered series of layer commits in one merge request; each
commit is one intent and green on its own. A slice that would need another layer changed reports it
instead of editing across the boundary, and the reviewer treats a contract mismatch as a blocker.

## Quality gates

Both gates are enforced by the Lead, the committer, and the reviewer:

- **Branch coverage above 85%.** Measured with `--cov-branch`; the bar is strict, so 85.0% fails. An
  atom that lowers branch coverage past the bar is not ready, even if the suite is green.
- **Edge cases alongside the happy path.** Every behavior needs at least one failure or boundary test —
  empty or invalid input, a missing file or dependency, a limit, a refusal, a retry, a partial failure.
  A happy-path-only suite is a review blocker.

The planner lists the edge cases and the coverage command, the developers write them, the committer checks
the number before committing, and the reviewer re-runs it. The round report carries the measured branch
coverage so the gate is visible.

## Branches and merge requests

`main` is never written directly. Each atom lives on a feature branch (`feat/<atom-slug>`) and reaches
`main` only through a merge request:

1. Branch from an up-to-date `main`; the committer refuses to commit on `main` or `master`.
2. Open a merge request to `main` when the atom's checks are green, with the atom's title and a body
   listing its commits, checks, and review notes.
3. Send the request to the reviewer agent; iterate until it approves. A green request is not a done
   request.
4. Merge on the hosting service (`gh pr merge --merge`) after the reviewer approves and the human gates
   it, then delete the feature branch locally and on the remote and fast-forward `main`. Merging is the
   only step that waits for the human; opening the request does not.

The merge request is the deliverable; the commit is only how it gets there.

## What it deliberately does not do

- **No direct pushes to `main`.** Changes travel by feature branch and reviewed merge request; nothing commits to the default branch.
- **No history rewriting.** No force-push, no amend outside the round's own commit, no tags.
- **No parallel writers.** One round touches one scope; the Lead runs the four phases in order.
- **No automatic gate.** The loop stops after every review verdict. If you want it to iterate until green, say so per session and give a round cap.

## Notes

- The commit policy is conventional commits with explicit path staging, one intent per commit, and tests run before the commit rather than after it.
- The quality gate is branch coverage above 85% plus edge-case tests; a suite that only covers the happy path does not pass review.
- Team mode (shared task board) is a separate DSH setting. When it is on, the Lead can also track each layer's tasks durably with the `team_task_*` tools; the loop works without it.
- Removing the bundle removes the seven presets. Sessions already open keep the composition they started with.
