# The software factory

A change you file as a GitHub issue is planned, built and reviewed by three Claude Code agents. The Builder runs on a model of its own, so that no model reviews code it wrote. One Claude Code session drives them with `/factory N`, and every agent leaves its plan or findings, the grounds for them, and a log of what it did on the issue or the pull request. You approve the plan and merge on GitHub, or say at the start that approvals are automatic.

The orchestrator's exact steps are in [`.claude/skills/factory/SKILL.md`](../../.claude/skills/factory/SKILL.md). [The flowchart](factory-flowchart.html) shows the whole flow on one A3 landscape page, for screen or print. The root README shows it as a picture, `factory-flowchart.png`. After changing the page, make the picture again from its bare view (`#png`), which is the sheet alone:

```
"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" --headless=new --hide-scrollbars --force-device-scale-factor=2 --window-size=1587,1122 --screenshot="C:/projects/stresstest_repo/docs/factory/factory-flowchart.png" "file:///C:/projects/stresstest_repo/docs/factory/factory-flowchart.html#png"
```

## Using it

1. **Start from your idea:** run `/factory new <your idea>` in Claude Code (the VS Code extension, from a checkout of `main`).
   - The session reads what places the change and asks you what it cannot find: how to check it is done, whether results may move, what to leave alone, and manual or automatic approvals.
   - It shows you the whole issue, and only on your yes files it on GitHub, under your account, with the label `plan`.
   - The Planner then plans it at once.
   - Or **file the issue yourself** with the form "Change request" (`.github/ISSUE_TEMPLATE/change-request.yml`), then run `/factory N`.
   - Either way the issue has What, Why, Kind, Results, IDs, Done when, Out of scope and Approvals. It holds one change, and "Done when" is a check a machine can run.
2. **The plan** appears on the issue as the Planner's comment.
3. **Approve** by adding the label `build` to the issue, then run `/factory N` again. To change the plan instead, comment on the issue and run `/factory N`: the Planner plans again with your comment.
4. The Builder builds on the branch `factory/issue-N`, the session opens the pull request, and the Reviewer's verdict appears on it with the status `factory-review`. The issue gets a short summary ([below](#the-summary-on-the-issue)): the verdict, the risk and what happens next, one line from the Reviewer, a line per check, and links to every report. For a change to a page (the control room, or an HTML page under `docs/`), the session first screenshots it in light, dark and mobile views and measures the colours the browser computes; the Reviewer opens every screenshot before it judges, and the measured table goes into the evidence comment on the pull request ([visual check](#the-visual-check)). On CHANGES REQUESTED the Builder fixes and the Reviewer looks again, twice at most; then the label `needs-human` stops it.
5. **Merge** the pull request on GitHub once `gate` and `factory-review` are green. If `main` has moved since the review, run `/factory N` first: it brings `main` into the branch and has it reviewed again ([below](#many-issues-at-once)).

**Automatic approvals.** Choose "Automatic" under Approvals in the form, or run `/factory N --auto`. The session then approves the plan and merges the pull request itself, but only when the plan has no questions and is small or major, the CI gate is green, the Reviewer approves, finds that the change did what was asked and judges its risk low or medium, results moved only as planned, `main` has not moved since the review (if it has, the session refreshes the branch and reviews it again first), no other issue is merging, and no guardrail changed: a change to `.claude/`, `.github/`, the git hooks, a `CLAUDE.md`, `docs/spec/` or an input set, or to the gate's own rules (`pyproject.toml`, `uv.lock`, `tests/ci_gate.py`, `tests/traceability.py`, `tests/conftest.py`, `tests/controls/`), is always merged by you.

The project's settings let the factory's `gh` and git commands run without asking. They do not cover `uv sync`, `mkdir`, the visual check (`uv run --script .claude/skills/factory/visual.py`) or the Builder's checks (`uv run pytest`, `ruff`, `lint-imports`), which run code the Builder wrote. So if your session's permission mode asks before running commands, an automatic run can still stop at a prompt. Whether to allow those too is your decision ([TODO](../../TODO.md)).

**Any other pull request**, such as one from `/improve`: `/factory pr N` gives it the same review and status, so protected `main` accepts it. A small change gets a light review, without runs.

## Many issues at once

Each issue has its own worktree, branch and session, so you can have several in flight: open one Claude Code session per issue and run `/factory N` in each. Plan as many as you like, since the Planner only reads; build two or three at a time, because each commit runs the full gate on every core and several agents at once reach the usage limit.

What one issue merges, the others did not see. Four rules keep `main` consistent:

- **Refresh.** When `main` has moved past a pull request's head, `/factory N` merges `main` into the branch before it reviews or merges it (never a rebase). Files the merge cannot join go to the Builder, which keeps what both sides meant. The traceability matrix and the source register are written again from the merged code after every refresh, never joined by hand. A conflict in a guardrail or the gate's own rules, `uv.lock` among them, stops with `needs-human`. The new head then passes the gate, is compared with a run on the new `main`, and is reviewed again: the `factory-review` status belongs to one commit. A refresh is not a round of changes.
- **One merge at a time.** The label `merging` marks the issue being merged automatically; any other approved issue waits until it is gone. Just before it merges, the session checks once more that `main` has not moved; if it has, it lets go and the next `/factory N` refreshes. If a session stops while it holds the label, remove it yourself.
- **One change that moves results at a time.** Two changes that each move results as planned can move them differently together, with no conflict for git to show. So an issue whose plan does not say results "must not move" (and is not small) waits to build while another such issue has the label `build`. One whose build has started (it has reserved its numbers) goes before one that has not; between two alike, the lower number. Issues that keep results build beside it. An issue stopped with `needs-owner` or `needs-human` holds nothing; to free the lane from any other, remove its label `build`.
- **Reserved numbers.** When its build starts, each issue reserves three assumption numbers and two conflict numbers in `docs/assumptions.md` that no other open issue holds, posted as a note on the issue; the Builder uses only those. Two branches that each added an A51 would merge without a conflict and leave two A51s. Numbers left unused stay as gaps.

With manual approvals the rules hold the same way: run `/factory N` once more before you merge, and it refreshes the branch if `main` has moved.

## Who does what

| Step | Who | Model | Leaves on GitHub |
|---|---|---|---|
| Request | You, or the session with you (`/factory new`) | | The issue, label `plan` |
| Plan | `planner` (`.claude/agents/planner.md`): reads only | Opus 5.5 | A comment: sort (small, major, local-only, needs-owner), scope, files, tests to write first, results expected to move, questions, then the options it considered and the grounds for its decision |
| Approve | You, or the session if automatic | | The label `build` |
| Build | `builder` (`.claude/agents/builder.md`): edits and runs only in its worktree | Sonnet 5.5 | Commits on `factory/issue-N` and the pull request, whose description is its report: the failing tests before the fix, what it built, the checks, the effect on results |
| Gate | The pre-commit hook on each commit, then CI | | The check `gate` |
| Evidence | The session (`trail.py evidence`; `visual.py` for a change to a page) | | A comment with the gate the head passed and, for a page, the colours and contrast the browser measured in each view; the screenshots stay in `C:/tmp/factory/issue-N/context/visual/` |
| Review | `change-reviewer` (`.claude/agents/change-reviewer.md`, factory mode): reads only | Opus 5.5 | A comment starting APPROVE or CHANGES REQUESTED, with the risk, whether it did what was asked, for a page its visual check, its findings and their grounds, and the files and rows changed; its summary on the issue; the status `factory-review` |
| Merge | You, or the session if automatic | | A merge commit on `main`; the issue closes |

The session itself, the orchestrator, writes no code. It moves the issue between the agents, makes the base and head engine runs the Reviewer compares and the screenshots of a changed page, commits and pushes what the Builder leaves, and posts every comment.

## The visual check

A change to how a page looks is proven by looking at the page, not by tests that parse its stylesheet (A49). `trail.py paths` lists the pages a change touches: `control_room` for any file in `control_room/` but its tests and README, and each changed HTML file under `docs/` outside `docs/spec/`. Before the review, the session runs

```
uv run --script .claude/skills/factory/visual.py --root <worktree> --out <context>/visual --page control_room
```

- **What it makes:** for each page, three views: light and dark at 1280×800, and a 390×844 phone in light. Each view gives a screenshot of the screen and one of the whole page. For every visible text it records the colour and background the browser computed and their WCAG contrast, and it notes a page wider than the screen and the page's script errors. `checks.json` holds it all; `checks.md`, the summary, goes into the evidence comment on the pull request.
- **What it needs:** uv and an installed Edge or Chrome. uv fetches Playwright the first time, from the dependency the script names itself; the project's environment and `uv.lock` do not change, and no browser is downloaded. For the control room it starts that worktree's own room on a free port and stops it afterwards.
- **What the Reviewer does:** reads `checks.md`, opens every screenshot, and reports `Visual check: passed`, `failed` or `not needed`. A page change passes `factory-review` only with `passed`. The script measures and fails nothing; text below AA is listed for the Reviewer to weigh.
- **What it does not show:** the control room as it stands after its first step. The room shows one of its five steps at a time, and the check sees the page as it opens, so a change to the run or outcomes steps does not appear; the Reviewer judges such a change from the diff (TODO). A page the change removed is noted, not shown.
- **If it cannot run** (exit 5 with its reason: no browser, the room does not start, the browser fails on a page), the session posts its message, adds `needs-human` and stops.
- The screenshots stay on your machine, in `C:/tmp/factory/issue-N/context/visual/`, and are not posted.

## The summary on the issue

The Reviewer's summary is what you read first, so it is short:

```
### APPROVED · Low risk · Automatically merged

Yellow title background implemented in both colour schemes.

➖ The gate skipped the test suites: a small change
✅ Visual check passed: light, dark and mobile
✅ No engine code changed
✅ No numerical impact
✅ Did all that was asked

2 files · +31 / −3 · 14 min 12 s

[Plan] · [Implementation] · [Review] · [Evidence]
▸ The Reviewer's summary and its check against the request
▸ What changed, as git counts it
```

- **The head:** the verdict, the risk the Reviewer judged, and what happens next: ready for you to merge, high risk (you review and merge), it touches a guardrail or the gate's own rules (you merge), sent back to the Builder, stopped and why, or automatically merged. With approvals automatic, the summary waits until the merge is done or stopped, so that its head says which.
- **The sentence** is the Reviewer's `In one line:`.
- **The checks:** the tests passed, counted from pytest's own summary lines in the gate's log (a change outside the small-change list shows "✅ 1062 tests passed, and 255 in the control room"), or that the gate skipped them for a small change, as here; the visual check, for a page only; whether any file in `src/stress/` or `foundation/` changed; whether results moved; whether it did all that was asked. ✅ is fine, ➖ was skipped by rule, ⚠️ is for you to look at, ❌ is a failure, ❔ means not given.
- **The size and time:** files and rows as git counts them, and the time from the factory's first comment on the issue.
- **The links:** the Planner's comment, the pull request (whose description is the Builder's report), the Reviewer's comment and the evidence comment: the gate the head passed, in the hook's words, and the visual check's table for a page.
- **Folded:** the Reviewer's Summary and Against the request sections, word for word, and git's table of files.

## What each comment holds

```
### Planner · `claude-opus-5-5` · issue #12 · round 1
<the agent's report, word for word: the lines before its first section, then each section, shown as
 written when you act on it (the Planner's Plan, the Builder's Effect on results and Deviations from
 the plan, the Reviewer's Findings) and folded behind a collapsed heading otherwise>
▸ Action log: 31 tool calls (Read 20, Grep 6, Glob 5), from the agent's transcript
<sub>Agent a1b2… · model read from its transcript · 4 min 10 s</sub>
```

`.claude/skills/factory/trail.py` builds it from the agent's own transcript (`~/.claude/projects/.../subagents/agent-<id>.jsonl`):

- **The report** is what the agent hands back at the end (its `SubagentHandback` call; failing that, its last text), as it wrote it. The session does not retell it. Folding moves no word: a folded section's heading becomes the label you click. The action log counts each tool call once.
- **The model** in the header is the one the transcript shows. If any message came from another model, or the transcript is another agent's, no comment is posted.
- **The action log** lists the input of every tool call: each file read, each search and each command. It never includes what a call returned.
- **Masking:** paths are shown relative to the worktree, and the home folder, secrets and the protected folders' names are masked. The comment is cut to GitHub's 65,536 characters, starting with the action log.
- **Thinking:** the factory never asks for an agent's internal thinking and never reads it; Claude Code keeps none readable in a transcript. Each agent is asked for a plan or findings and the grounds for them, in its "Options considered", "Decision and its grounds" and "Risks and open points" sections. Wording that asked the Planner for "its reasoning" got it stopped by safeguards on issue #2 (12 December 2026), and `tests/controls/test_factory.py` keeps that wording out of the agent files.

Every comment appears under your GitHub account. A hidden marker at its end, such as `<!-- factory:role=change-reviewer ... verdict=APPROVE -->`, lets the session resume from GitHub alone. Markers count only in comments you wrote, and the session refuses an issue someone else filed.

## Guardrails

- **The guard hook** (`.claude/hooks/guard_paths.py`) knows which agent makes each call.
  - **The three agents** never run `gh`: the hook refuses `gh`, or `gh.exe` by its full path, followed by any word, wherever it stands in a command. Of git they run only the commands that read, such as `status`, `diff`, `log`, `show`, `branch --list 'factory/*'`, `remote -v`: anything else is refused, git aliases included.
  - **The Builder** edits only inside a factory worktree, judged by where the path leads once `..` is resolved. Each of its commands must start with `cd` into its worktree. After that it may not move again (no `cd`, `cd -`, `pushd` or the like anywhere, only a test name after `pytest -k`), climb out with `..` (or `dirname`, `Split-Path`), or name any of these: an absolute path outside the worktree (`C:/...`, `/c/...`, `/tmp/...`, `//server/...`), the home folder (`~`) or an environment variable that holds a path (`$HOME`, `$TEMP`, `$VIRTUAL_ENV`, `$env:...`, `%APPDATA%`; any bash variable whose name starts with a capital, except `$PWD` and the shell's own such as `$LASTEXITCODE`), or a guardrail (`.claude/`, `.github/`, `tests/githooks/`, a `CLAUDE.md`).
  - **This is a check of the command's text, not a sandbox.** A script the Builder writes, or a wrapping the hook does not know, could still reach further. So after each round the session also checks that every edit in the Builder's transcript lies inside this issue's own worktree.
  - **For everyone, in every checkout:** `docs/spec/`, `inputs/<hash>/` and `runs/<run_id>/` take no Edit or Write. No push to GitHub (`origin`) is forced (`-f` in any option cluster, `--force...` or a `+` refspec), mirrors or prunes, or deletes any branch but a `factory/` one. None puts a branch onto `main` by a refspec such as `HEAD:main`, or carries anything beside a factory branch. Other remotes, such as the Heroku deploy, are not GitHub and keep their own rules. A plain `git push origin main` stays possible, for a merge you have permitted. Paths are judged where they lead, with `..` resolved and the trailing dots and spaces Windows drops dropped.
- **Before each commit** the session checks the changed files again (`trail.py paths`) and refuses one that touches a guardrail or a locked folder.
- **The pre-commit hook** runs the full gate on each commit, so a commit exists only once the full suite and the control room's tests pass. CI runs the same gate again on Linux.
- **Branch protection on `main`**, once set as the runbook says: a pull request, the check `gate` and the status `factory-review` are required, and this applies to admins too. No approving review is required, because GitHub does not let you approve your own pull request; `factory-review` stands in for it. It records the Reviewer's verdict as the session posted it. It stops accidental merges, not deliberate ones.
- **No model reviews code it wrote:** `tests/controls/test_factory.py` holds the three agent files to the models `trail.py` checks, and the Builder's to a model neither the Planner nor the Reviewer uses. The Planner and the Reviewer share Opus 5.5.

## Setup, once

1. Install the [GitHub CLI](https://cli.github.com) and run `gh auth login` (GitHub.com, HTTPS, browser). Restart VS Code so that the session finds `gh`.
2. Use Claude Code 2.1.290 or later: older versions do not know Opus 5.5. The visual check needs Edge or Chrome installed; Windows has Edge. The VS Code extension updates itself; a `claude` on the PATH may be older (`claude update`).
3. `/factory` creates its six labels the first time it runs: `plan`, `build`, `auto`, `needs-owner`, `needs-human` and `merging`.
4. Protect `main` and allow only merge commits. See [the runbook](../runbook.md#the-software-factory).

## Where it departs from the drafts

The two pages in this folder are the drafts the factory was built from: [the flow on GitHub Actions](draft-flow-github-actions.html) and [the request, the agents and the linter](draft-request-agents-linter.html). The build follows the second, one Claude Code session, with these differences:

- The agents run on Claude models only (the Planner and the Reviewer on Opus 5.5, the Builder on Sonnet 5.5), where the second draft left the models open and the first ran each step as its own GitHub Actions job.
- The branch is `factory/issue-N`, and approval is a label on GitHub, as in the first draft, instead of a word typed into the session.
- The Builder does not commit: the session commits what it leaves, so that the pre-commit hook's full gate, about seven minutes, can run in the background. The red-test evidence is in the Builder's report rather than in a commit of its own, because the hook refuses a commit whose tests fail.
- The Reviewer does not rerun the full gate. It reads the gate the commit passed, and compares runs the session made at the base and at the head.
- No CI job refuses a pull request that touches `.claude/`, `.github/` or `CLAUDE.md`. The guard hook stops the Builder editing them, the session refuses to commit them, and an automatic merge never takes them, nor a change to the gate's own rules.
- `ruff format --check` is still not in the gate, as the second draft notes.
