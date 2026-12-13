# Loop engineering presets

A gated engineering loop for a coding repository:

```
plan -> code -> commit -> review -> gate (you approve) -> next round
```

This bundle declares five agent presets. It mounts no runtime code of its own.

| Preset | What it is |
|---|---|
| **Loop engineering** | The Lead. Plans, delegates to the four roles, verifies, commits nothing itself, and stops after every review verdict. |
| **Loop planner** | Read-only investigator. Returns goal, success criteria, files, steps, tests, risks, commit subject. |
| **Loop coder** | Implements the approved plan, writes and runs tests, never commits. |
| **Loop committer** | Stages explicit paths and creates one commit per round; never pushes. |
| **Loop reviewer** | Judges the commit against the success criteria; never fixes it. |

The four role presets exist so you can also open a session directly as one role — a planning session before you have a branch, or a review session on someone else's commit.

## Use it

1. Start a new session and choose **Loop engineering** as its preset.
2. Open the repository you want to change, and state the change plus what "done" means.
3. The Lead spawns `planner`, `coder`, `committer`, and `reviewer` as named subagents, one round at a time, and keeps them for later rounds.
4. Each round ends at the gate: what changed, the commit hash, the checks, the verdict, and the proposed next round. Nothing starts again until you approve.

The loop is sequential and gated by design. Roles are differentiated by their preset prompts and by what the Lead tells them; a subagent inherits the Lead's tool set, so the planner and reviewer are told to stay read-only rather than being technically confined. Treat that as policy, not a sandbox.

## What it deliberately does not do

- **No pushing.** Commits stay local unless you ask for a push in that round.
- **No history rewriting.** No force-push, no amend outside the round's own commit, no tags.
- **No parallel writers.** One round touches one scope; the Lead runs the four phases in order.
- **No automatic gate.** The loop stops after every review verdict. If you want it to iterate until green, say so per session and give a round cap.

## Notes

- The commit policy is conventional commits with explicit path staging, and the Lead refuses to commit a red tree.
- Team mode (shared task board) is a separate DSH setting. When it is on, the Lead can also track the four role tasks durably with the `team_task_*` tools; the loop works without it.
- Removing the bundle removes the five presets. Sessions already open keep the composition they started with.
