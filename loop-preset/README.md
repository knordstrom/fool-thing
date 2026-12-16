# Loop engineering presets

A gated engineering loop for a coding repository:

```
plan -> code -> commit -> review -> gate (you approve) -> next round
```

The agents are not hard-coded in one YAML file: each one is a Claude-style markdown file under
[`agents/`](agents/), and a small loader in [`index.js`](index.js) imports them as DSH agent presets.
The Lead's subagent tool is wired to the imported role presets, so the Lead starts a teammate with
`agent_preset` instead of pasting the role's instructions into the prompt.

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

The loop is sequential and gated by design. Each role is a separate imported preset with its own
persona and tools, and the Lead starts a teammate with `agent_preset` and passes only the task-specific
context. The Lead's own tool list is read-only: planning and delegation need no file edits, and it
drives git and tests through Bash. Role separation remains policy plus narrower tools — every role
keeps Bash, which can modify files — so review and the human gate are still the safety net, not a
sandbox.

## Agent files and team import

Each agent is one file in [`agents/`](agents/), in the Claude Code subagent format (YAML frontmatter
plus a markdown persona):

```markdown
---
name: loop-db
title: Loop database developer
description: Owns schema, migrations, queries and data integrity.
tools: Read, Write, Edit, Grep, Glob, Bash, TodoWrite, Job
order: 12
model: inherit
---

You are the database developer in a loop-engineering run. ...
```

- `name` is the preset id; `title`, `description`, and `order` are the preset's roster metadata.
- `tools` uses Claude Code tool names. The loader maps them to DSH plugins and honours the per-tool
  switches: `Read` alone mounts `read`, `Read, Write, Edit` mounts all three, and `MultiEdit` adds
  `apply_patch`. The planner, committer, and reviewer therefore get a read-only filesystem tool
  (`read` without `write` or `edit`). That narrows the fs tool only: `Bash` is still mounted for git
  and tests, so a shell redirect can still change the tree. Read-only is policy plus narrower tools,
  not a sandbox.
- `model` is accepted for Claude compatibility; child LLM routing follows DSH's own setting.
- The body becomes the `persona` prefix.

[`team.json`](team.json) names the `lead`, the `defaultChild`, and the agent directory. On
activation the loader validates the roster (unique names and orders, one lead, a default child that is
not the lead), registers one preset per file, checks the roster for activation failures, and
configures the lead's subagent tool with `allowedAgentPresets` for every teammate. If any preset is
broken, the whole team is unregistered and activation reports the failure. The agent files are read
when the bundle activates; change an agent by editing its file and reloading the profile.

The frontmatter reader supports flat `key: value` lines and comma or block lists for `tools`. Block
scalars such as `description: >` and nested mappings are rejected with an error instead of being
imported half-parsed, so keep agent files in that subset.

| Claude-style tool | DSH plugin |
|---|---|
| `Read`, `Write`, `Edit`, `MultiEdit` | `dsh-tool-fs` with matching switches (`Read` also mounts `read_image`; `MultiEdit` adds `apply_patch`) |
| `Glob`, `Grep`, `LS` | `dsh-tool-fs-search` |
| `Bash` | `dsh-tool-bash` (or `dsh-tool-pwsh` on Windows) |
| `Job` | `dsh-tool-jobs` |
| `TodoWrite` | `dsh-tool-todo` |
| `AskUserQuestion` | `dsh-tool-ask-user` |
| `Skill` | `dsh-skill-filesystem` + `dsh-tool-skill` |
| `Agent`, `Task` | `dsh-tool-subagent` (spawn + fork) + `dsh-tool-subagent-control` |
| `Present` | `dsh-tool-present` |
| `WebFetch`, `WebSearch` | `dsh-tool-web` |

To import a different team, copy `agents/`, `team.json`, and `index.js` into another bundle (or change
`team.json`); the presets are generated from the files, not declared by hand. Run the loader's checks
with `node --test loop-preset/test/`.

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
