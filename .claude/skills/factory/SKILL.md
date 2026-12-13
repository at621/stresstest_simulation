---
name: factory
description: Take one GitHub issue through the software factory. The Planner (Opus 5.5) plans it, the owner approves on GitHub, the Builder (Sonnet 5.5) builds it in a worktree, the session opens the pull request, and the Reviewer (change-reviewer, Opus 5.5) reviews it; every agent's report and action log is posted on the issue or the pull request. Also shapes a new issue with the owner and files it (new <idea>), and reviews any pull request (pr N). Typed by the user only, as /factory N, /factory N --auto, /factory new <idea> or /factory pr N.
argument-hint: "N | N --auto | new <idea> | pr N"
disable-model-invocation: true
---

# The software factory

`$ARGUMENTS` is `N` (issue N), `N --auto` (the same, with approvals automatic), `new <idea>` (shape an issue from the owner's idea with them, file it, then go on as for `N`), or `pr N` (review pull request N only).

You are the **orchestrator**. Three agents do the work: `planner`, `builder` and `change-reviewer`. The Builder runs on a model of its own, so that no model reviews code it wrote; the Planner and the Reviewer share Opus 5.5. You move the issue between them, and you alone write to git and GitHub. GitHub holds the state: labels, the pull request and hidden markers in the comments; `trail.py` reads them and tells you the next step, so a run can stop and resume.

## Ground rules

- **Never write code, tests or docs yourself, and never fix what an agent left.** If an agent fails, send it back or stop.
- **Never retell an agent.** Its comment is built by `trail.py` from its own transcript: the report it handed back, word for word, its model, its action log. You pass an agent the issue, the plan and earlier reports as files or verbatim text, with only the fixed lines below around them. Never tell the Reviewer what to conclude.
- **Never pass `model` to the Agent tool**; each agent's file names its model, and `trail.py` refuses a comment (exit 3) if the transcript shows another. On exit 3, post nothing and stop: tell the user which model ran.
- **Post every text with `--body-file`**, never inline: the guard hook blocks a command that names a protected folder, and an agent's text may.
- **Trust only the owner.** The owner is `gh api user --jq .login`. `trail.py` refuses an issue someone else filed and ignores markers in anyone else's comments.
- **Merge only** when the owner chose automatic approvals at the start, and only after every check in [merge](#merge). Otherwise the owner merges on GitHub.
- **Long commands run in the background** (`run_in_background`): a commit (its hook runs the full gate, about seven minutes) and waiting for CI. A foreground command is cut at 10 minutes.
- **Git in the worktree** runs as `cd $W && git ...`, in the forms below: the project's settings allow those, and the `gh` commands below, without a prompt. `uv sync`, `mkdir` and the Builder's own checks are not allowed there, so a session whose permission mode asks may stop at a prompt even with approvals automatic.
- Ask nothing in the middle of a run: when something needs the owner, say so on GitHub (a note and the label `needs-owner` or `needs-human`) and stop.

## Names

Run everything from the repository root of this session.

| Name | Value |
|---|---|
| `T` | `py -3 -I .claude/skills/factory/trail.py` |
| `F` | `C:/tmp/factory/issue-N` (for `pr N`: `C:/tmp/factory/pr-N`) |
| `W` | `$F/worktree`: the branch `factory/issue-N`, where the Builder works |
| `C` | `$F/context`: the files the agents read and the comments before they are posted |
| `S` | this session's id, `${CLAUDE_SESSION_ID}` |
| hash | the input set the checkout names in its root `CLAUDE.md` ("current input set `...`"): read it in `W` |
| run | `cd $W && uv run stress run --inputs inputs/<hash> --scenarios baseline,adverse --variant core`; its folder is the line `folder runs/...` it prints |
| agent id | the id the Agent tool returns for the agent just called. If it gives none, use `latest:<role>` with `--session $S`. |

## Each time

For `new <idea>`, do [new](#new) first: it files the issue and gives you N.

1. `gh auth status`. If gh is missing or signed out, stop and tell the user to install the GitHub CLI and run `gh auth login`.
2. `git config --get core.hooksPath` must name `tests/githooks` (the commit gate). If it does not, stop and tell the user (`docs/runbook.md`, Gates).
3. `mkdir -p $C`.
4. Once per repository: if `gh label list` lacks them, create the labels `plan`, `build`, `auto`, `needs-owner`, `needs-human` and `merging` (`gh label create <name> --description ...`).
5. If the user typed `--auto` and the issue has no `auto` label: add it (`gh issue edit N --add-label auto`) and post a note ("The owner started /factory with --auto: approvals are automatic for this issue.") with `$T note`.
6. Read the state into `C`:
   - `gh issue view N --json number,title,body,labels,author,state,comments > $C/issue.json`
   - `gh pr view factory/issue-N --json number,state,headRefOid,author,body,comments,url > $C/pr.json`; if there is no pull request, leave `--pr` out below.
   - `gh issue list --state open --label build --limit 200 --json number,labels,author,state,comments > $C/others.json`: the issues being built, for the merge lock, the lane for changes that move results, and the reserved numbers ([Many issues at once](#many-issues-at-once)).
   - With a pull request open: `git fetch origin`, then `cd $W && git merge-base --is-ancestor origin/main <headRefOid>`. If it exits 1, main has moved past the head: add `--behind` below.
7. `$T next --issue $C/issue.json --pr $C/pr.json --others $C/others.json --owner <owner>` (with `--behind` when it applies) prints `{"step": ..., "reason": ...}`. Do that step, then go back to 6, until the step is `wait`, `ready`, `stop`, `done` or `refuse`: then tell the user the step, its reason and the link, and end.

The step `stop` with a reason starting `needs-human` or `needs-owner`: add that label if it is missing, then end.

The step `done` after an automatic merge: if the last review round kept its summary (`$C/summary-R.md`) and the issue has no Reviewer's summary for that head (a `review-summary` marker with its `sha`), the session stopped between the merge and the summary. Restate it as merged and post it, as in [merge](#merge), then end.

## new

`new <idea>`: shape the issue with the owner, file it, and go on at once. You draft; you do not plan: the files, the tests and the approach are the Planner's. Nothing reaches GitHub before the owner says yes to the full draft.

1. Each time steps 1, 2 and 4 (gh signed in, the commit hook set, the labels there), then `mkdir -p C:/tmp/factory/drafts`.
2. **Read** the idea, the root `CLAUDE.md`, `TODO.md` (the item may be described there already) and `.github/ISSUE_TEMPLATE/change-request.yml`. Then only what places the change: the requirement or AT IDs (Grep in `docs/spec/EBA_2027_Credit_Portfolio_Stress_Test_Requirements.md`), the design step (`docs/stress-engine-code-flow.html`), the code and tests involved. Never read or name the protected folders.
3. **Ask** the owner with `AskUserQuestion`, at most two rounds, only what the reading did not settle: what must be true when it is done, whether results may move, what is out of scope, and manual or automatic approvals.
4. **Shape** the draft by the form's rules:
   - One change per issue. If the idea holds two, say so and draft the first; the other is another `/factory new`.
   - Title: verb first, one change, one line of at most 72 characters. It may hold backticks and quotes: it never passes through a shell.
   - Done when: a check a machine can run, such as a test that must pass, or a command and the result it must give. For how a page looks, what the screenshots of the visual check must show (for example "the title sits on a yellow band in the light, dark and mobile views"), not a test that parses the stylesheet.
   - Kind: `small` or `major` by the root `CLAUDE.md`, or `not sure`. Results: `must not move`, unless the owner said they may; then say under What where they may move. IDs: those you found.
   - Do not file a change the factory cannot build: one that needs a new input set (the parameter set, the scenario library or the generator), or touches what the Builder may not change: `.claude/`, `.github/`, `tests/githooks/`, a `CLAUDE.md`, `docs/spec/`, an input set or a run folder. Tell the owner so, suggest `/improve`, and end.
5. **Write**, with the Write tool, the title alone to `C:/tmp/factory/drafts/<slug>.title` and the body to `C:/tmp/factory/drafts/<slug>.md`, in the shape GitHub gives a form-filed issue: the headings `### What`, `### Why`, `### Kind`, `### Results`, `### IDs`, `### Done when`, `### Out of scope`, `### Approvals` in that order, each followed by a blank line and its value, `_No response_` where there is none, the dropdown values exactly as the form offers them, and no other `###` heading. `$T form --body C:/tmp/factory/drafts/<slug>.md --title-file C:/tmp/factory/drafts/<slug>.title --out C:/tmp/factory/drafts/<slug>.json` must print `"ok": true` and writes that JSON file, the issue as GitHub's API takes it; on exit 4 fix what it lists, and check again.
6. **Show** the owner the title and the whole body, then ask with `AskUserQuestion`, "File this issue on GitHub?": file it / change it (back to 4 with their words) / drop it. Only on "file it": `gh api -X POST repos/<owner>/<repo>/issues --input C:/tmp/factory/drafts/<slug>.json --jq .html_url`. The title and body travel inside the JSON file, so no shell reads them and GitHub gets them exactly as the owner approved them, with the label `plan`. It prints the issue's link, whose last number is N. Tell the owner the link.
7. **Go on** with [Each time](#each-time) for issue N, from step 3. Its first step is `plan`; with manual approvals the run ends at `wait`, with automatic ones it goes on to the end.

## plan

1. The worktree. If `W` does not exist: `git fetch origin`, `git worktree add -b factory/issue-N $W origin/main`, `cd $W && git branch --unset-upstream`, `cd $W && uv sync --frozen`. If it exists and the branch has no commit of its own, `git fetch origin` and `cd $W && git merge --ff-only origin/main`.
2. `$T issue --json $C/issue.json --out $C/issue.md`. If `missing` is not empty, post a note naming the missing fields, add `needs-owner`, stop.
3. Call the `planner` agent with exactly:
   > Plan issue #N. Your worktree of main is `<W>`; read there. The issue follows as the owner wrote it, then any comments the owner wrote after the last plan.
   >
   > <the text of `$C/issue.md`, then those comments>
4. `$T comment --role planner --agent-id <agent id> --issue N --round <plans so far + 1> --root $W --out $C/plan-comment.md`, then `$T report --agent-id <same> --out $C/plan.md`, then `gh issue comment N --body-file $C/plan-comment.md`.
5. If the printed `sort` is `needs-owner` or `local-only`, add `needs-owner` and stop. A `local-only` change needs a new input set, which stays on the owner's machine.

## approve

Only when `next` says so (approvals automatic). If the plan's `questions` are not `none`, or its sort is not `small` or `major`, add `needs-owner` and stop. Otherwise post a note ("Plan approved automatically: sort <sort>, no questions.") and `gh issue edit N --add-label build`.

## build

Round `R` is 1 for the first build and one more for each send-back (`fix`).

1. First round only: `cd $W && git rev-parse HEAD > $C/base.txt`. Unless the plan's sort is `small`, make the **base run** and write its folder to `$C/base-run.txt`. Then the **reserved numbers**: `$T ids --assumptions $W/docs/assumptions.md --issue $C/issue.json --others $C/others.json --owner <owner>` prints `{"ids": ..., "new": ...}`. If `new` is true, post a note ("Reserved for this issue: assumptions and conflicts <ids>.") made with `$T note --ids <ids>`, so that no other issue takes them.
2. Call the `builder` agent with exactly:
   > Build issue #N, round R. Your worktree is `<W>`; the input set is `inputs/<hash>`; the baseline run is `runs/<base run>` (or: no baseline run, small change). New assumptions and conflicts in `docs/assumptions.md` take only the numbers reserved for this issue: <ids>. The issue, the approved plan and, from round 2, the Reviewer's findings or the gate's failure follow verbatim.
   >
   > <`$C/issue.md`> <`$C/plan.md`> <round 2 on: `$C/review.md` or `$C/gate-failure.txt`>
3. `$T comment --role builder --agent-id <agent id> --issue N --round R --root $W --out $C/build-R.md` and `$T report ... --out $C/builder.md`.
   - If `outside` is not empty, the Builder edited files outside this issue's worktree: post a note naming them, add `needs-human`, stop.
   - If `outcome` starts with `BLOCKED`, post the comment (on the pull request if there is one, else on the issue), add `needs-owner`, stop.
4. `cd $W && git add -A`, `cd $W && git diff --cached --name-only > $C/changed.txt`, `$T paths --files $C/changed.txt`. If nothing changed, or `guarded` is not empty: `cd $W && git reset`, post the comment and a note naming the files, add `needs-human`, stop.
5. Write `$C/commit.txt`: the Builder's `commit` subject, a blank line, `Factory: issue #N, round R.`, a blank line, `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Run `cd $W && git commit -F $C/commit.txt > $C/commit-R.log 2>&1` **in the background** and wait for it.
6. If the commit failed, its hook refused it: put the last 60 lines of the log into `$C/gate-failure.txt`. The first time in a round, call the builder again (step 2, same round, with the failure) and commit again; the second time, post a note with the failure, add `needs-human`, stop.
7. `$C/gate.txt`, in the hook's own terms. If the log has "small change, full test suite skipped": "Commit <sha> passed the pre-commit gate for a small change on this machine: the O1 check, ruff, the import rules and the traceability check; the test suites were skipped." Otherwise: "Commit <sha> passed the pre-commit gate on this machine: the O1 check, ruff, the import rules, the full test suite and the control room's tests." Then the log's lines that end a test run or say the suites were skipped (`grep -E ' in [0-9.]+s|small change, full test suite skipped' $C/commit-R.log`): pytest's summary lines, whose counts the issue's summary shows.
8. `cd $W && git push -u origin factory/issue-N`. Round 1: write `$C/pr-body.md` as `Closes #N` and a blank line followed by `$C/build-1.md`, then `$T pull --issue $C/issue.json --body $C/pr-body.md --branch factory/issue-N --out $C/pr-new.json` and `gh api -X POST repos/<owner>/<repo>/pulls --input $C/pr-new.json --jq .html_url`: the pull request takes the issue's title word for word, without a shell reading it. Later rounds: `gh pr comment <pr> --body-file $C/build-R.md`.

## fix

The same as build, with the next round and the Reviewer's last report in `$C/review.md`.

## refresh

Main has moved past the head: the head was built and reviewed against a main that is gone. Bring main into the branch, gate it and review it again. A refresh is not a round of changes. `K` counts the refreshes of this issue.

1. `git fetch origin`, then `cd $W && git merge --no-commit --no-ff origin/main > $C/refresh-K.log 2>&1`. Never rebase: `main` takes merge commits only, and no push is forced.
2. `cd $W && git diff --name-only --diff-filter=U > $C/conflicts.txt`, then `$T conflicts --files $C/conflicts.txt` prints `generated`, `guarded` and `other`.
3. If `guarded` is not empty (a guardrail, a locked folder or the gate's own rules, `uv.lock` among them): `cd $W && git merge --abort`, post a note naming the files, add `needs-human`, stop.
4. If `other` is not empty, call the `builder` agent with exactly:
   > Refresh issue #N, refresh K. Your worktree is `<W>`; the input set is `inputs/<hash>`. Merging main into the branch left conflicts in the files below. Resolve them as your Refresh round says. The issue and the approved plan follow verbatim.
   >
   > <the `other` files, one per line> <`$C/issue.md`> <`$C/plan.md`>

   Then `$T comment --role builder --agent-id <agent id> --issue N --round refresh-K --root $W --out $C/refresh-K.md`, with `outside` and `BLOCKED` handled as in [build](#build) step 3, and `gh pr comment <pr> --body-file $C/refresh-K.md`.
5. If `generated` is not empty: `cd $W && git checkout --theirs -- <each file>`. Then, after every refresh, conflict or not: `cd $W && uv run python -m tests.traceability`, which writes the traceability matrix and the source register again from the merged code and tests; both sides may have changed them where git joins them cleanly, and a stale file fails the gate.
6. `cd $W && git add -A`, `cd $W && git diff --cached --name-only > $C/changed.txt`, `$T paths --files $C/changed.txt --root $W`. If `markers` is not empty, conflict markers are left: `cd $W && git merge --abort`, post a note naming the files, add `needs-human`, stop.
7. Write `$C/commit.txt`: `Merge main into factory/issue-N`, a blank line, `Factory: issue #N, refresh K.`, and, if the Builder resolved files, a blank line and `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Commit **in the background** as in [build](#build) step 5. If the hook refuses it, send the Builder the failure once (step 4, with the gate's failure in place of the conflicts) and commit again; the second time, post a note with the failure, add `needs-human`, stop. Write `$C/gate.txt` as in build step 7.
8. `cd $W && git merge-base origin/main HEAD > $C/base.txt`. Unless the change is small, make a new **base run** on that commit: `cd $W && git checkout --detach <base>`, the run, `cd $W && git checkout factory/issue-N`; write its folder to `$C/base-run.txt`.
9. Push the branch as in [build](#build) step 8, then post a note on the pull request made with `$T note --sha <new head>`: "Refreshed onto main <origin/main sha>: <the number of files> in conflict, <none, resolved by the Builder, regenerated>." The next step is `review`, of the new head against the new main.

## review

1. `head` = `cd $W && git rev-parse HEAD`; `base` = `$C/base.txt`. Changed files: `cd $W && git diff --name-only --no-renames <base>...HEAD`; `$T paths` tells whether the change is small, and which pages it changes (`ui`). Their size: `cd $W && git diff --numstat --no-renames <base>...HEAD > $C/numstat.txt`. With `--no-renames` git names a renamed file twice, removed and added, in both lists alike.
2. Unless it is small, make the **head run**.
3. If `ui` is not empty, make the **visual evidence**: `uv run --script .claude/skills/factory/visual.py --root $W --out $C/visual --page <page>`, with one `--page` for each page `ui` lists, **in the background**. It screenshots each page in light, dark and mobile views with the installed Edge or Chrome and measures the colours the browser computes; the first time, uv fetches Playwright. On any exit but 0 it could not (5 when it says why): post a note with its message, add `needs-human`, stop. A page the change removed is noted in `checks.md`, not shown.

4. The **evidence**, for every change, on the pull request: `$T evidence --issue N --round <reviews so far + 1> --sha <head> --gate $C/gate.txt --visual $C/visual/checks.md --out $C/evidence-R.md` (`--visual` only when the visual check ran), then `gh pr comment <pr> --body-file $C/evidence-R.md`, which prints the evidence's link.
5. Call the `change-reviewer` agent with exactly:
   > Factory mode. Pull request #<pr> for issue #N. Worktree: `<W>`. Context folder: `<C>`. Base commit: `<base>`. Base run: `runs/<base run>`. Head run: `runs/<head run>`. Visual evidence: `<C>/visual`.

   (For a small change: "Small change: no runs." in place of the two runs. When `ui` is empty: "Visual evidence: none, no page changed.")
6. `$T comment --role change-reviewer --agent-id <agent id> --issue N --round <reviews so far + 1> --sha <head> --numstat $C/numstat.txt --root $W --out $C/review-R.md`, and `$T report ... --out $C/review.md`. `gh pr comment <pr> --body-file $C/review-R.md` prints the comment's link.
7. The status that protection on `main` requires: `gh api -X POST repos/<owner>/<repo>/statuses/<head> -f state=<success if the printed passes is true, else failure> -f context=factory-review -f "description=Reviewer claude-opus-5-5: <verdict>, risk <risk>" -f target_url=<the comment's link>`. `passes` is true only for APPROVE with a risk and `Did what was asked: yes`, and, for a change to a page, `Visual check: passed`. A report with no verdict counts as failure: add `needs-human`, stop. So does an APPROVE that does not pass: post a note naming what the printed `lacks` lists, or that it did not do all that was asked, add `needs-human`, stop.
8. The summary on the issue, short enough to read at a glance: `$T summary --agent-id <same> --issue N --pr <pr> --round <same round> --sha <head> --link <the comment's link> --evidence <the evidence's link> --numstat $C/numstat.txt --gate $C/gate.txt --issue-json $C/issue.json --pr-json $C/pr.json --owner <owner> --root $W --out $C/summary-R.md`, with `--auto` when approvals are automatic, and with `--state stopped --reason "two rounds of changes did not settle the review"` for a third CHANGES REQUESTED. It prints the `state`, what happens next. If it is `merging`, keep the file for [merge](#merge) and post nothing now: the summary goes on the issue when the merge is done or stopped, with that in its head. Otherwise `gh issue comment N --body-file $C/summary-R.md`. On exit 4 the report lacks a part the summary quotes: post a note naming it, add `needs-human`, stop.

## ready

Once per head: if the pull request has no Orchestrator note whose marker carries this head (`sha=<head>`), post one with `$T note --sha <head>`: the verdict and round, the results line, the risk, and "Ready to merge: the gate and factory-review must be green." If the step's reason names the risk (high, or none given), add "Risk high: the owner reviews it and merges it by hand.", or for no risk "No risk given: the owner reviews it and merges it by hand." Tell the user the link.

## merge

Only with approvals automatic. Only one issue merges at a time: before the checks, take the lock. `gh issue edit N --add-label merging`, read `$C/others.json` again as in [Each time](#each-time) step 6, and if another issue also carries `merging` and its number is lower, `gh issue edit N --remove-label merging` and end with `wait`. Remove `merging` again (`gh issue edit N --remove-label merging`) when the merge is done or stopped.

Every check must hold. If one fails, post a note naming it; if the review kept its summary for the merge (`$C/summary-R.md` of the last review round) and the issue has no Reviewer's summary for this head yet, also `$T restate --in $C/summary-R.md --state stopped --reason "<the check that failed>" --out $C/summary-final.md` and `gh issue comment N --body-file $C/summary-final.md`. Then add `needs-human`, stop.

1. The Reviewer's last report says `APPROVE`, `Did what was asked: yes`, `Risk:` low or medium and `Results moved: none` or `as planned`, and its summary is in `$C/summary-R.md`, kept for the merge. A high-risk change is never merged automatically: `next` gives `ready` for it, and the owner reviews and merges it.
2. `$T paths` on `cd $W && git diff --name-only origin/main...HEAD` gives no `guarded` and no `gate_rules` file: a change to `.claude/`, `.github/`, the git hooks, a `CLAUDE.md`, `docs/spec/` or an input set, or to the gate's own rules (`pyproject.toml`, `uv.lock`, `tests/ci_gate.py`, `tests/traceability.py`, `tests/conftest.py`, `tests/controls/`), is never merged automatically.
3. `git fetch origin` and `cd $W && git merge-base --is-ancestor origin/main HEAD`: main has not moved since the review.
4. CI's `gate` passed on the head: `gh run list --branch factory/issue-N --event pull_request --json databaseId,headSha,status,conclusion` until a run for the head appears, then `gh run watch <id> --exit-status --interval 60` **in the background**.

Then, just before merging, `git fetch origin` and `cd $W && git merge-base --is-ancestor origin/main HEAD` once more: another session may have merged during the CI watch. If main has moved, `gh issue edit N --remove-label merging`, post a note ("Main moved during the merge checks: the next /factory N refreshes the branch."), and end; do not add `needs-human`. Otherwise `gh pr merge <pr> --merge`. If the issue has no Reviewer's summary for this head yet (a `review-summary` marker with its `sha`; one is there when approvals became automatic after the review), post the kept summary with the merge in its head: `$T restate --in $C/summary-R.md --state merged --out $C/summary-final.md`, then `gh issue comment N --body-file $C/summary-final.md`. Then [clean up](#clean-up).

## Clean up

After a merge: `gh issue edit N --remove-label merging` if the issue carries it, `git worktree remove $W` (if sealed runs block it, say so and leave it), `git branch -D factory/issue-N`, `git push origin --delete factory/issue-N` (GitHub may have deleted it already).

## Many issues at once

Each issue has its own worktree and session, so issues build side by side. Four rules keep `main` consistent as they reach it:

- **Refresh.** Once main has moved past a head, `next` gives [refresh](#refresh) in place of `review`, `ready` or `merge`: what is reviewed and merged always contains the main it lands on.
- **One merge at a time.** The label `merging` is the lock: `next` gives `wait` for an approved head while another issue carries it. A label left by a session that stopped is removed by the owner.
- **One change that moves results at a time.** A plan whose `**Results**` line does not say "must not move", and is not small, holds the lane: `next` gives `wait` in place of `build` while another issue with the label `build` holds it. An issue that has reserved its numbers goes before one that has not; between two alike, the lower number. An issue stopped with `needs-owner` or `needs-human` holds nothing; to free the lane from any other, the owner removes its label `build`.
- **Reserved numbers.** Each issue reserves a block of assumption and conflict numbers when its build starts (`$T ids`), and the Builder uses only those. Numbers left unused stay as gaps.

## pr N: review any pull request

For a pull request the factory did not build, for example one from `/improve`: it gets the same review and status, so protected `main` accepts it. There is no fix loop; its author fixes and asks again.

1. `mkdir -p $C`, then `gh pr view N --json number,title,body,author,headRefName,headRefOid,baseRefName,files,url > $C/pr.json`. Refuse a pull request someone else opened.
2. `git fetch origin <headRefName>`, `git worktree add --detach $W origin/<headRefName>`, `cd $W && uv sync --frozen`.
3. `$C/issue.md`: the pull request's title and body, and the issue it closes if it names one (`gh issue view`). `$C/plan.md`: "No factory plan: the pull request's description is its plan." `$C/builder.md`: the same description.
4. `$C/gate.txt`: CI's `gate` on the head, waited for as in [merge](#merge) step 4, then the lines of `gh run view <id> --log` that end a test run (`grep -E ' in [0-9.]+s'`): pytest's summary lines, whose counts the summary shows. If it failed, post a note and stop: the author fixes first.
5. `base` = `cd $W && git merge-base origin/<baseRefName> HEAD`, and `cd $W && git diff --numstat --no-renames <base>...HEAD > $C/numstat.txt`. `$T paths` on `cd $W && git diff --name-only --no-renames <base>...HEAD` tells whether the change is small and which pages it changes (`ui`). Unless the change is small: `cd $W && git checkout --detach <base>`, then a run with the hash that checkout names; `cd $W && git checkout --detach <head>`, then a run with the hash the head names. A pull request that builds a new input set names a new hash.
6. Review as in [review](#review) steps 3 to 8, with `--issue` the pull request's number, except for the summary: `--issue-json` only for an issue it closes (`gh issue view <that issue> --json number,comments > $C/issue.json`), and no `--auto`. If the pull request closes an issue, `summary` takes `--issue <that issue>` and goes on it (`gh issue comment <that issue> --body-file $C/summary-R.md`); otherwise `--issue` is the pull request's number and the summary goes on the pull request itself (`gh pr comment N --body-file $C/summary-R.md`). Afterwards `git worktree remove $W`.
