# The software factory

A change you file as a GitHub issue is planned, built and reviewed by three Claude Code agents, each on its own model, so that no model judges its own work. One Claude Code session drives them with `/factory N`, and every agent leaves its reasoning and a log of what it did on the issue or the pull request. You approve the plan and merge on GitHub, or say at the start that approvals are automatic.

The orchestrator's exact steps are in [`.claude/skills/factory/SKILL.md`](../../.claude/skills/factory/SKILL.md).

## Using it

1. **File the issue** with the form "Change request" (`.github/ISSUE_TEMPLATE/change-request.yml`): What, Why, Kind, Results, IDs, Done when, Out of scope, Approvals. One change per issue; "Done when" is a check a machine can run.
2. **Run `/factory N`** in Claude Code (the VS Code extension, from a checkout of `main`). The Planner's plan appears on the issue.
3. **Approve** by adding the label `build` to the issue, then run `/factory N` again. To change the plan instead, comment on the issue and run `/factory N`: the Planner plans again with your comment.
4. The Builder builds on the branch `factory/issue-N`, the session opens the pull request, and the Reviewer's verdict appears on it with the status `factory-review`. On CHANGES REQUESTED the Builder fixes and the Reviewer looks again, twice at most; then the label `needs-human` stops it.
5. **Merge** the pull request on GitHub once `gate` and `factory-review` are green.

**Automatic approvals.** Choose "Automatic" under Approvals in the form, or run `/factory N --auto`. The session then approves the plan and merges the pull request itself, but only when the plan has no questions and is small or major, the CI gate is green, the Reviewer approves, results moved only as planned, `main` has not moved since the review, and no guardrail changed: a change to `.claude/`, `.github/`, the git hooks, a `CLAUDE.md`, `docs/spec/` or an input set is always merged by you.

**Any other pull request**, such as one from `/improve`: `/factory pr N` gives it the same review and status, so protected `main` accepts it. A small change gets a light review, without runs.

## Who does what

| Step | Who | Model | Leaves on GitHub |
|---|---|---|---|
| Request | You | | The issue, label `plan` |
| Plan | `planner` (`.claude/agents/planner.md`): reads only | Fable 5.2 | A comment: sort (small, major, local-only, needs-owner), scope, files, tests to write first, results expected to move, questions, then its reasoning |
| Approve | You, or the session if automatic | | The label `build` |
| Build | `builder` (`.claude/agents/builder.md`): edits and runs only in its worktree | Sonnet 5.5 | Commits on `factory/issue-N` and the pull request, whose description is its report: the failing tests before the fix, what it built, the checks, the effect on results |
| Gate | The pre-commit hook on each commit, then CI | | The check `gate` |
| Review | `change-reviewer` (`.claude/agents/change-reviewer.md`, factory mode): reads only | Opus 5.5 | A comment starting APPROVE or CHANGES REQUESTED, with its findings and reasoning; the status `factory-review` |
| Merge | You, or the session if automatic | | A merge commit on `main`; the issue closes |

The session itself, the orchestrator, writes no code. It moves the issue between the agents, makes the base and head engine runs the Reviewer compares, commits and pushes what the Builder leaves, and posts every comment.

## What each comment holds

```
### Planner · `claude-fable-5-2` · issue #12 · round 1
<the agent's report, word for word: the plan or verdict, then What I read, What I weighed,
 Decision and why, Doubts>
▸ Action log: 31 tool calls (Read 20, Grep 6, Glob 5), from the agent's transcript
<sub>Agent a1b2… · model read from its transcript · 4 min 10 s</sub>
```

`.claude/skills/factory/trail.py` builds it from the agent's own transcript (`~/.claude/projects/.../subagents/agent-<id>.jsonl`):

- **The report** is what the agent hands back at the end (its `SubagentHandback` call; failing that, its last text), as it wrote it. The session does not retell it. The action log counts each tool call once.
- **The model** in the header is the one the transcript shows. If any message came from another model, or the transcript is another agent's, no comment is posted.
- **The action log** lists the input of every tool call: each file read, each search and each command. It never includes what a call returned.
- **Masking:** paths are shown relative to the worktree, and the home folder, secrets and the protected folders' names are masked. The comment is cut to GitHub's 65,536 characters, starting with the action log.
- **Thinking:** Claude Code keeps no readable thinking in a transcript, so the reasoning on GitHub is what each agent writes in its "What I weighed" and "Decision and why" sections.

Every comment appears under your GitHub account. A hidden marker at its end, such as `<!-- factory:role=change-reviewer ... verdict=APPROVE -->`, lets the session resume from GitHub alone. Markers count only in comments you wrote, and the session refuses an issue someone else filed.

## Guardrails

- **The guard hook** (`.claude/hooks/guard_paths.py`) knows which agent makes each call. The three agents never run `gh` or a git command that writes, however it is wrapped (`env`, `bash -c`, a new line). The Builder edits only inside a factory worktree. Each of its commands must start with `cd` into its worktree, and may not move again, climb out with `..`, name a path outside the worktree or the home folder, or name a guardrail (`.claude/`, `.github/`, `tests/githooks/`, a `CLAUDE.md`). This is a check of the command's text, not a sandbox: a script the Builder writes could still reach further. So the session also checks afterwards that every edit in the Builder's transcript lies inside this issue's own worktree. In every checkout, `docs/spec/`, `inputs/<hash>/` and `runs/<run_id>/` take no Edit or Write, and no one pushes a branch onto `main` by a refspec such as `HEAD:main`.
- **Before each commit** the session checks the changed files again (`trail.py paths`) and refuses one that touches a guardrail or a locked folder.
- **The pre-commit hook** runs the full gate on each commit, so a commit exists only once the full suite and the control room's tests pass. CI runs the same gate again on Linux.
- **Branch protection on `main`**, once set as the runbook says: a pull request, the check `gate` and the status `factory-review` are required, and this applies to admins too. No approving review is required, because GitHub does not let you approve your own pull request; `factory-review` stands in for it. It records the Reviewer's verdict as the session posted it. It stops accidental merges, not deliberate ones.
- **Two models never meet on one role:** `tests/controls/test_factory.py` holds the three agent files to three different models, the ones `trail.py` checks.

## Setup, once

1. Install the [GitHub CLI](https://cli.github.com) and run `gh auth login` (GitHub.com, HTTPS, browser). Restart VS Code so that the session finds `gh`.
2. Use Claude Code 2.1.290 or later: older versions do not know Fable 5.2 or Opus 5.5. The VS Code extension updates itself; a `claude` on the PATH may be older (`claude update`).
3. `/factory` creates its five labels the first time it runs: `plan`, `build`, `auto`, `needs-owner` and `needs-human`.
4. Protect `main` and allow only merge commits. See [the runbook](../runbook.md#the-software-factory).

## Where it departs from the drafts

The two pages in this folder are the drafts the factory was built from: [the flow on GitHub Actions](draft-flow-github-actions.html) and [the request, the agents and the linter](draft-request-agents-linter.html). The build follows the second, one Claude Code session, with these differences:

- The agents run on Claude models only, one per role (Fable 5.2, Sonnet 5.5, Opus 5.5), where the second draft left the models open and the first ran each step as its own GitHub Actions job.
- The branch is `factory/issue-N`, and approval is a label on GitHub, as in the first draft, instead of a word typed into the session.
- The Builder does not commit: the session commits what it leaves, so that the pre-commit hook's full gate, about 11 minutes, can run in the background. The red-test evidence is in the Builder's report rather than in a commit of its own, because the hook refuses a commit whose tests fail.
- The Reviewer does not rerun the full gate. It reads the gate the commit passed, and compares runs the session made at the base and at the head.
- No CI job refuses a pull request that touches `.claude/`, `.github/` or `CLAUDE.md`. The guard hook stops the Builder editing them, the session refuses to commit them, and an automatic merge never takes them.
- `ruff format --check` is still not in the gate, as the second draft notes.
